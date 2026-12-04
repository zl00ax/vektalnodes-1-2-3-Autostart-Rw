import hashlib
import os
import random
import re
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


def log(name: str, msg: str):
    """不使用方括号，避免多行 JSON Secret 触发 GitHub Actions 日志误打码"""
    print(f"INFO | {name} | {msg}", flush=True)


def human_sleep(min_s: float = 1.0, max_s: float = 2.6):
    time.sleep(random.uniform(min_s, max_s))


def _pick_viewport(identity: str) -> dict:
    pool = [
        {"width": 1366, "height": 768},
        {"width": 1440, "height": 900},
        {"width": 1536, "height": 864},
        {"width": 1600, "height": 900},
    ]
    idx = int(hashlib.sha256(identity.encode("utf-8")).hexdigest(), 16) % len(pool)
    return pool[idx]


def _safe_wait_networkidle(page: Page, timeout: int = 12000):
    try:
        page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        pass


def _sanitize_filename(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "_", name).strip("_") or "account"


def _human_type(page: Page, locator, text: str):
    locator.scroll_into_view_if_needed()
    locator.click()
    human_sleep(0.25, 0.6)
    locator.fill("")
    for ch in text:
        page.keyboard.type(ch, delay=random.randint(45, 130))


def _find_start_button(page: Page):
    """
    适配 VektalNodes (Pterodactyl + Blueprint 主题)：
    优先匹配带文字/aria-label 的 Start 按钮；若为纯图标按钮，定位右上角 3 个电源按钮组中的第一个（绿色播放键）。
    """
    candidates = [
        'button:has-text("Start")',
        'button[aria-label*="Start" i]',
        'button[title*="Start" i]',
    ]
    for sel in candidates:
        loc = page.locator(sel).first
        if loc.count() > 0:
            try:
                if loc.is_visible():
                    return loc
            except Exception:
                pass

    # Blueprint 纯图标电源按钮组兜底：寻找页面右上方包含 3 个按钮（绿 Start / 黄 Restart / 红 Stop）的容器
    js_find = """
    () => {
      document.querySelectorAll('[data-vektal-start-btn]').forEach(el => {
        el.removeAttribute('data-vektal-start-btn');
      });
      const buttons = Array.from(document.querySelectorAll('button'));
      const minLeft = window.innerWidth * 0.45;

      // 优先检查直接兄弟按钮为 3 个的情况
      for (const btn of buttons) {
        const parent = btn.parentElement;
        if (!parent) continue;
        const siblings = Array.from(parent.children).filter(el => el.tagName === 'BUTTON');
        if (siblings.length === 3 && siblings[0] === btn) {
          const rect = btn.getBoundingClientRect();
          if (rect.width > 20 && rect.height > 20 && rect.top > 40 && rect.top < 500 && rect.left > minLeft) {
            btn.setAttribute('data-vektal-start-btn', 'true');
            return true;
          }
        }
      }

      // 兜底：若按钮外包了 tooltip wrapper，向上找最近包含恰好 3 个可见按钮的容器
      for (const btn of buttons) {
        const rect = btn.getBoundingClientRect();
        if (!(rect.width > 20 && rect.height > 20 && rect.top > 40 && rect.top < 500 && rect.left > minLeft)) {
          continue;
        }
        let container = btn.parentElement;
        for (let depth = 0; depth < 3 && container; depth++) {
          const groupBtns = Array.from(container.querySelectorAll('button')).filter(b => {
            const r = b.getBoundingClientRect();
            return r.width > 20 && r.height > 20;
          });
          if (groupBtns.length === 3 && groupBtns[0] === btn) {
            btn.setAttribute('data-vektal-start-btn', 'true');
            return true;
          }
          container = container.parentElement;
        }
      }
      return false;
    }
    """
    if page.evaluate(js_find):
        return page.locator('button[data-vektal-start-btn="true"]').first
    return None


def _is_server_offline(page: Page, start_btn, name: str) -> bool:
    """结合 Uptime 文本与 Start 按钮可用状态判断是否离线，并输出判定日志"""
    body_text = page.locator("body").inner_text()
    uptime_offline = bool(re.search(r"Uptime\s+Offline", body_text, re.IGNORECASE))
    has_offline_word = "offline" in body_text.lower()

    if start_btn is not None:
        try:
            disabled = start_btn.is_disabled()
            log(name, f"状态判定 | Start按钮已找到 | disabled={disabled} | uptime_offline={uptime_offline}")
            # Pterodactyl 处于 running/starting/stopping 时 Start 按钮为 disabled；仅 offline 时可点击
            if disabled:
                return False
            return True
        except Exception as e:
            log(name, f"读取 Start 按钮状态异常: {e}")

    log(name, f"状态判定 | 未找到Start按钮 | uptime_offline={uptime_offline} | has_offline={has_offline_word}")
    return uptime_offline


