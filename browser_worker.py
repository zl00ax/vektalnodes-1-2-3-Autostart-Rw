import os
import random
import time
from dataclasses import dataclass
from patchright.sync_api import sync_playwright, Page

PANEL_BASE = "https://panel.vektalnodes.in"


@dataclass
class CheckResult:
    account_name: str
    server_id: str
    exit_ip: str
    status: str          # ONLINE / STARTED / FAILED
    message: str
    screenshot_path: str | None = None


def human_sleep(min_s: float = 1.0, max_s: float = 2.8):
    time.sleep(random.uniform(min_s, max_s))


def human_type(page: Page, selector: str, text: str):
    el = page.locator(selector).first
    el.click()
    human_sleep(0.3, 0.7)
    for ch in text:
        page.keyboard.type(ch, delay=random.randint(45, 130))


def _find_start_button(page: Page):
    """
    适配 VektalNodes (Pterodactyl + Blueprint 主题)：
    优先匹配带文字/aria-label的 Start 按钮；若为纯图标按钮，则定位右上角电源按钮组的第一个（绿色播放键）。
    """
    candidates = [
        'button:has-text("Start")',
        'button[aria-label*="Start" i]',
        'button[title*="Start" i]',
    ]
    for sel in candidates:
        loc = page.locator(sel).first
        if loc.count() > 0:
            return loc

    # Blueprint 纯图标电源按钮组兜底：查找包含 3 个相邻按钮的容器（绿Start / 黄Restart / 红Stop）
    js_find = """
    () => {
      const buttons = Array.from(document.querySelectorAll('button'));
      for (const btn of buttons) {
        const parent = btn.parentElement;
        if (!parent) continue;
        const siblings = Array.from(parent.children).filter(el => el.tagName === 'BUTTON');
        if (siblings.length === 3 && siblings[0] === btn) {
          const rect = btn.getBoundingClientRect();
          // 电源控制组位于页面右上方区域
          if (rect.width > 20 && rect.top > 40 && rect.top < 450 && rect.left > 500) {
            btn.setAttribute('data-vektal-start-btn', 'true');
            return true;
          }
        }
      }
      return false;
    }
    """
    if page.evaluate(js_find):
        return page.locator('button[data-vektal-start-btn="true"]').first
    return None


def _is_server_offline(page: Page, start_btn) -> bool:
    """结合页面 Uptime 文本与 Start 按钮可用状态综合判断是否离线"""
    body_text = page.locator("body").inner_text()
    # 右侧状态栏在离线时 Uptime 通常显示 Offline
    uptime_offline = "Uptime\nOffline" in body_text or "Uptime\r\nOffline" in body_text

    if start_btn is not None:
        try:
            # Pterodactyl 正常运行或启动中时，Start 按钮处于 disabled 状态
            if start_btn.is_disabled():
                return False
            # Start 按钮可点击且页面未显示运行中，则判定为离线
            if uptime_offline or "Offline" in body_text:
                return True
            return True
        except Exception:
            pass

    return uptime_offline


