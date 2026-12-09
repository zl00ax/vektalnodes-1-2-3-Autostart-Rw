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
    status: str          # ONLINE / STARTED / RENEWED / FAILED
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


def _find_power_button(page: Page, action: str = "start"):
    """
    适配 VektalNodes (Pterodactyl + Blueprint 主题)：
    action="start"   -> 定位电源组第 1 个按钮（Start）
    action="restart" -> 定位电源组第 2 个按钮（Restart）
    """
    action = action.lower()
    if action == "restart":
        candidates = [
            'button:text-is("Restart")',
            'button[aria-label*="Restart" i]',
            'button[title*="Restart" i]',
            'button:has-text("Restart")',
        ]
        target_index = 1
        attr_name = "data-vektal-restart-btn"
    else:
        candidates = [
            'button:text-is("Start")',
            'button[aria-label*="Start" i]',
            'button[title*="Start" i]',
            'button:has-text("Start")',
        ]
        target_index = 0
        attr_name = "data-vektal-start-btn"

    for sel in candidates:
        locs = page.locator(sel)
        count = locs.count()
        for i in range(count):
            loc = locs.nth(i)
            try:
                if not loc.is_visible():
                    continue
                # 防止 :has-text("Start") 误匹配到 Restart 按钮
                if action == "start":
                    txt = (loc.inner_text() or "").strip().lower()
                    aria = (loc.get_attribute("aria-label") or "").strip().lower()
                    if "restart" in txt or "restart" in aria:
                        continue
                return loc
            except Exception:
                pass

    # Blueprint 纯图标电源按钮组兜底：寻找页面右上方包含 3 个按钮（绿 Start / 黄 Restart / 红 Stop）的容器
    js_find = """
    ({ targetIndex, attrName }) => {
      document.querySelectorAll(`[${attrName}]`).forEach(el => {
        el.removeAttribute(attrName);
      });
      const buttons = Array.from(document.querySelectorAll('button'));
      const minLeft = window.innerWidth * 0.45;

      // 优先检查直接兄弟按钮为 3 个的情况
      for (const btn of buttons) {
        const parent = btn.parentElement;
        if (!parent) continue;
        const siblings = Array.from(parent.children).filter(el => el.tagName === 'BUTTON');
        if (siblings.length === 3 && siblings[targetIndex] === btn) {
          const rect = btn.getBoundingClientRect();
          if (rect.width > 20 && rect.height > 20 && rect.top > 40 && rect.top < 500 && rect.left > minLeft) {
            btn.setAttribute(attrName, 'true');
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
          if (groupBtns.length === 3 && groupBtns[targetIndex] === btn) {
            btn.setAttribute(attrName, 'true');
            return true;
          }
          container = container.parentElement;
        }
      }
      return false;
    }
    """
    if page.evaluate(js_find, {"targetIndex": target_index, "attrName": attr_name}):
        return page.locator(f'button[{attr_name}="true"]').first
    return None


def _find_start_button(page: Page):
    return _find_power_button(page, "start")


def _find_restart_button(page: Page):
    return _find_power_button(page, "restart")


def _is_server_suspended(page: Page, name: str, verbose: bool = True) -> bool:
    """检测服务器是否处于 Suspended（暂停/锁定）状态"""
    try:
        body_text = page.locator("body").inner_text()
    except Exception:
        body_text = ""

    suspended_patterns = [
        r"Server\s+Suspended",
        r"SERVER\s+LOCKED",
        r"48-hour\s+active\s+cycle\s+ended",
        r"currently\s+suspended",
        r"Renew\s+Server\s+Now\s*-\s*FREE",
    ]
    matched = [p for p in suspended_patterns if re.search(p, body_text, re.IGNORECASE)]
    if matched:
        if verbose:
            log(name, f"检测到服务器处于 Suspended 状态 | 匹配特征={matched}")
        return True
    return False


def _find_renew_button(page: Page):
    """在 Suspended 页面查找免费续期按钮 (Renew Server Now - FREE)"""
    candidates = [
        'button:has-text("Renew Server Now")',
        'a:has-text("Renew Server Now")',
        '[role="button"]:has-text("Renew Server Now")',
        'button:has-text("Renew Server")',
        'a:has-text("Renew Server")',
        'button:has-text("Renew")',
        'a:has-text("Renew")',
    ]
    for sel in candidates:
        locs = page.locator(sel)
        count = locs.count()
        for i in range(count):
            loc = locs.nth(i)
            try:
                if loc.is_visible():
                    return loc
            except Exception:
                pass
    return None


