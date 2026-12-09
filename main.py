import json
import os
import random
import time
from datetime import datetime, timezone, timedelta

from proxy_manager import SingBoxProxy, get_public_ip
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


def main():
    raw_accounts = os.environ.get("VEKTAL_ACCOUNTS", "").strip()
    tg_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    tg_chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    skip_jitter = os.environ.get("SKIP_JITTER", "false").lower() == "true"
    notify_only_on_action = os.environ.get("NOTIFY_ONLY_ON_ACTION", "false").lower() == "true"

    if not raw_accounts:
        raise SystemExit("环境变量 VEKTAL_ACCOUNTS 未配置")

    accounts = json.loads(raw_accounts)
    if not isinstance(accounts, list) or not accounts:
        raise SystemExit("VEKTAL_ACCOUNTS 必须是非空 JSON 数组")

    if not skip_jitter:
        delay = random.randint(60, 480)
        print(f"INFO | 风控随机抖动：等待 {delay} 秒后开始执行...", flush=True)
        time.sleep(delay)

    direct_ip = get_public_ip()
    print(f"INFO | GitHub Runner 本机 IP: {mask_ip(direct_ip)}", flush=True)

    random.shuffle(accounts)
    used_exit_ips: set[str] = set()
    now_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")

    for idx, acc in enumerate(accounts):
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
            continue

        proxy = SingBoxProxy(node_config=node, direct_ip=direct_ip)
        try:
            exit_ip = proxy.start()

            if exit_ip in used_exit_ips:
                raise RuntimeError(
                    f"风控拦截：出口 IP ({mask_ip(exit_ip)}) 与其他账号重复，已中止本次登录"
                )
            used_exit_ips.add(exit_ip)

            print(f"INFO | {acc_name} | sing-box 代理就绪，出口 IP: {mask_ip(exit_ip)}", flush=True)
            results = run_account_check(acc, proxy_url=proxy.http_proxy_url, exit_ip=exit_ip)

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
                    f"出口IP: <code>{esc(mask_ip(r.exit_ip))}</code>\n"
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

        if idx < len(accounts) - 1:
            gap = random.randint(20, 45)
            print(f"INFO | 账号冷却等待 {gap} 秒...", flush=True)
            time.sleep(gap)


if __name__ == "__main__":
    main()
