import json
import os
import random
import time
from datetime import datetime, timezone, timedelta

from proxy_manager import SingBoxProxy, get_public_ip
from browser_worker import run_account_check
from notifier import send_telegram_report


def mask_ip(ip: str) -> str:
    parts = ip.split(".")
    if len(parts) == 4:
        return f"{parts[0]}.{parts[1]}.*.*"
    return ip[:8] + "***"


def main():
    raw_accounts = os.environ.get("VEKTAL_ACCOUNTS", "").strip()
    tg_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    tg_chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    skip_jitter = os.environ.get("SKIP_JITTER", "false").lower() == "true"

    if not raw_accounts:
        raise SystemExit("环境变量 VEKTAL_ACCOUNTS 未配置")

    accounts = json.loads(raw_accounts)
    if not isinstance(accounts, list) or not accounts:
        raise SystemExit("VEKTAL_ACCOUNTS 必须是非空 JSON 数组")

    # 随机启动延迟（1~8 分钟），打散定时特征；手动调试时可设 SKIP_JITTER=true
    if not skip_jitter:
        delay = random.randint(60, 480)
        print(f"[INFO] 风控随机抖动：等待 {delay} 秒后开始执行...")
        time.sleep(delay)

    # 获取本机直连 IP，用于后续代理防泄漏比对
    direct_ip = get_public_ip()
    print(f"[INFO] GitHub Runner 本机 IP: {mask_ip(direct_ip)}")

    # 打乱账号执行顺序
    random.shuffle(accounts)
    now_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")

    for idx, acc in enumerate(accounts):
        acc_name = acc.get("name") or acc.get("username", f"Account-{idx+1}")
        node = acc.get("node")

        if not node:
            msg = (
                f"<b>⚠️ VektalNodes 风控拦截</b>\n"
                f"账号: <code>{acc_name}</code>\n"
                f"原因: 未配置独立 sing-box 节点，已禁止直连访问\n"
                f"时间: {now_str}"
            )
            send_telegram_report(tg_token, tg_chat_id, msg)
            continue

        proxy = SingBoxProxy(node_config=node, direct_ip=direct_ip)
        try:
            exit_ip = proxy.start()
            print(f"[INFO] [{acc_name}] sing-box 代理就绪，出口 IP: {mask_ip(exit_ip)}")
            results = run_account_check(acc, proxy_url=proxy.http_proxy_url, exit_ip=exit_ip)

            for r in results:
                icon = {"ONLINE": "✅", "STARTED": "🚀", "FAILED": "❌"}.get(r.status, "ℹ️")
                caption = (
                    f"<b>{icon} VektalNodes 巡检报告</b>\n"
                    f"账号: <code>{r.account_name}</code>\n"
                    f"服务器: <code>{r.server_id}</code>\n"
                    f"出口IP: <code>{mask_ip(r.exit_ip)}</code>\n"
                    f"状态: <b>{r.status}</b>\n"
                    f"详情: {r.message}\n"
                    f"时间: {now_str}"
                )
                send_telegram_report(tg_token, tg_chat_id, caption, r.screenshot_path)

        except Exception as e:
            err_msg = (
                f"<b>❌ VektalNodes 执行失败</b>\n"
                f"账号: <code>{acc_name}</code>\n"
                f"原因: {e}\n"
                f"时间: {now_str}"
            )
            print(f"[ERROR] [{acc_name}] {e}")
            send_telegram_report(tg_token, tg_chat_id, err_msg)
        finally:
            proxy.stop()

        # 账号间随机冷却
        if idx < len(accounts) - 1:
            gap = random.randint(20, 45)
            print(f"[INFO] 账号冷却等待 {gap} 秒...")
            time.sleep(gap)


if __name__ == "__main__":
    main()