def _renew_suspended_server(page: Page, srv_id: str, name: str) -> bool:
    """自动点击 Renew 按钮续期，并验证是否已解除 Suspended 状态"""
    renew_btn = _find_renew_button(page)
    if renew_btn is None:
        log(name, f"服务器 {srv_id} 处于 Suspended，但未找到可点击的 Renew 按钮")
        return False

    log(name, f"服务器 {srv_id} 处于 Suspended，正在点击 Renew 按钮续期...")
    try:
        renew_btn.scroll_into_view_if_needed()
    except Exception:
        pass
    human_sleep(0.6, 1.4)
    renew_btn.click()

    # 兼容可能出现的二次确认弹窗
    human_sleep(2.5, 4.0)
    confirm_selectors = [
        'button:text-is("Confirm")',
        'button:has-text("Confirm")',
        'button:has-text("Yes, renew")',
        'button:has-text("Restore Server")',
    ]
    for sel in confirm_selectors:
        confirm_btn = page.locator(sel).first
        if confirm_btn.count() > 0:
            try:
                if confirm_btn.is_visible() and not confirm_btn.is_disabled():
                    log(name, f"检测到续期确认弹窗，点击确认按钮 ({sel})...")
                    confirm_btn.click()
                    human_sleep(2.5, 4.0)
                    break
            except Exception:
                pass

    _safe_wait_networkidle(page, timeout=15000)
    human_sleep(3.5, 5.5)

    # 若点击续期后跳转到其他页面，重新回到当前服务器控制台
    if srv_id not in page.url:
        log(name, f"续期后页面跳转至 {page.url}，正在返回服务器控制台 {srv_id} ...")
        page.goto(f"{PANEL_BASE}/server/{srv_id}", wait_until="domcontentloaded")
        _safe_wait_networkidle(page, timeout=15000)
        human_sleep(3.0, 5.0)

    if not _is_server_suspended(page, name, verbose=False):
        log(name, f"服务器 {srv_id} 已成功解除 Suspended 状态")
        return True

    # 兜底刷新一次页面，防止前端 SPA 状态未自动刷新
    log(name, f"页面仍显示 Suspended，刷新控制台核验续期结果...")
    page.reload(wait_until="domcontentloaded")
    _safe_wait_networkidle(page, timeout=15000)
    human_sleep(4.0, 6.0)

    if not _is_server_suspended(page, name, verbose=False):
        log(name, f"刷新后确认服务器 {srv_id} 已解除 Suspended 状态")
        return True

    log(name, f"服务器 {srv_id} 点击 Renew 后仍处于 Suspended 状态，续期失败")
    return False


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


def _restart_or_start_after_renew(
    page: Page,
    name: str,
    srv_id: str,
    exit_ip: str,
    safe_name: str,
    screenshot_dir: str,
) -> CheckResult:
    """续期成功后等待控制台同步，并自动启动或重启服务器"""
    log(name, f"服务器 {srv_id} 续期完成，等待 10 秒同步 WebSocket 实时状态...")
    human_sleep(9.0, 12.0)

    for attempt in range(2):
        start_btn = _find_start_button(page)
        restart_btn = _find_restart_button(page)
        offline = _is_server_offline(page, start_btn, name)

        start_clickable = False
        restart_clickable = False
        try:
            start_clickable = start_btn is not None and not start_btn.is_disabled()
        except Exception:
            pass
        try:
            restart_clickable = restart_btn is not None and not restart_btn.is_disabled()
        except Exception:
            pass

        # 离线优先点 Start 开机；在线则点 Restart 重启
        if offline and start_clickable:
            log(name, f"续期后服务器 {srv_id} 处于 Offline，点击 Start 启动服务器...")
            start_btn.click()
            human_sleep(12.0, 16.0)
            shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_renewed_started.png")
            page.screenshot(path=shot, full_page=False)
            return CheckResult(
                name, srv_id, exit_ip, "RENEWED", "检测到 Suspended，已自动续期并点击 Start 启动服务器", shot
            )

        if restart_clickable:
            log(name, f"续期后点击 Restart 重启服务器 {srv_id}...")
            restart_btn.click()
            human_sleep(12.0, 16.0)
            shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_renewed_restarted.png")
            page.screenshot(path=shot, full_page=False)
            return CheckResult(
                name, srv_id, exit_ip, "RENEWED", "检测到 Suspended，已自动续期并点击 Restart 重启服务器", shot
            )

        if start_clickable:
            log(name, f"续期后点击 Start 启动服务器 {srv_id}...")
            start_btn.click()
            human_sleep(12.0, 16.0)
            shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_renewed_started.png")
            page.screenshot(path=shot, full_page=False)
            return CheckResult(
                name, srv_id, exit_ip, "RENEWED", "检测到 Suspended，已自动续期并点击 Start 启动服务器", shot
            )

        if attempt == 0:
            log(name, f"续期后电源按钮暂不可用（可能正在初始化/启动中），等待 8 秒后重试...")
            human_sleep(7.0, 9.0)

    shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_renewed_post_check.png")
    page.screenshot(path=shot, full_page=False)
    if offline:
        return CheckResult(
            name, srv_id, exit_ip, "FAILED", "检测到 Suspended 且已自动续期，但未找到可点击的 Start/Restart 按钮", shot
        )
    return CheckResult(
        name, srv_id, exit_ip, "RENEWED", "检测到 Suspended，已自动续期（服务器已自动开机或正在启动中）", shot
    )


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

                # 新增：优先检测是否处于 Suspended 状态，自动续期并在续期后重启/启动
                if _is_server_suspended(page, name):
                    renewed = _renew_suspended_server(page, srv_id, name)
                    if renewed:
                        results.append(
                            _restart_or_start_after_renew(
                                page, name, srv_id, exit_ip, safe_name, screenshot_dir
                            )
                        )
                    else:
                        shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_renew_failed.png")
                        page.screenshot(path=shot, full_page=False)
                        results.append(
                            CheckResult(name, srv_id, exit_ip, "FAILED", "检测到 Suspended，但自动续期失败", shot)
                        )
                else:
                    # 保持原有检测与开机逻辑不变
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
