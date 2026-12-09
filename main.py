import json
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta

from proxy_manager import SingBoxProxy, get_public_ip, get_ip_subnet
from browser_worker import run_account_check
from notifier import send_telegram_report, esc


def mask_ip(ip: str) -> str:
    if "." in ip:
        parts = ip.split(".")
        if len(parts) == 4:
            return f"{parts[0]}.{parts[1]}.{parts[2]}.*"
    if ":" in ip:
        parts = ip.split(":")
        return ":".join(parts[:3]) + ":*"
    return ip[:8] + "***"


def _env_int(key: str, default: int, min_val: int = 0) -> int:
    raw = os.environ.get(key, "").strip()
    if not raw:
        return default
    try:
        return max(min_val, int(raw))
    except ValueError:
        return default


def _env_bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _process_single_account(
    idx: int,
    acc: dict,
    direct_ip: str,
    tg_token: str,
    tg_chat_id: str,
    notify_only_on_action: bool,
    strict_subnet_check: bool,
    strict_asn_check: bool,
    state_lock: threading.Lock,
    used_exit_ips: set[str],
    used_subnets: dict[str, str],
    used_asns: dict[str, str],
):
    now_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")
    acc_name = acc.get("name") or acc.get("username") or acc.get("email") or f"Account-{idx+1}"
    node = acc.get("node")

    if not node:
        msg = (
            f"<b>⚠️ VektalNodes 风控拦截</b>\n"
            f"账号: <code>{esc(acc_name)}</code>\n"
            f"原因: 未配置独立 sing-box 节点，已禁止直连访问\n"
            f"时间: {now_str}"
        )
        print(f"WARN | {acc_name} | 未配置代理节点，已跳过", flush=True)
        send_telegram_report(tg_token, tg_chat_id, msg)
        return

    proxy = SingBoxProxy(node_config=node, direct_ip=direct_ip)
    try:
        exit_ip = proxy.start()
        ip_info = proxy.ip_info
        subnet = get_ip_subnet(exit_ip)
        asn = (ip_info.get("asn") or "").strip()
        country = (ip_info.get("country") or "").strip()

        with state_lock:
            if exit_ip in used_exit_ips:
                raise RuntimeError(
                    f"风控拦截：出口 IP ({mask_ip(exit_ip)}) 与其他账号重复，已中止本次登录"
                )

            if strict_subnet_check and subnet in used_subnets:
                raise RuntimeError(
                    f"风控拦截：出口网段 ({subnet}) 与账号 {used_subnets[subnet]} 属于同一子网，存在关联风险，已中止本次登录"
                )

            if asn and asn in used_asns:
                warn_text = (
                    f"出口 ASN ({asn}) 与账号 {used_asns[asn]} 相同，建议更换不同机房/运营商的落地节点以降低关联风险"
                )
                if strict_asn_check:
                    raise RuntimeError(f"风控拦截：{warn_text}")
                print(f"WARN | {acc_name} | {warn_text}", flush=True)

            used_exit_ips.add(exit_ip)
            used_subnets[subnet] = acc_name
            if asn:
                used_asns[asn] = acc_name

        geo_tag = " / ".join(x for x in [country, asn] if x) or "未知地区"
        print(
            f"INFO | {acc_name} | sing-box 代理就绪，出口 IP: {mask_ip(exit_ip)} | 地区/ASN: {geo_tag}",
            flush=True,
        )
        results = run_account_check(
            acc,
            proxy_url=proxy.http_proxy_url,
            exit_ip=exit_ip,
            ip_info=ip_info,
        )

        for r in results:
            print(f"INFO | {acc_name} | 服务器 {r.server_id} 最终结果: {r.status} - {r.message}", flush=True)
            if notify_only_on_action and r.status == "ONLINE":
                continue
            icon = {
                "ONLINE": "✅",
                "STARTED": "🚀",
                "RENEWED": "🎉",
                "FAILED": "❌",
            }.get(r.status, "ℹ️")
            caption = (
                f"<b>{icon} VektalNodes 巡检报告</b>\n"
                f"账号: <code>{esc(r.account_name)}</code>\n"
                f"服务器: <code>{esc(r.server_id)}</code>\n"
                f"出口IP: <code>{esc(mask_ip(r.exit_ip))}</code> ({esc(geo_tag)})\n"
                f"状态: <b>{esc(r.status)}</b>\n"
                f"详情: {esc(r.message)}\n"
                f"时间: {now_str}"
            )
            send_telegram_report(tg_token, tg_chat_id, caption, r.screenshot_path)

    except Exception as e:
        err_msg = (
            f"<b>❌ VektalNodes 执行失败</b>\n"
            f"账号: <code>{esc(acc_name)}</code>\n"
            f"原因: {esc(e)}\n"
            f"时间: {now_str}"
        )
        print(f"ERROR | {acc_name} | {e}", flush=True)
        send_telegram_report(tg_token, tg_chat_id, err_msg)
    finally:
        proxy.stop()


