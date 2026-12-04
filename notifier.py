import html
import os
import requests


def esc(text: object) -> str:
    return html.escape(str(text), quote=False)


def send_telegram_report(
    bot_token: str,
    chat_id: str,
    caption: str,
    photo_path: str | None = None,
):
    if not bot_token or not chat_id:
        print("WARN | 未配置 TG_BOT_TOKEN 或 TG_CHAT_ID，跳过推送", flush=True)
        return

    base = f"https://api.telegram.org/bot{bot_token}"
    try:
        if photo_path and os.path.exists(photo_path):
            with open(photo_path, "rb") as f:
                resp = requests.post(
                    f"{base}/sendPhoto",
                    data={
                        "chat_id": chat_id,
                        "caption": caption[:1000],
                        "parse_mode": "HTML",
                    },
                    files={"photo": f},
                    timeout=30,
                )
            resp.raise_for_status()
            return
    except Exception as e:
        print(f"WARN | Telegram 图片发送失败，降级为纯文本: {e}", flush=True)

    try:
        resp = requests.post(
            f"{base}/sendMessage",
            data={
                "chat_id": chat_id,
                "text": caption[:4000],
                "parse_mode": "HTML",
            },
            timeout=30,
        )
        resp.raise_for_status()
    except Exception as e:
        print(f"ERROR | Telegram 文本推送失败: {e}", flush=True)
