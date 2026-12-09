import base64
import ipaddress
import json
import os
import re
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


def wait_for_port(port: int, timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def get_ip_subnet(ip: str) -> str:
    """提取 IPv4 /24 网段或 IPv6 /48 前缀，用于防止多账号命中同网段关联"""
    try:
        addr = ipaddress.ip_address(ip.strip())
        if isinstance(addr, ipaddress.IPv4Address):
            return str(ipaddress.ip_network(f"{addr}/24", strict=False))
        return str(ipaddress.ip_network(f"{addr}/48", strict=False))
    except ValueError:
        return ip.strip()


def _extract_asn(org_str: str) -> str:
    m = re.search(r"(AS\d+)", str(org_str or ""), re.IGNORECASE)
    return m.group(1).upper() if m else ""


def get_ip_info(proxy_url: str | None = None, timeout: int = 18) -> dict:
    """
    获取出口 IP 及其地理/时区/ASN 信息（均通过指定代理请求，避免直连泄漏）。
    返回字段: ip, timezone, country, org, asn
    """
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    geo_endpoints = [
        ("ipinfo", "https://ipinfo.io/json"),
        ("ipapi_co", "https://ipapi.co/json/"),
        ("ip_api", "http://ip-api.com/json/?fields=status,query,countryCode,timezone,as,org"),
    ]
    last_err = None

    for provider, url in geo_endpoints:
        try:
            resp = requests.get(
                url,
                proxies=proxies,
                timeout=timeout,
                headers={"Accept": "application/json"},
            )
            resp.raise_for_status()
            data = resp.json()

            if provider == "ipinfo" and data.get("ip"):
                org = str(data.get("org") or "").strip()
                return {
                    "ip": str(data["ip"]).strip(),
                    "timezone": str(data.get("timezone") or "").strip(),
                    "country": str(data.get("country") or "").strip().upper(),
                    "org": org,
                    "asn": _extract_asn(org),
                }
            if provider == "ipapi_co" and data.get("ip"):
                org = str(data.get("org") or "").strip()
                asn = str(data.get("asn") or "").strip().upper() or _extract_asn(org)
                return {
                    "ip": str(data["ip"]).strip(),
                    "timezone": str(data.get("timezone") or "").strip(),
                    "country": str(data.get("country_code") or "").strip().upper(),
                    "org": org,
                    "asn": asn,
                }
            if provider == "ip_api" and data.get("status") == "success" and data.get("query"):
                as_str = str(data.get("as") or "").strip()
                org = str(data.get("org") or as_str).strip()
                return {
                    "ip": str(data["query"]).strip(),
                    "timezone": str(data.get("timezone") or "").strip(),
                    "country": str(data.get("countryCode") or "").strip().upper(),
                    "org": org,
                    "asn": _extract_asn(as_str or org),
                }
        except Exception as e:
            last_err = e

    # 降级：仅获取纯 IP
    fallback_endpoints = [
        "https://api.ipify.org?format=json",
        "https://api.myip.com",
    ]
    for url in fallback_endpoints:
        try:
            resp = requests.get(url, proxies=proxies, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            ip = data.get("ip")
            if ip:
                return {
                    "ip": str(ip).strip(),
                    "timezone": "",
                    "country": str(data.get("cc") or "").strip().upper(),
                    "org": "",
                    "asn": "",
                }
        except Exception as e:
            last_err = e

    raise RuntimeError(f"无法获取出口 IP: {last_err}")


def get_public_ip(proxy_url: str | None = None, timeout: int = 18) -> str:
    return get_ip_info(proxy_url=proxy_url, timeout=timeout)["ip"]


def _b64_decode(data: str) -> str:
    data = data.strip().replace("-", "+").replace("_", "/")
    padding = len(data) % 4
    if padding:
        data += "=" * (4 - padding)
    return base64.b64decode(data).decode("utf-8")


def _is_truthy(val: str | bool | None) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("1", "true", "yes")


def parse_node_uri(node: str | dict) -> dict:
    """将常见代理分享链接（vless/vmess/hy2/trojan/ss）转换为 sing-box outbound 配置"""
    if isinstance(node, dict):
        outbound = dict(node)
        outbound.setdefault("tag", "proxy")
        return outbound

    node = node.strip()
    if node.startswith("{"):
        outbound = json.loads(node)
        outbound.setdefault("tag", "proxy")
        return outbound

    # 1. VMess
    if node.startswith("vmess://"):
        raw = json.loads(_b64_decode(node[8:]))
        outbound = {
            "type": "vmess",
            "tag": "proxy",
            "server": raw["add"],
            "server_port": int(raw["port"]),
            "uuid": raw["id"],
            "security": raw.get("scy") or "auto",
            "alter_id": int(raw.get("aid", 0)),
        }
        if str(raw.get("tls", "")).lower() in ("tls", "1", "true"):
            tls_cfg = {
                "enabled": True,
                "server_name": raw.get("sni") or raw.get("host") or raw["add"],
                "insecure": _is_truthy(raw.get("allowInsecure") or raw.get("insecure")),
            }
            if raw.get("fp"):
                tls_cfg["utls"] = {"enabled": True, "fingerprint": raw["fp"]}
            outbound["tls"] = tls_cfg

        net = str(raw.get("net", "tcp")).lower()
        if net == "ws":
            transport = {"type": "ws", "path": raw.get("path") or "/"}
            if raw.get("host"):
                transport["headers"] = {"Host": raw["host"]}
            outbound["transport"] = transport
        elif net == "grpc":
            outbound["transport"] = {
                "type": "grpc",
                "service_name": raw.get("path") or "",
            }
        elif net == "httpupgrade":
            transport = {"type": "httpupgrade", "path": raw.get("path") or "/"}
            if raw.get("host"):
                transport["host"] = raw["host"]
            outbound["transport"] = transport
        return outbound

    # 2. Shadowsocks (SS)
    if node.startswith("ss://"):
        body = node[5:].split("#", 1)[0]
        if "@" in body:
            userinfo_part, server_part = body.rsplit("@", 1)
            if ":" not in unquote(userinfo_part):
                userinfo = _b64_decode(userinfo_part)
            else:
                userinfo = unquote(userinfo_part)
            method, password = userinfo.split(":", 1)
            server_part = server_part.split("?", 1)[0]
            parsed_srv = urlparse(f"ss://{server_part}")
            host, port = parsed_srv.hostname, parsed_srv.port
        else:
            decoded = _b64_decode(body.split("?", 1)[0])
            userinfo, server_part = decoded.rsplit("@", 1)
            method, password = userinfo.split(":", 1)
            parsed_srv = urlparse(f"ss://{server_part}")
            host, port = parsed_srv.hostname, parsed_srv.port

        if not host or not port:
            raise ValueError("SS 节点缺少服务器地址或端口")
        return {
            "type": "shadowsocks",
            "tag": "proxy",
            "server": host,
            "server_port": int(port),
            "method": method,
            "password": password,
        }

    parsed = urlparse(node)
    scheme = parsed.scheme.lower()
    qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    host = parsed.hostname
    port = parsed.port

    if not host:
        raise ValueError(f"节点缺少主机地址: {scheme}")

    # 3. VLESS (TCP / Reality / WS / gRPC / HTTPUpgrade)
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
                "insecure": _is_truthy(qs.get("insecure") or qs.get("allowInsecure")),
            }
            fp = qs.get("fp") or ("chrome" if security == "reality" else "")
            if fp:
                tls_cfg["utls"] = {"enabled": True, "fingerprint": fp}
            if security == "reality":
                tls_cfg["reality"] = {
                    "enabled": True,
                    "public_key": qs.get("pbk", ""),
                    "short_id": qs.get("sid", ""),
                }
            outbound["tls"] = tls_cfg

        net = qs.get("type", "tcp").lower()
        if net == "ws":
            transport = {"type": "ws", "path": unquote(qs.get("path", "/"))}
            if qs.get("host"):
                transport["headers"] = {"Host": qs["host"]}
            outbound["transport"] = transport
        elif net == "grpc":
            outbound["transport"] = {
                "type": "grpc",
                "service_name": unquote(qs.get("serviceName") or qs.get("path", "")),
            }
        elif net == "httpupgrade":
            transport = {"type": "httpupgrade", "path": unquote(qs.get("path", "/"))}
            if qs.get("host"):
                transport["host"] = qs["host"]
            outbound["transport"] = transport
        return outbound

    # 4. Hysteria2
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
                "insecure": _is_truthy(qs.get("insecure") or qs.get("allowInsecure")),
            },
        }
        if qs.get("obfs") == "salamander" and qs.get("obfs-password"):
            outbound["obfs"] = {
                "type": "salamander",
                "password": unquote(qs["obfs-password"]),
            }
        return outbound

    # 5. Trojan
    if scheme == "trojan":
        outbound = {
            "type": "trojan",
            "tag": "proxy",
            "server": host,
            "server_port": int(port or 443),
            "password": unquote(parsed.username or ""),
            "tls": {
                "enabled": True,
                "server_name": qs.get("sni") or qs.get("host") or host,
                "insecure": _is_truthy(qs.get("insecure") or qs.get("allowInsecure")),
            },
        }
        if qs.get("fp"):
            outbound["tls"]["utls"] = {"enabled": True, "fingerprint": qs["fp"]}

        net = qs.get("type", "tcp").lower()
        if net == "ws":
            transport = {"type": "ws", "path": unquote(qs.get("path", "/"))}
            if qs.get("host"):
                transport["headers"] = {"Host": qs["host"]}
            outbound["transport"] = transport
        elif net == "grpc":
            outbound["transport"] = {
                "type": "grpc",
                "service_name": unquote(qs.get("serviceName") or qs.get("path", "")),
            }
        return outbound

    raise ValueError(f"不支持的节点协议: {scheme}")


