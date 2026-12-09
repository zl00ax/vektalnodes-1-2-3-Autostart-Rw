import hashlib
import json
import os
import random
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from patchright.sync_api import sync_playwright, Page

PANEL_BASE = "https://panel.vektalnodes.in"
SITE_BASE = "https://vektalnodes.in"

COUNTRY_LOCALE_MAP = {
    "US": "en-US",
    "GB": "en-GB",
    "UK": "en-GB",
    "SG": "en-SG",
    "CA": "en-CA",
    "AU": "en-AU",
    "NZ": "en-NZ",
    "IE": "en-IE",
    "IN": "en-IN",
    "JP": "ja-JP",
    "KR": "ko-KR",
    "DE": "de-DE",
    "FR": "fr-FR",
    "NL": "nl-NL",
    "ES": "es-ES",
    "IT": "it-IT",
    "BR": "pt-BR",
    "HK": "zh-HK",
    "TW": "zh-TW",
}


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


def _seeded_rng(identity: str, salt: str = "") -> random.Random:
    digest = hashlib.sha256(f"{identity}|{salt}".encode("utf-8")).hexdigest()
    return random.Random(int(digest[:16], 16))


def _build_account_profile(identity: str, account: dict, ip_info: dict | None = None) -> dict:
    """
    为每个账号生成稳定且相互独立的设备指纹档案（同一账号跨次运行保持一致，不同账号各不相同）：
    - 分辨率 / 屏幕尺寸 / DPR
    - 时区与语言（优先账号显式配置，其次自动对齐代理出口 IP 地区，避免 IP 与时区冲突）
    - CPU 核数 / 内存 / WebGL 显卡信息 / Canvas & Audio 微扰种子
    - 独立打字节奏特征
    """
    seed_key = str(account.get("fingerprint_seed") or identity).strip()
    rng = _seeded_rng(seed_key, "vektal-device-v1")
    ip_info = ip_info or {}

    screen_pool = [
        {"width": 1366, "height": 768, "dpr": 1},
        {"width": 1440, "height": 900, "dpr": 1},
        {"width": 1536, "height": 864, "dpr": 1.25},
        {"width": 1600, "height": 900, "dpr": 1},
        {"width": 1680, "height": 1050, "dpr": 1},
        {"width": 1920, "height": 1080, "dpr": 1},
        {"width": 1280, "height": 800, "dpr": 1.5},
        {"width": 1440, "height": 900, "dpr": 2},
        {"width": 1512, "height": 982, "dpr": 2},
        {"width": 1360, "height": 768, "dpr": 1},
    ]
    chosen_screen = rng.choice(screen_pool)
    vp_h = max(620, chosen_screen["height"] - rng.choice([68, 76, 84, 92, 104]))
    viewport = {"width": chosen_screen["width"], "height": vp_h}
    screen = {"width": chosen_screen["width"], "height": chosen_screen["height"]}

    webgl_pool = [
        ("Intel Inc.", "ANGLE (Intel, Intel(R) UHD Graphics 630 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
        ("Intel Inc.", "ANGLE (Intel, Intel(R) Iris(R) Xe Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)"),
        ("NVIDIA Corporation", "ANGLE (NVIDIA, NVIDIA GeForce GTX 1660 SUPER Direct3D11 vs_5_0 ps_5_0, D3D11)"),
        ("NVIDIA Corporation", "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
        ("AMD", "ANGLE (AMD, AMD Radeon RX 580 Series Direct3D11 vs_5_0 ps_5_0, D3D11)"),
        ("AMD", "ANGLE (AMD, AMD Radeon(TM) Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)"),
        ("Intel Open Source Technology Center", "Mesa Intel(R) UHD Graphics 620 (KBL GT2)"),
        ("Intel", "Mesa Intel(R) Xe Graphics (TGL GT2)"),
    ]
    webgl_vendor, webgl_renderer = rng.choice(webgl_pool)

    # 时区优先使用用户显式配置；未配置时自动对齐代理出口 IP 时区
    explicit_tz = (account.get("timezone") or "").strip()
    detected_tz = (ip_info.get("timezone") or "").strip()
    timezone_id = explicit_tz or detected_tz or "Asia/Singapore"
    tz_source = "配置指定" if explicit_tz else ("出口IP自动匹配" if detected_tz else "默认兜底")

    # 语言优先使用用户显式配置；未配置时按出口 IP 国家自动映射
    explicit_locale = (account.get("locale") or "").strip()
    detected_cc = (ip_info.get("country") or "").strip().upper()
    locale = explicit_locale or COUNTRY_LOCALE_MAP.get(detected_cc, "en-US")
    primary_lang = locale.split("-")[0]
    if primary_lang == "en":
        accept_lang = f"{locale},en;q=0.9"
        languages = [locale, "en"] if locale != "en" else ["en-US", "en"]
    else:
        accept_lang = f"{locale},{primary_lang};q=0.9,en-US;q=0.8,en;q=0.7"
        languages = [locale, primary_lang, "en-US", "en"]

    type_min = rng.randint(42, 72)
    type_max = type_min + rng.randint(45, 85)

    return {
        "viewport": viewport,
        "screen": screen,
        "device_scale_factor": chosen_screen["dpr"],
        "timezone_id": timezone_id,
        "tz_source": tz_source,
        "locale": locale,
        "accept_language": accept_lang,
        "languages": languages,
        "hardware_concurrency": rng.choice([4, 6, 8, 12, 16]),
        "device_memory": rng.choice([4, 8, 16]),
        "webgl_vendor": webgl_vendor,
        "webgl_renderer": webgl_renderer,
        "canvas_seed": rng.randint(10000, 999999),
        "audio_noise": rng.uniform(1e-7, 9e-7),
        "type_delay_range": (type_min, type_max),
    }


def _build_fingerprint_script(profile: dict) -> str:
    """
    注入确定性的单账号设备指纹隔离脚本：
    不篡改 User-Agent / Sec-CH-UA，保持与 Patchright 内核及 Cloudflare TLS 指纹一致，
    仅隔离容易导致同机多号关联的硬件参数、WebGL、Canvas 与 AudioContext 指纹。
    """
    cfg = json.dumps(
        {
            "hardwareConcurrency": profile["hardware_concurrency"],
            "deviceMemory": profile["device_memory"],
            "languages": profile["languages"],
            "webglVendor": profile["webgl_vendor"],
            "webglRenderer": profile["webgl_renderer"],
            "canvasSeed": profile["canvas_seed"],
            "audioNoise": profile["audio_noise"],
            "screenWidth": profile["screen"]["width"],
            "screenHeight": profile["screen"]["height"],
        },
        ensure_ascii=False,
    )
    return f"""
(() => {{
  const CFG = {cfg};

  const defineProp = (obj, prop, value) => {{
    try {{
      Object.defineProperty(obj, prop, {{
        get: () => value,
        configurable: true,
      }});
    }} catch (e) {{}}
  }};

  // 1. 硬件与语言属性隔离
  defineProp(Navigator.prototype, 'hardwareConcurrency', CFG.hardwareConcurrency);
  defineProp(Navigator.prototype, 'deviceMemory', CFG.deviceMemory);
  defineProp(Navigator.prototype, 'languages', Object.freeze(CFG.languages.slice()));
  defineProp(Screen.prototype, 'width', CFG.screenWidth);
  defineProp(Screen.prototype, 'height', CFG.screenHeight);
  defineProp(Screen.prototype, 'availWidth', CFG.screenWidth);
  defineProp(Screen.prototype, 'availHeight', Math.max(600, CFG.screenHeight - 40));

  // 2. WebGL 渲染器隔离（避免全部账号暴露相同的 Google SwiftShader）
  const patchWebGL = (proto) => {{
    if (!proto || !proto.getParameter) return;
    const origGetParameter = proto.getParameter;
    proto.getParameter = function(param) {{
      if (param === 37445) return CFG.webglVendor;    // UNMASKED_VENDOR_WEBGL
      if (param === 37446) return CFG.webglRenderer;  // UNMASKED_RENDERER_WEBGL
      return origGetParameter.apply(this, arguments);
    }};
  }};
  if (typeof WebGLRenderingContext !== 'undefined') patchWebGL(WebGLRenderingContext.prototype);
  if (typeof WebGL2RenderingContext !== 'undefined') patchWebGL(WebGL2RenderingContext.prototype);

  // 3. Canvas 确定性微扰（同一账号每次一致，不同账号哈希不同）
  const addCanvasNoise = (ctx, width, height) => {{
    try {{
      if (!ctx || !width || !height) return;
      const w = Math.min(width, 64);
      const h = Math.min(height, 64);
      const img = CanvasRenderingContext2D.prototype.getImageData.call(ctx, 0, 0, w, h);
      const data = img.data;
      if (data.length >= 16) {{
        const idx = ((CFG.canvasSeed % Math.floor(data.length / 4)) * 4);
        const delta = (CFG.canvasSeed % 2 === 0) ? 1 : -1;
        data[idx] = Math.max(0, Math.min(255, data[idx] + delta));
        ctx.putImageData(img, 0, 0);
      }}
    }} catch (e) {{}}
  }};

  const origToDataURL = HTMLCanvasElement.prototype.toDataURL;
  HTMLCanvasElement.prototype.toDataURL = function() {{
    try {{
      const ctx = this.getContext('2d');
      if (ctx) addCanvasNoise(ctx, this.width, this.height);
    }} catch (e) {{}}
    return origToDataURL.apply(this, arguments);
  }};

  const origToBlob = HTMLCanvasElement.prototype.toBlob;
  if (origToBlob) {{
    HTMLCanvasElement.prototype.toBlob = function() {{
      try {{
        const ctx = this.getContext('2d');
        if (ctx) addCanvasNoise(ctx, this.width, this.height);
      }} catch (e) {{}}
      return origToBlob.apply(this, arguments);
    }};
  }}

  // 4. AudioContext 确定性微扰
  if (typeof AudioBuffer !== 'undefined' && AudioBuffer.prototype.getChannelData) {{
    const origGetChannelData = AudioBuffer.prototype.getChannelData;
    AudioBuffer.prototype.getChannelData = function() {{
      const res = origGetChannelData.apply(this, arguments);
      if (res && res.length > 0 && !res.__vektalNoised) {{
        try {{
          const step = Math.max(1, Math.floor(res.length / 16));
          for (let i = 0; i < res.length; i += step) {{
            res[i] = res[i] + CFG.audioNoise;
          }}
          Object.defineProperty(res, '__vektalNoised', {{ value: true }});
        }} catch (e) {{}}
      }}
      return res;
    }};
  }}
}})();
"""


def _safe_wait_networkidle(page: Page, timeout: int = 12000):
    try:
        page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        pass


def _sanitize_filename(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "_", name).strip("_") or "account"


def _human_click(page: Page, locator):
    """拟人化点击：先滚动到可视区并轻移鼠标到元素内随机偏移位置再点击"""
    locator.scroll_into_view_if_needed()
    try:
        box = locator.bounding_box()
        if box and box["width"] > 4 and box["height"] > 4:
            tx = box["x"] + box["width"] * random.uniform(0.28, 0.72)
            ty = box["y"] + box["height"] * random.uniform(0.28, 0.72)
            page.mouse.move(tx, ty, steps=random.randint(4, 10))
            human_sleep(0.12, 0.35)
            page.mouse.click(tx, ty)
            return
    except Exception:
        pass
    locator.click()


def _human_type(page: Page, locator, text: str, delay_range: tuple[int, int] = (45, 130)):
    _human_click(page, locator)
    human_sleep(0.25, 0.6)
    locator.fill("")
    low, high = delay_range
    for ch in text:
        page.keyboard.type(ch, delay=random.randint(low, high))


# ==================== 面板电源与状态检测 ====================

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
    """检测控制台是否处于 Suspended（暂停/锁定）状态"""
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
            log(name, f"检测到服务器处于 Suspended 状态 | 匹配特征={', '.join(matched)}")
        return True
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
            if disabled:
                return False
            return True
        except Exception as e:
            log(name, f"读取 Start 按钮状态异常: {e}")

    log(name, f"状态判定 | 未找到Start按钮 | uptime_offline={uptime_offline} | has_offline={has_offline_word}")
    return uptime_offline


# ==================== 主站登录与续期逻辑 ====================

def _check_confirm_checkbox(page: Page) -> bool:
    checkbox = page.locator('input[type="checkbox"]').first
    if checkbox.count() > 0:
        try:
            checkbox.scroll_into_view_if_needed()
            if checkbox.is_checked():
                return True
            if checkbox.is_visible():
                checkbox.check(timeout=5000)
                if checkbox.is_checked():
                    return True
        except Exception:
            pass

        try:
            box = checkbox.bounding_box()
            if box and box["width"] > 0 and box["height"] > 0:
                page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                human_sleep(0.3, 0.6)
                if checkbox.is_checked():
                    return True
        except Exception:
            pass

        try:
            label = page.locator('label:has(input[type="checkbox"]), label:has-text("I confirm")').first
            if label.count() > 0:
                lbox = label.bounding_box()
                if lbox:
                    page.mouse.click(lbox["x"] + 12, lbox["y"] + 14)
                    human_sleep(0.3, 0.6)
                    if checkbox.is_checked():
                        return True
        except Exception:
            pass

        try:
            checkbox.check(force=True)
            return checkbox.is_checked()
        except Exception:
            pass

    role_cb = page.locator('[role="checkbox"]').first
    if role_cb.count() > 0:
        role_cb.scroll_into_view_if_needed()
        if role_cb.get_attribute("aria-checked") != "true":
            role_cb.click()
            human_sleep(0.3, 0.6)
        return role_cb.get_attribute("aria-checked") == "true"

    return False


def _find_sign_in_button(page: Page):
    selectors = [
        'button[type="submit"]:has-text("Sign In")',
        'button:has-text("Sign In")',
        'button[type="submit"]',
    ]
    for sel in selectors:
        loc = page.locator(sel).first
        if loc.count() > 0:
            return loc
    return None


def _extract_next_renewal_hint(body_text: str) -> str:
    m = re.search(r"Next renewal\s+([0-9a-zA-Z\s]+?remaining)", body_text, re.IGNORECASE)
    if m:
        return f"下次续期剩余: {m.group(1).strip()}"
    m2 = re.search(r"Renewal window ends\s+([0-9a-zA-Z\s]+?remaining)", body_text, re.IGNORECASE)
    if m2:
        return f"恢复窗口剩余: {m2.group(1).strip()}"
    return ""


def _is_active_text(body_text: str) -> bool:
    return (
        "Renewal successful" in body_text
        or "Free renewal cycle is active" in body_text
        or ("Current" in body_text and "Renewal required" not in body_text)
    )


def _goto_renewal_page(page: Page, name: str, prefer_nav_click: bool = True):
    """确保进入主站 /renewal-costs 页面"""
    if prefer_nav_click:
        renew_nav = page.locator('a[href*="renewal"], a:has-text("Renew Server")').first
        if renew_nav.count() > 0 and renew_nav.is_visible():
            log(name, "主站：点击左侧 Renew Server 导航...")
            _human_click(page, renew_nav)
            try:
                page.wait_for_url(lambda u: "renewal" in u, timeout=12000)
            except Exception:
                log(name, f"主站：导航点击未跳转到续期页（当前 URL: {page.url}），改用直达 /renewal-costs")

    if "renewal" not in page.url:
        page.goto(f"{SITE_BASE}/renewal-costs", wait_until="domcontentloaded")

    _safe_wait_networkidle(page, timeout=12000)
    human_sleep(3.5, 5.5)
    log(name, f"主站：当前所在页面: {page.url}")


def _find_enabled_renew_buttons(page: Page):
    """仅在 /renewal-costs 页面主体中查找可点击的续期按钮，严格排除侧边栏导航"""
    if "renewal" not in page.url:
        return []

    buttons = []
    primary = page.locator('button:has-text("Renew for FREE")')
    for i in range(primary.count()):
        btn = primary.nth(i)
        try:
            if btn.is_visible() and not btn.is_disabled():
                buttons.append(btn)
        except Exception:
            pass
    if buttons:
        return buttons

    fallback = page.locator('main button:has-text("Renew")')
    for i in range(fallback.count()):
        btn = fallback.nth(i)
        try:
            txt = (btn.inner_text() or "").strip()
            low = txt.lower()
            if not txt or "renewing" in low or "renew server" in low:
                continue
            if btn.is_visible() and not btn.is_disabled():
                buttons.append(btn)
        except Exception:
            pass
    return buttons


def _login_panel(
    page: Page,
    username: str,
    password: str,
    name: str,
    delay_range: tuple[int, int] = (45, 130),
) -> tuple[bool, str]:
    """登录控制面板 panel.vektalnodes.in"""
    log(name, "正在打开面板登录页 /auth/login ...")
    page.goto(f"{PANEL_BASE}/auth/login", wait_until="domcontentloaded")
    _safe_wait_networkidle(page, timeout=12000)
    human_sleep(2.5, 4.0)

    page_title = (page.title() or "").lower()
    if "just a moment" in page_title or "attention required" in page_title:
        log(name, "面板：检测到 Cloudflare 检查，等待通过...")
        human_sleep(6.0, 9.0)

    log(name, "输入面板账号与密码...")
    user_input = page.locator('input[name="username"], input[type="email"]').first
    pwd_input = page.locator('input[name="password"], input[type="password"]').first
    user_input.wait_for(state="visible", timeout=20000)
    _human_type(page, user_input, username, delay_range=delay_range)
    human_sleep(0.5, 1.2)

    pwd_input.wait_for(state="visible", timeout=10000)
    _human_type(page, pwd_input, password, delay_range=delay_range)
    human_sleep(0.7, 1.4)

    log(name, "点击 Login 提交登录，等待跳转...")
    _human_click(page, page.locator('button[type="submit"]').first)
    try:
        page.wait_for_url(lambda u: "/auth/login" not in u, timeout=25000)
    except Exception:
        pass
    _safe_wait_networkidle(page, timeout=12000)
    human_sleep(2.0, 3.5)

    if "/auth/login" in page.url:
        log(name, f"仍在面板登录页 ({page.url})，判定登录失败")
        return False, "登录失败（密码错误、触发验证码或代理过慢）"

    log(name, f"面板登录成功，当前页面: {page.url}")
    return True, ""


def _ensure_site_logged_in(
    page: Page,
    site_email: str,
    site_password: str,
    name: str,
    delay_range: tuple[int, int] = (45, 130),
) -> tuple[bool, str]:
    """确保已登录主站 vektalnodes.in（同一浏览器会话内已登录时自动跳过）"""
    log(name, "主站：检查主站登录会话，访问 /renewal-costs ...")
    page.goto(f"{SITE_BASE}/renewal-costs", wait_until="domcontentloaded")
    _safe_wait_networkidle(page, timeout=12000)
    human_sleep(2.5, 4.0)

    page_title = (page.title() or "").lower()
    if "just a moment" in page_title or "attention required" in page_title:
        log(name, "主站：检测到 Cloudflare 检查，等待自动通过...")
        human_sleep(6.0, 9.0)
        page_title = (page.title() or "").lower()
        if "just a moment" in page_title or "attention required" in page_title:
            return False, "主站触发 Cloudflare 盾拦截，建议更换纯净度更高的节点"

    if "/login" not in page.url and SITE_BASE in page.url:
        log(name, f"主站会话已有效，当前页面: {page.url}")
        return True, ""

    if "/login" not in page.url:
        log(name, "主站：正在打开主站登录页 /login ...")
        page.goto(f"{SITE_BASE}/login", wait_until="domcontentloaded")
        _safe_wait_networkidle(page, timeout=12000)
        human_sleep(2.5, 4.0)

    log(name, "主站：输入邮箱与密码...")
    email_input = page.locator('input[type="email"], input[name="email"], input[placeholder*="email" i]').first
    pwd_input = page.locator('input[type="password"], input[name="password"]').first

    email_input.wait_for(state="visible", timeout=20000)
    _human_type(page, email_input, site_email, delay_range=delay_range)
    human_sleep(0.6, 1.3)

    pwd_input.wait_for(state="visible", timeout=10000)
    _human_type(page, pwd_input, site_password, delay_range=delay_range)
    human_sleep(0.7, 1.5)

    log(name, "主站：勾选 I confirm 年龄与条款复选框...")
    if not _check_confirm_checkbox(page):
        return False, "主站登录未能勾选年龄与条款确认复选框"

    human_sleep(0.6, 1.4)

    sign_in_btn = _find_sign_in_button(page)
    if sign_in_btn is None:
        return False, "主站登录页未找到 Sign In 按钮"

    for _ in range(10):
        if not sign_in_btn.is_disabled():
            break
        time.sleep(0.5)

    if sign_in_btn.is_disabled():
        return False, "主站勾选确认框后 Sign In 按钮仍处于禁用状态"

    log(name, "主站：点击 Sign In 登录...")
    _human_click(page, sign_in_btn)
    try:
        page.wait_for_url(lambda u: "/login" not in u, timeout=25000)
    except Exception:
        pass
    _safe_wait_networkidle(page, timeout=12000)
    human_sleep(2.5, 4.5)

    if "/login" in page.url:
        return False, "主站登录失败（请检查邮箱/密码或查看截图；若主站与面板账号不同，请在配置中设置 site_email/site_password）"

    log(name, f"主站登录成功，当前页面: {page.url}")
    return True, ""


def _renew_via_main_site(
    page: Page,
    site_email: str,
    site_password: str,
    srv_id: str,
    name: str,
    delay_range: tuple[int, int] = (45, 130),
) -> tuple[bool, str, str]:
    """
    通过主站 vektalnodes.in 完成免费续期。
    返回: (是否续期成功, 详情/错误消息, 下次续期提示)
    """
    if not site_email or not site_password:
        return False, "缺少主站登录邮箱或密码（email/site_email 或 password/site_password）", ""

    ok, err = _ensure_site_logged_in(page, site_email, site_password, name, delay_range=delay_range)
    if not ok:
        return False, err, ""

    if "renewal" not in page.url:
        _goto_renewal_page(page, name, prefer_nav_click=True)
    else:
        human_sleep(2.5, 4.0)

    renew_buttons = _find_enabled_renew_buttons(page)
    if renew_buttons:
        clicked_count = 0
        for _ in range(len(renew_buttons)):
            current_btns = _find_enabled_renew_buttons(page)
            if not current_btns:
                break
            target_btn = current_btns[0]
            btn_label = (target_btn.inner_text() or "").strip()
            log(name, f"主站：检测到可续期按钮 '{btn_label}'，准备点击...")
            human_sleep(0.8, 1.6)
            _human_click(page, target_btn)
            clicked_count += 1

            deadline = time.time() + 25
            while time.time() < deadline:
                if "renewal" not in page.url:
                    log(name, f"主站：点击续期后页面跳转到了: {page.url}")
                    break
                txt = page.locator("body").inner_text()
                if _is_active_text(txt):
                    log(name, "主站：页面已确认续期成功或进入活跃状态")
                    break
                time.sleep(1.0)
            human_sleep(2.5, 4.0)

        if "renewal" not in page.url:
            log(name, "主站：续期后页面不在 /renewal-costs，重新进入续期页核验状态...")
            _goto_renewal_page(page, name, prefer_nav_click=False)

        final_text = page.locator("body").inner_text()
        hint = _extract_next_renewal_hint(final_text)

        if _is_active_text(final_text) or "Renewals look healthy" in final_text:
            log(name, f"主站：续期成功（已点击 {clicked_count} 台服务器）{('；' + hint) if hint else ''}")
            return True, f"已在主站完成续期（点击 {clicked_count} 次）", hint

        return (
            False,
            f"主站已点击续期按钮({clicked_count}次)，但未确认进入活跃状态（URL: {page.url}）",
            hint,
        )

    body_text = page.locator("body").inner_text()
    hint = _extract_next_renewal_hint(body_text)
    if _is_active_text(body_text) or "Renewals look healthy" in body_text:
        log(name, f"主站显示账号已处于活跃期，返回控制台核验服务器 {srv_id} ...")
        return True, "主站显示已处于活跃期", hint

    return False, f"主站未识别到可点击的 Renew for FREE 按钮（URL: {page.url}）", hint


def _return_to_panel_and_wait_unsuspend(
    page: Page,
    srv_id: str,
    username: str,
    password: str,
    name: str,
    delay_range: tuple[int, int] = (45, 130),
) -> bool:
    """续期完成后切回面板控制台，等待后台同步解除 Suspended 状态"""
    target_url = f"{PANEL_BASE}/server/{srv_id}"
    log(name, f"等待 4 秒同步面板解封状态，准备返回控制台 {target_url} ...")
    human_sleep(3.5, 5.0)

    page.goto(target_url, wait_until="domcontentloaded")
    _safe_wait_networkidle(page, timeout=15000)
    human_sleep(3.0, 5.0)

    if "/auth/login" in page.url:
        log(name, "返回面板时会话已失效，重新登录面板...")
        ok, _ = _login_panel(page, username, password, name, delay_range=delay_range)
        if not ok:
            return False
        page.goto(target_url, wait_until="domcontentloaded")
        _safe_wait_networkidle(page, timeout=15000)
        human_sleep(3.0, 5.0)

    for attempt in range(3):
        if not _is_server_suspended(page, name, verbose=False):
            log(name, f"面板已确认服务器 {srv_id} 解除 Suspended 状态")
            return True
        if attempt < 2:
            log(name, f"面板暂仍显示 Suspended，等待 6 秒后刷新核验 ({attempt + 1}/2)...")
            human_sleep(5.5, 7.5)
            page.reload(wait_until="domcontentloaded")
            _safe_wait_networkidle(page, timeout=15000)
            human_sleep(2.5, 4.0)

    log(name, f"主站续期后，面板控制台 {srv_id} 仍显示 Suspended")
    return False


def _restart_or_start_after_renew(
    page: Page,
    name: str,
    srv_id: str,
    exit_ip: str,
    safe_name: str,
    screenshot_dir: str,
    renew_hint: str = "",
) -> CheckResult:
    """解除 Suspended 后同步 WebSocket 状态，并自动启动或重启服务器"""
    hint_suffix = f"（{renew_hint}）" if renew_hint else ""
    log(name, f"服务器 {srv_id} 已解封，等待 10 秒同步 WebSocket 实时状态...")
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

        if offline and start_clickable:
            log(name, f"续期后服务器 {srv_id} 处于 Offline，点击 Start 启动服务器...")
            _human_click(page, start_btn)
            human_sleep(12.0, 16.0)
            shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_renewed_started.png")
            page.screenshot(path=shot, full_page=False)
            return CheckResult(
                name,
                srv_id,
                exit_ip,
                "RENEWED",
                f"检测到 Suspended，已在主站自动续期并点击 Start 启动服务器{hint_suffix}",
                shot,
            )

        if restart_clickable:
            log(name, f"续期后点击 Restart 重启服务器 {srv_id}...")
            _human_click(page, restart_btn)
            human_sleep(12.0, 16.0)
            shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_renewed_restarted.png")
            page.screenshot(path=shot, full_page=False)
            return CheckResult(
                name,
                srv_id,
                exit_ip,
                "RENEWED",
                f"检测到 Suspended，已在主站自动续期并点击 Restart 重启服务器{hint_suffix}",
                shot,
            )

        if start_clickable:
            log(name, f"续期后点击 Start 启动服务器 {srv_id}...")
            _human_click(page, start_btn)
            human_sleep(12.0, 16.0)
            shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_renewed_started.png")
            page.screenshot(path=shot, full_page=False)
            return CheckResult(
                name,
                srv_id,
                exit_ip,
                "RENEWED",
                f"检测到 Suspended，已在主站自动续期并点击 Start 启动服务器{hint_suffix}",
                shot,
            )

        if attempt == 0:
            log(name, "续期后电源按钮暂不可用（可能正在初始化/启动中），等待 8 秒后重试...")
            human_sleep(7.0, 9.0)

    shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_renewed_post_check.png")
    page.screenshot(path=shot, full_page=False)
    if offline:
        return CheckResult(
            name,
            srv_id,
            exit_ip,
            "FAILED",
            f"检测到 Suspended 且已在主站续期，但未找到可点击的 Start/Restart 按钮{hint_suffix}",
            shot,
        )
    return CheckResult(
        name,
        srv_id,
        exit_ip,
        "RENEWED",
        f"检测到 Suspended，已在主站自动续期（服务器已自动开机或正在启动中）{hint_suffix}",
        shot,
    )


# ==================== 主流程入口 ====================

def run_account_check(
    account: dict,
    proxy_url: str,
    exit_ip: str,
    screenshot_dir: str = "screenshots",
    ip_info: dict | None = None,
) -> list[CheckResult]:
    os.makedirs(screenshot_dir, exist_ok=True)
    username = (account.get("username") or account.get("email") or "").strip()
    password = account.get("password", "")
    # 主站登录凭据默认复用 email/username 与 password，也支持单独配置 site_email/site_password
    site_email = (account.get("site_email") or account.get("email") or account.get("username") or "").strip()
    site_password = account.get("site_password") or password
    name = (account.get("name") or username or "Account").strip()
    target_server_id = account.get("server_id", "").strip()
    safe_name = _sanitize_filename(name)

    results: list[CheckResult] = []
    if not username or not password:
        results.append(CheckResult(name, "-", exit_ip, "FAILED", "账号配置缺少 username/email 或 password", None))
        return results

    profile = _build_account_profile(username, account, ip_info=ip_info)
    delay_range = profile["type_delay_range"]
    log(
        name,
        f"独立环境档案 | 分辨率={profile['viewport']['width']}x{profile['viewport']['height']}@{profile['device_scale_factor']}x "
        f"| 时区={profile['timezone_id']}({profile['tz_source']}) | 语言={profile['locale']} "
        f"| CPU={profile['hardware_concurrency']}C/{profile['device_memory']}G",
    )

    profile_dir = tempfile.mkdtemp(prefix=f"vektal_prof_{safe_name}_")

    try:
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=profile_dir,
                headless=True,
                proxy={"server": proxy_url},
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                    "--enforce-webrtc-ip-permission-check",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                ],
                viewport=profile["viewport"],
                screen=profile["screen"],
                locale=profile["locale"],
                timezone_id=profile["timezone_id"],
                device_scale_factor=profile["device_scale_factor"],
                extra_http_headers={"Accept-Language": profile["accept_language"]},
            )
            context.add_init_script(_build_fingerprint_script(profile))
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(45000)

            try:
                # 1. 登录控制面板
                logged_in, login_err = _login_panel(page, username, password, name, delay_range=delay_range)
                if not logged_in:
                    shot = os.path.join(screenshot_dir, f"{safe_name}_login_failed.png")
                    page.screenshot(path=shot, full_page=False)
                    results.append(CheckResult(name, "-", exit_ip, "FAILED", login_err, shot))
                    return results

                # 2. 等待首页服务器卡片渲染并收集服务器列表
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

                log(name, f"识别到服务器列表: {', '.join(server_hrefs) if server_hrefs else '空'}")

                if not server_hrefs:
                    shot = os.path.join(screenshot_dir, f"{safe_name}_no_server.png")
                    page.screenshot(path=shot, full_page=False)
                    results.append(CheckResult(name, "-", exit_ip, "FAILED", "首页未找到任何服务器卡片", shot))
                    return results

                # 3. 逐个进入服务器控制台检查状态
                for href in server_hrefs:
                    srv_id = href.rstrip("/").split("/")[-1]
                    log(name, f"正在进入服务器控制台: {srv_id} ...")

                    card = page.locator(f'a[href*="{srv_id}"]').first
                    if card.count() > 0 and card.is_visible():
                        _human_click(page, card)
                        try:
                            page.wait_for_url(lambda u: srv_id in u, timeout=15000)
                        except Exception:
                            pass

                    if srv_id not in page.url:
                        full_url = href if href.startswith("http") else f"{PANEL_BASE}{href}"
                        page.goto(full_url, wait_until="domcontentloaded")

                    # 等待 Wings WebSocket 建连并刷新实时状态
                    _safe_wait_networkidle(page, timeout=12000)
                    log(name, f"已进入 {page.url}，等待 10 秒同步 WebSocket 实时状态...")
                    human_sleep(9.0, 12.0)

                    # 分支 A：检测到 Suspended -> 跳转主站自动登录续期 -> 返回面板启动/重启
                    if _is_server_suspended(page, name):
                        renew_ok, renew_msg, renew_hint = _renew_via_main_site(
                            page, site_email, site_password, srv_id, name, delay_range=delay_range
                        )
                        if not renew_ok:
                            shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_site_renew_failed.png")
                            page.screenshot(path=shot, full_page=False)
                            results.append(
                                CheckResult(name, srv_id, exit_ip, "FAILED", f"检测到 Suspended，主站自动续期失败: {renew_msg}", shot)
                            )
                        else:
                            unsuspended = _return_to_panel_and_wait_unsuspend(
                                page, srv_id, username, password, name, delay_range=delay_range
                            )
                            if unsuspended:
                                results.append(
                                    _restart_or_start_after_renew(
                                        page, name, srv_id, exit_ip, safe_name, screenshot_dir, renew_hint=renew_hint
                                    )
                                )
                            else:
                                shot = os.path.join(screenshot_dir, f"{safe_name}_{srv_id}_still_suspended.png")
                                page.screenshot(path=shot, full_page=False)
                                results.append(
                                    CheckResult(
                                        name,
                                        srv_id,
                                        exit_ip,
                                        "FAILED",
                                        f"主站已续期（{renew_msg}），但返回面板后仍显示 Suspended，请检查截图",
                                        shot,
                                    )
                                )
                    else:
                        # 分支 B：未暂停，保持原有检测与自动开机逻辑不变
                        start_btn = _find_start_button(page)
                        offline = _is_server_offline(page, start_btn, name)

                        if offline:
                            if start_btn is not None and not start_btn.is_disabled():
                                log(name, f"服务器 {srv_id} 处于 Offline，点击 Start 按钮开机...")
                                _human_click(page, start_btn)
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
    finally:
        shutil.rmtree(profile_dir, ignore_errors=True)

    return results