def run_account_check(
    account: dict,
    proxy_url: str,
    exit_ip: str,
    screenshot_dir: str = "screenshots",
) -> list[CheckResult]:
    os.makedirs(screenshot_dir, exist_ok=True)
    name = account.get("name") or account["username"]
    username = account["username"]
    password = account["password"]
    target_server_id = account.get("server_id", "").strip()
    timezone_id = account.get("timezone", "Asia/Singapore")
    locale = account.get("locale", "en-US")

    results: list[CheckResult] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            proxy={"server": proxy_url},
            args=[
                "--disable-blink-features=AutomationControlled",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--enforce-webrtc-ip-permission-check",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )

        context = browser.new_context(
            viewport={"width": 1366, "height": 768},
            locale=locale,
            timezone_id=timezone_id,
            device_scale_factor=1,
        )
        page = context.new_page()
        page.set_default_timeout(45000)

        try:
            # 1. 打开登录页
            page.goto(f"{PANEL_BASE}/auth/login", wait_until="domcontentloaded")
            human_sleep(2.5, 4.5)

            # 2. 拟人化输入账号密码
            human_type(page, 'input[name="username"]', username)
            human_sleep(0.6, 1.4)
            human_type(page, 'input[name="password"]', password)
            human_sleep(0.8, 1.6)

            page.locator('button[type="submit"]').first.click()
            page.wait_for_load_state("networkidle", timeout=30000)
            human_sleep(2.5, 4.5)

            if "/auth/login" in page.url:
                shot = os.path.join(screenshot_dir, f"{name}_login_failed.png")
                page.screenshot(path=shot, full_page=False)
                results.append(
                    CheckResult(name, "-", exit_ip, "FAILED", "登录失败（密码错误或触发验证码）", shot)
                )
                return results

            # 3. 获取需要检查的服务器列表
            server_hrefs: list[str] = []
            if target_server_id:
                server_hrefs = [f"/server/{target_server_id}"]
            else:
                links = page.locator('a[href*="/server/"]').all()
                for lk in links:
                    href = lk.get_attribute("href")
                    if href and href not in server_hrefs:
                        server_hrefs.append(href)

            if not server_hrefs:
                shot = os.path.join(screenshot_dir, f"{name}_no_server.png")
                page.screenshot(path=shot, full_page=False)
                results.append(
                    CheckResult(name, "-", exit_ip, "FAILED", "首页未找到任何服务器卡片", shot)
                )
                return results

            # 4. 逐个进入服务器控制台检查状态
            for href in server_hrefs:
                srv_id = href.rstrip("/").split("/")[-1]
                card = page.locator(f'a[href*="{srv_id}"]').first
                if card.count() > 0:
                    card.click()
                else:
                    full_url = href if href.startswith("http") else f"{PANEL_BASE}{href}"
                    page.goto(full_url, wait_until="domcontentloaded")

                # 关键：等待 Wings WebSocket 连接并刷新真实状态（防止刚进页面误判 Offline）
                page.wait_for_load_state("networkidle", timeout=30000)
                human_sleep(8.0, 12.0)

                start_btn = _find_start_button(page)
                offline = _is_server_offline(page, start_btn)

                if offline:
                    if start_btn is not None and not start_btn.is_disabled():
                        start_btn.click()
                        # 点击开机后等待一段时间，让控制台输出启动日志再截图
                        human_sleep(10.0, 15.0)
                        shot = os.path.join(screenshot_dir, f"{name}_{srv_id}_started.png")
                        page.screenshot(path=shot, full_page=False)
                        results.append(
                            CheckResult(name, srv_id, exit_ip, "STARTED", "检测到 Offline，已点击 Start 开机", shot)
                        )
                    else:
                        shot = os.path.join(screenshot_dir, f"{name}_{srv_id}_btn_missing.png")
                        page.screenshot(path=shot, full_page=False)
                        results.append(
                            CheckResult(name, srv_id, exit_ip, "FAILED", "检测到 Offline，但未找到可点击的 Start 按钮", shot)
                        )
                else:
                    shot = os.path.join(screenshot_dir, f"{name}_{srv_id}_online.png")
                    page.screenshot(path=shot, full_page=False)
                    results.append(
                        CheckResult(name, srv_id, exit_ip, "ONLINE", "服务器运行正常，无需操作", shot)
                    )

                # 若同一账号有多个服务器，返回首页继续
                if len(server_hrefs) > 1:
                    page.goto(PANEL_BASE, wait_until="domcontentloaded")
                    human_sleep(2.0, 4.0)

        except Exception as e:
            shot = os.path.join(screenshot_dir, f"{name}_error.png")
            try:
                page.screenshot(path=shot, full_page=False)
            except Exception:
                shot = None
            results.append(CheckResult(name, target_server_id or "-", exit_ip, "FAILED", f"执行异常: {e}", shot))
        finally:
            context.close()
            browser.close()

    return results