class SingBoxProxy:
    """为单个账号启动隔离的 sing-box 本地代理并执行出口 IP 防泄漏校验"""

    def __init__(self, node_config: str | dict, direct_ip: str, bin_path: str = "sing-box"):
        self.node_config = node_config
        self.direct_ip = direct_ip
        self.bin_path = bin_path
        self.port = get_free_port()
        self.proc: subprocess.Popen | None = None
        self.config_path: str | None = None
        self.exit_ip: str | None = None
        self.ip_info: dict = {}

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

        # 轮询等待本地代理端口就绪
        if not wait_for_port(self.port, timeout=8.0):
            err = ""
            if self.proc.poll() is not None and self.proc.stderr:
                err = self.proc.stderr.read()[:400]
            self.stop()
            raise RuntimeError(f"sing-box 启动超时或失败: {err or '本地端口未监听'}")

        if self.proc.poll() is not None:
            err = self.proc.stderr.read()[:400] if self.proc.stderr else ""
            self.stop()
            raise RuntimeError(f"sing-box 异常退出: {err}")

        # 强制校验代理出口 IP 并获取时区/国家/ASN，严禁直连泄漏
        try:
            self.ip_info = get_ip_info(proxy_url=self.http_proxy_url, timeout=20)
            self.exit_ip = self.ip_info["ip"]
        except Exception as e:
            self.stop()
            raise RuntimeError(f"代理节点不可达: {e}") from e

        if self.exit_ip == self.direct_ip:
            self.stop()
            raise RuntimeError("风控拦截：代理出口 IP 与 GitHub 本机直连 IP 一致，已中止！")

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