def run_account_check(
    account: dict,
    proxy_url: str,
    exit_ip: str,
    screenshot_dir: str = "screenshots",
) -> list[CheckResult]:
    os.makedirs(screenshot_dir, exist_ok=True)
    username = (account.get("username") or account.get("email") or "").strip()
    password = account.get("password", "")
    name = (account.get("name") or username or "Account").strip()
    target_server_id = account.get("server_id", "").strip()
    timezone_id = account.get("timezone", "Asia/Singapore")
    locale = account.get("locale", "en-US")
    safe_name = _sanitize_filename(name)

    results: list[CheckResult] = []
    if not username or not password:
        results.append(CheckResult(name, "-", exit_ip, "FAILED", "账号配置缺少 username/email 或 password", None))
        return results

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
            viewport=_pick_viewport(username),
            locale=locale,
            timezone_id=timezone_id,
            device_scale_factor=1,
        )
        page = context.new_page()
        page.set_default_timeout(45000)

        try:
            # 1. 打开登录页
            log(name, "正在打开面板登录页 /auth/login ...")
            page.goto(f"{PANEL_BASE}/auth/login", wait_until="domcontentloaded")
            _safe_wait_networkidle(page, timeout=12000)
            human_sleep(2.5, 4.0)

            page_title = (page.title() or "").lower()
            if "just a moment" in page_title or "attention required" in page_title:
                log(name, "检测到 Cloudflare 检查，等待通过...")
                human_sleep(6.0, 9.0)

            # 2. 拟人化输入账号密码
            log(name, "输入面板账号与密码...")
            user_input = page.locator('input[name="username"], input[type="email"]').first
            pwd_input = page.locator('input[name="password"], input[type="password"]').first
            user_input.wait_for(state="visible", timeout=20000)
            _human_type(page, user_input, username)
            human_sleep(0.5, 1.2)

            pwd_input.wait_for(state="visible", timeout=10000)
            _human_type(page, pwd_input, password)
            human_sleep(0.7, 1.4)

            # 3. 提交登录并显式等待 URL 离开 /auth/login（修复异步跳转竞态误报）
            log(name, "点击 Login 提交登录，等待跳转...")
            page.locator('button[type="submit"]').first.click()
            try:
                page.wait_for_url(lambda u: "/auth/login" not in u, timeout=25000)
            except Exception:
                pass
            _safe_wait_networkidle(page, timeout=12000)
            human_sleep(2.0, 3.5)

            if "/auth/login" in page.url:
                log(name, f"仍在登录页 ({page.url})，判定登录失败")
                shot = os.path.join(screenshot_dir, f"{safe_name}_login_failed.png")
                page.screenshot(path=shot, full_page=False)
                results.append(
                    CheckResult(name, "-", exit_ip, "FAILED", "登录失败（密码错误、触发验证码或代理过慢）", shot)
                )
                return results

            log(name, f"登录成功，当前页面: {page.url}")

            # 4. 等待首页服务器卡片渲染并收集服务器列表
            server_hrefs: list[str] = []
            if target_server_id:
                server_hrefs = [f"/server/{target_server_id}"]
            else:
                try:
                    page.locator('a[href*="/server/"]').first.wait_for(state="visible", timeout=15000)
                except Exception:
                    pass
                links = page.locator('a[href*="/server/"]').all()
                for lk in links:
                    href = lk.get_attribute("href")
                    if href and href not in server_hrefs:
                        server_hrefs.append(href)

            log(name, f"识别到服务器列表: {server_hrefs}")

            if not server_hrefs:
                shot = os.path.join(screenshot_dir, f"{safe_name}_no_server.png")
                page.screenshot(path=shot, full_page=False)
                results.append(
                    CheckResult(name, "-", exit_ip, "FAILED", "首页未找到任何服务器卡片", shot)
                )
                return results

            # 5. 逐个点进服务器控制台检查状态
            for href in server_hrefs:
                srv_id = href.rstrip("/").split("/")[-1]
                log(name, f"正在进入服务器控制台: {srv_id} ...")

                card = page.locator(f'a[href*="{srv_id}"]').first
                if card.count() > 0 and card.is_visible():
                    card.click()
                    try:
                        page.wait_for_url(lambda u: srv_id in u, timeout=15000)
                    except Exception:
                        pass

                if srv_id not in page.url:
                    full_url = href if href.startswith("http") else f"{PANEL_BASE}{href}"
                    page.goto(full_url, wait_until="domcontentloaded")

                # 等待 Wings WebSocket 建连并刷新实时状态（避免刚加载完误判）
                _safe_wait_networkidle(page, timeout=12000)
                log(name, f"已进入 {page.url}，等待 10 秒同步 WebSocket 实时状态...")
                human_sleep(9.0, 12.0)

                start_btn = _find_start_button(page)
                offline = _is_server_offline(page, start_btn, name)

                if offline:
                    if start_btn is not None and not start_btn.is_disabled():
                        log(name, f"服务器 {srv_id} 处于 Offline，点击 Start 按钮开机...")
                        start_btn.click()
                        human_sleep(12.0, 16.0)
                        shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_started.png")
                        page.screenshot(path=shot, full_page=False)
                        results.append(
                            CheckResult(name, srv_id, exit_ip, "STARTED", "检测到 Offline，已点击 Start 开机", shot)
                        )
                    else:
                        log(name, f"服务器 {srv_id} 处于 Offline，但未找到可点击的 Start 按钮")
                        shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_btn_missing.png")
                        page.screenshot(path=shot, full_page=False)
                        results.append(
                            CheckResult(name, srv_id, exit_ip, "FAILED", "检测到 Offline，但未找到可点击的 Start 按钮", shot)
                        )
                else:
                    log(name, f"服务器 {srv_id} 运行正常 (ONLINE)，无需操作")
                    shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_online.png")
                    page.screenshot(path=shot, full_page=False)
                    results.append(
                        CheckResult(name, srv_id, exit_ip, "ONLINE", "服务器运行正常，无需操作", shot)
                    )

                if len(server_hrefs) > 1:
                    page.goto(PANEL_BASE, wait_until="domcontentloaded")
                    human_sleep(2.0, 4.0)

        except Exception as e:
            log(name, f"执行异常: {e}")
            shot = os.path.join(screenshot_dir, f"{safe_name}_error.png")
            try:
                page.screenshot(path=shot, full_page=False)
            except Exception:
                shot = None
            results.append(CheckResult(name, target_server_id or "-", exit_ip, "FAILED", f"执行异常: {e}", shot))
        finally:
            context.close()
            browser.close()

    return results