def main():
    raw_accounts = os.environ.get("VEKTAL_ACCOUNTS", "").strip()
    tg_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    tg_chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    skip_jitter = _env_bool("SKIP_JITTER", False)
    notify_only_on_action = _env_bool("NOTIFY_ONLY_ON_ACTION", False)

    # GitHub cron 自带 3~15 分钟调度漂移，脚本内随机抖动默认缩至 15~90 秒即可
    jitter_min = _env_int("JITTER_MIN", 15)
    jitter_max = max(jitter_min, _env_int("JITTER_MAX", 90))
    # 错峰并发启动间隔：既打散登录时间，又避免串行累加耗时
    stagger_min = _env_int("STAGGER_MIN", 12)
    stagger_max = max(stagger_min, _env_int("STAGGER_MAX", 30))
    # 默认 2 并发（Runner 16GB 内存，2~3 并发非常稳妥；设为 1 即退回纯串行）
    max_concurrency = _env_int("MAX_CONCURRENCY", 2, min_val=1)
    strict_subnet_check = _env_bool("STRICT_SUBNET_CHECK", True)
    strict_asn_check = _env_bool("STRICT_ASN_CHECK", False)

    if not raw_accounts:
        raise SystemExit("环境变量 VEKTAL_ACCOUNTS 未配置")

    accounts = json.loads(raw_accounts)
    if not isinstance(accounts, list) or not accounts:
        raise SystemExit("VEKTAL_ACCOUNTS 必须是非空 JSON 数组")

    if not skip_jitter and jitter_max > 0:
        delay = random.randint(jitter_min, jitter_max)
        print(f"INFO | 风控随机抖动：等待 {delay} 秒后开始执行...", flush=True)
        time.sleep(delay)

    direct_ip = get_public_ip()
    print(f"INFO | GitHub Runner 本机 IP: {mask_ip(direct_ip)}", flush=True)

    random.shuffle(accounts)
    workers = min(max_concurrency, len(accounts))
    print(f"INFO | 本次共 {len(accounts)} 个账号，并发数={workers}，错峰间隔={stagger_min}~{stagger_max}s", flush=True)

    state_lock = threading.Lock()
    used_exit_ips: set[str] = set()
    used_subnets: dict[str, str] = {}
    used_asns: dict[str, str] = {}

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = []
        for idx, acc in enumerate(accounts):
            if idx > 0 and stagger_max > 0:
                gap = random.randint(stagger_min, stagger_max)
                print(f"INFO | 错峰启动等待 {gap} 秒后派发下一个账号...", flush=True)
                time.sleep(gap)
            futures.append(
                executor.submit(
                    _process_single_account,
                    idx,
                    acc,
                    direct_ip,
                    tg_token,
                    tg_chat_id,
                    notify_only_on_action,
                    strict_subnet_check,
                    strict_asn_check,
                    state_lock,
                    used_exit_ips,
                    used_subnets,
                    used_asns,
                )
            )
        for fut in as_completed(futures):
            fut.result()


if __name__ == "__main__":
    main()
