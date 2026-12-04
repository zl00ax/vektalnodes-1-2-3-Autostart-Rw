import base64
import json
import os
import socket
import subprocess
import tempfile
import time
from urllib.parse import urlparse, parse_qs, unquote
import requests


def get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get_public_ip(proxy_url: str | None = None, timeout: int = 15) -> str:
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    endpoints = [
        "https://api.ipify.org?format=json",
        "https://ipinfo.io/json",
    ]
    last_err = None
    for url in endpoints:
        try:
            resp = requests.get(url, proxies=proxies, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            ip = data.get("ip")
            if ip:
                return ip.strip()
        except Exception as e:
            last_err = e
    raise RuntimeError(f"无法获取出口 IP: {last_err}")


def _b64_decode(data: str) -> str:
    data = data.strip().replace("-", "+").replace("_", "/")
    padding = len(data) % 4
    if padding:
        data += "=" * (4 - padding)
    return base64.b64decode(data).decode("utf-8")


def parse_node_uri(node: str | dict) -> dict:
    """将常见代理分享链接转换为 sing-box outbound 配置"""
    if isinstance(node, dict):
        outbound = dict(node)
        outbound.setdefault("tag", "proxy")
        return outbound

    node = node.strip()
    if node.startswith("{"):
        outbound = json.loads(node)
        outbound.setdefault("tag", "proxy")
        return outbound

    if node.startswith("vmess://"):
        raw = json.loads(_b64_decode(node[8:]))
        outbound = {
            "type": "vmess",
            "tag": "proxy",
            "server": raw["add"],
            "server_port": int(raw["port"]),
            "uuid": raw["id"],
            "security": raw.get("scy", "auto"),
            "alter_id": int(raw.get("aid", 0)),
        }
        if raw.get("tls") == "tls":
            outbound["tls"] = {
                "enabled": True,
                "server_name": raw.get("sni") or raw.get("host") or raw["add"],
                "insecure": bool(raw.get("allowInsecure", False)),
            }
        net = raw.get("net", "tcp")
        if net == "ws":
            outbound["transport"] = {
                "type": "ws",
                "path": raw.get("path", "/"),
                "headers": {"Host": raw["host"]} if raw.get("host") else {},
            }
        elif net == "grpc":
            outbound["transport"] = {
                "type": "grpc",
                "service_name": raw.get("path", ""),
            }
        return outbound

    parsed = urlparse(node)
    scheme = parsed.scheme.lower()
    qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    host = parsed.hostname
    port = parsed.port

    if scheme == "vless":
        outbound = {
            "type": "vless",
            "tag": "proxy",
            "server": host,
            "server_port": int(port or 443),
            "uuid": unquote(parsed.username or ""),
        }
        if qs.get("flow"):
            outbound["flow"] = qs["flow"]

        security = qs.get("security", "none").lower()
        if security in ("tls", "reality"):
            tls_cfg = {
                "enabled": True,
                "server_name": qs.get("sni") or qs.get("host") or host,
                "insecure": qs.get("allowInsecure", "0") in ("1", "true"),
            }
            if qs.get("fp"):
                tls_cfg["utls"] = {"enabled": True, "fingerprint": qs["fp"]}
            if security == "reality":
                tls_cfg["reality"] = {
                    "enabled": True,
                    "public_key": qs.get("pbk", ""),
                    "short_id": qs.get("sid", ""),
                }
            outbound["tls"] = tls_cfg

        net = qs.get("type", "tcp").lower()
        if net == "ws":
            outbound["transport"] = {
                "type": "ws",
                "path": qs.get("path", "/"),
                "headers": {"Host": qs["host"]} if qs.get("host") else {},
            }
        elif net == "grpc":
            outbound["transport"] = {
                "type": "grpc",
                "service_name": qs.get("serviceName") or qs.get("path", ""),
            }
        return outbound

    if scheme in ("hy2", "hysteria2"):
        outbound = {
            "type": "hysteria2",
            "tag": "proxy",
            "server": host,
            "server_port": int(port or 443),
            "password": unquote(parsed.username or ""),
            "tls": {
                "enabled": True,
                "server_name": qs.get("sni") or host,
                "insecure": qs.get("insecure", "0") in ("1", "true"),
            },
        }
        if qs.get("obfs") == "salamander" and qs.get("obfs-password"):
            outbound["obfs"] = {
                "type": "salamander",
                "password": qs["obfs-password"],
            }
        return outbound

    if scheme == "trojan":
        outbound = {
            "type": "trojan",
            "tag": "proxy",
            "server": host,
            "server_port": int(port or 443),
            "password": unquote(parsed.username or ""),
            "tls": {
                "enabled": True,
                "server_name": qs.get("sni") or host,
                "insecure": qs.get("allowInsecure", "0") in ("1", "true"),
            },
        }
        if qs.get("type") == "ws":
            outbound["transport"] = {
                "type": "ws",
                "path": qs.get("path", "/"),
                "headers": {"Host": qs["host"]} if qs.get("host") else {},
            }
        return outbound

    raise ValueError(f"不支持的节点协议: {scheme}")


class SingBoxProxy:
    """为单个账号启动隔离的 sing-box 本地代理并做出口 IP 防泄漏校验"""

    def __init__(self, node_config: str | dict, direct_ip: str, bin_path: str = "sing-box"):
        self.node_config = node_config
        self.direct_ip = direct_ip
        self.bin_path = bin_path
        self.port = get_free_port()
        self.proc: subprocess.Popen | None = None
        self.config_path: str | None = None
        self.exit_ip: str | None = None

    @property
    def http_proxy_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> str:
        outbound = parse_node_uri(self.node_config)
        sb_config = {
            "log": {"level": "warn"},
            "inbounds": [
                {
                    "type": "mixed",
                    "tag": "mixed-in",
                    "listen": "127.0.0.1",
                    "listen_port": self.port,
                }
            ],
            "outbounds": [outbound],
            "route": {"final": "proxy"},
        }

        fd, self.config_path = tempfile.mkstemp(prefix="sb_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(sb_config, f, ensure_ascii=False, indent=2)

        self.proc = subprocess.Popen(
            [self.bin_path, "run", "-c", self.config_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        # 等待 sing-box 监听端口就绪
        time.sleep(2.5)
        if self.proc.poll() is not None:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"sing-box 启动失败: {err[:400]}")

        # 强制校验代理出口 IP，防止直连泄漏
        self.exit_ip = get_public_ip(proxy_url=self.http_proxy_url, timeout=20)
        if self.exit_ip == self.direct_ip:
            self.stop()
            raise RuntimeError("风控保护触发：代理出口 IP 与本机直连 IP 一致，已中止执行！")

        return self.exit_ip

    def stop(self):
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
            self.proc = None
        if self.config_path and os.path.exists(self.config_path):
            try:
                os.remove(self.config_path)
            except OSError:
                pass
            self.config_path = None
