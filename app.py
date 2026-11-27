#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import ctypes
import os
import random
import re
import socket
import subprocess
import sys
import time
from urllib.parse import urlparse

import requests
from seleniumbase import SB

# ---------------- 环境变量 ----------------
EMAIL = os.environ.get("EMAIL") or ""
PASSWORD = os.environ.get("PASSWORD") or ""
TG_CHAT_ID = os.environ.get("TG_CHAT_ID") or ""
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN") or ""

IS_PROXY = (os.environ.get("IS_PROXY", "false").strip().lower() in ("1", "true", "yes", "on"))
PROXY_SERVER = os.environ.get("PROXY_SERVER", "").strip() or "socks5://127.0.0.1:1080"
HEADLESS = (os.environ.get("HEADLESS", "false").strip().lower() in ("1", "true", "yes", "on"))

BASE_URL = "https://bot-hosting.net"
BILLINGS_URL = f"{BASE_URL}/dash/billings"

if not (EMAIL and PASSWORD):
    print("ℹ️ 未配置 EMAIL 和 PASSWORD, 脚本终止。")
    sys.exit(1)


# ---------------- 通知 ----------------
def send_telegram_message(message: str):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("⚠️ Telegram 未配置，跳过通知")
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        resp = requests.post(
            url,
            json={"chat_id": TG_CHAT_ID, "text": message, "disable_web_page_preview": True},
            timeout=15,
        )
        if resp.ok:
            print("✅ Telegram 通知已发送")
        else:
            print(f"❌ Telegram 发送失败: HTTP {resp.status_code} {resp.text[:200]}")
    except Exception as e:
        print(f"❌ Telegram 发送失败: {e}")


def mask_email(email: str) -> str:
    if "@" in email:
        name, domain = email.split("@", 1)
        if len(name) > 4:
            return f"{name[:2]}****{name[-2:]}@{domain}"
        return f"{name}@{domain}"
    return email[:2] + "****"


def format_notification(status: str, extra: str = "", error: str = "", expiry_date: str = "") -> str:
    local_time = time.gmtime(time.time() + 8 * 3600)
    now = time.strftime("%Y-%m-%d %H:%M:%S", local_time)
    masked_email = mask_email(EMAIL)

    lines = [
        "🇫🇮 Bot-hosting 续期通知",
        "",
        f"{status}",
        f"👤 登录账户: {masked_email}",
    ]
    if expiry_date:
        lines.append(f"📅 到期时间: {expiry_date}")
    if extra:
        lines.append(extra)
    if error:
        lines.append(f"⚠️ 错误信息: {error}")
    lines.append(f"⏱️ 登录时间: {now}")
    return "\n".join(lines)


# ---------------- 基础工具 ----------------
def js(sb, script, default=None, errors=None):
    try:
        result = sb.execute_script(script)
        return default if result is None else result
    except Exception as e:
        if errors is not None:
            errors.append(f"execute_script: {type(e).__name__}: {e}")
        try:
            result = sb.cdp.evaluate("(function(){ " + script + " })()")
            return default if result is None else result
        except Exception as e2:
            if errors is not None:
                errors.append(f"cdp.evaluate: {type(e2).__name__}: {e2}")
            return default


def page_text(sb) -> str:
    text = js(sb, "return (document.body && document.body.innerText) || '';", "")
    if not text:
        try:
            text = sb.get_page_text()
        except Exception:
            text = ""
    return text or ""


def wait_for_any(sb, selectors, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for selector in selectors:
            try:
                if sb.is_element_present(selector):
                    return selector
            except Exception:
                pass
        time.sleep(0.5)
    return None


def wait_stable_text(sb, timeout=30, min_len=200, stable_for=3):
    """等待 SvelteKit 客户端渲染/接口数据加载完成（页面文本稳定）。"""
    deadline = time.time() + timeout
    last = ""
    stable = 0
    while time.time() < deadline:
        text = page_text(sb)
        if text == last and len(text) >= min_len:
            stable += 1
            if stable >= stable_for:
                return text
        else:
            stable = 0
        last = text
        sb.sleep(1)
    return last


def debug_page(sb, text):
    """只打印与续期相关的行，并对邮箱做脱敏，避免公开日志泄露账号信息。"""
    print(f"   [debug] url={sb.get_current_url()} text_len={len(text)}")
    for line in str(text).splitlines():
        if re.search(r"(renew|due|expire|plan|billing|free|deploy)", line, re.I):
            safe = line.replace(EMAIL, "***") if EMAIL else line
            print("   [debug] " + safe.strip()[:200])


def screenshot(sb, name: str):
    try:
        os.makedirs("screenshots", exist_ok=True)
        path = os.path.join("screenshots", f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.png")
        sb.save_screenshot(path)
        print(f"🖼️ 已保存截图: {path}")
    except Exception as e:
        print(f"⚠️ 保存截图失败: {e}")


def tcp_alive(host: str, port: int, timeout=2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


# ---------------- Turnstile ----------------
TURNSTILE_TOKEN_JS = """
try {
    if (window.turnstile && window.turnstile.getResponse) {
        var t = window.turnstile.getResponse();
        if (t) return t;
    }
} catch (e) {}
var el = document.querySelector('input[name="cf-turnstile-response"]');
return el ? (el.value || '') : '';
"""

TURNSTILE_EXISTS_JS = """
return document.querySelector(
    'input[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile'
) !== null;
"""

TURNSTILE_EXECUTE_JS = """
try {
    if (window.turnstile && window.turnstile.execute) { window.turnstile.execute(); return true; }
} catch (e) {}
return false;
"""

TS_COORDS_JS = """
function findWidget(root) {
    var els = root.querySelectorAll(
        'iframe[src*="challenges.cloudflare.com"], .cf-turnstile, [id*="cf-chl"]');
    for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width > 50 && r.height > 20) return els[i];
    }
    var all = root.querySelectorAll('*');
    for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) {
            var f = findWidget(all[j].shadowRoot);
            if (f) return f;
        }
    }
    return null;
}
function boxFromTokenInput() {
    var el = document.querySelector('input[name="cf-turnstile-response"]');
    var cur = el ? el.parentElement : null;
    for (var k = 0; k < 6 && cur; k++) {
        var r = cur.getBoundingClientRect();
        if (r.width > 100 && r.width < 600 && r.height > 30 && r.height < 140) return cur;
        cur = cur.parentElement;
    }
    return null;
}
var hit = findWidget(document) || boxFromTokenInput();
if (!hit) return null;
var hr = hit.getBoundingClientRect();
return {cx: Math.round(hr.x + 30), cy: Math.round(hr.y + hr.height / 2)};
"""


def diag_turnstile_dom(sb, errors=None):
    snap = js(sb, """
        var out = [];
        var ifr = document.querySelectorAll('iframe');
        out.push('top-doc iframes: ' + ifr.length);
        for (var i = 0; i < ifr.length; i++) {
            var r = ifr[i].getBoundingClientRect();
            out.push('iframe w=' + Math.round(r.width) + ' h=' + Math.round(r.height) + ' src=' + (ifr[i].src || '').slice(0, 90));
        }
        var ts = document.querySelectorAll('[class*="turnstile"], [id*="turnstile"], input[name="cf-turnstile-response"]');
        out.push('turnstile-ish elements: ' + ts.length);
        for (var j = 0; j < ts.length; j++) {
            var rr = ts[j].getBoundingClientRect();
            var cls = (typeof ts[j].className === 'string') ? ts[j].className : (ts[j].getAttribute('class') || '');
            out.push(' - ' + ts[j].tagName + ' class=' + cls + ' w=' + Math.round(rr.width) + ' h=' + Math.round(rr.height));
        }
        out.push('window.turnstile=' + (typeof window.turnstile) + ' readyState=' + document.readyState);
        return out.join('\\n');
    """, "")
    for line in str(snap).splitlines():
        print("   [diag] " + line)
    if errors:
        for err in errors:
            print("   [diag][exec-error] " + str(err)[:200])


def wait_turnstile_present(sb, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, TURNSTILE_EXISTS_JS, False):
            return True
        time.sleep(1)
    return False


def _activate_window():
    if os.name == "nt":
        return
    for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
        try:
            r = subprocess.run(
                ["xdotool", "search", "--onlyvisible", "--class", cls],
                capture_output=True, text=True, timeout=3,
            )
            wids = [w for w in r.stdout.strip().splitlines() if w.strip()]
            if wids:
                subprocess.run(
                    ["xdotool", "windowactivate", "--sync", wids[0]],
                    timeout=3, stderr=subprocess.DEVNULL,
                )
                time.sleep(0.2)
                return
        except Exception:
            pass
    try:
        subprocess.run(["xdotool", "getactivewindow", "windowactivate"], timeout=3, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _windows_mouse_click(x: int, y: int):
    try:
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.08)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.03)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
    except Exception:
        pass


def _xdotool_click(x: int, y: int):
    if os.name == "nt":
        _windows_mouse_click(x, y)
        return
    _activate_window()
    try:
        subprocess.run(["xdotool", "mousemove", "--sync", str(x), str(y)], timeout=3, stderr=subprocess.DEVNULL)
        time.sleep(0.15)
        subprocess.run(["xdotool", "click", "1"], timeout=2, stderr=subprocess.DEVNULL)
    except Exception:
        os.system(f"xdotool mousemove {x} {y} click 1 2>/dev/null")


def viewport_to_screen(sb, cx: int, cy: int):
    try:
        wi = js(
            sb,
            "return '' + (window.screenX || 0) + '|' + (window.screenY || 0) + '|' +"
            " window.outerHeight + '|' + window.innerHeight;",
            "",
        )
        parts = str(wi).split("|")
        sx, sy = int(float(parts[0] or 0)), int(float(parts[1] or 0))
        bar = max(0, int(float(parts[2] or 0)) - int(float(parts[3] or 0)))
        return int(cx) + sx, int(cy) + sy + bar
    except Exception:
        return int(cx), int(cy)


def turnstile_token(sb) -> str:
    token = js(sb, TURNSTILE_TOKEN_JS, "")
    return token if isinstance(token, str) else ""


def _click_turnstile(sb, locate_timeout=10) -> bool:
    coords = None
    errors = []
    deadline = time.time() + locate_timeout
    while time.time() < deadline:
        coords = js(sb, TS_COORDS_JS, None, errors)
        if coords:
            break
        time.sleep(1)
    if not coords:
        print("⚠️ 无法定位 Turnstile 坐标, 打印现场诊断:")
        diag_turnstile_dom(sb, errors)
        return False

    try:
        ax, ay = viewport_to_screen(sb, coords["cx"], coords["cy"])
        print(f"🖱️ 底层点击 Turnstile ({ax}, {ay})")
        _xdotool_click(ax, ay)
        time.sleep(3)
        return True
    except Exception as e:
        print(f"⚠️ 底层点击失败: {e}")
        return False


def click_turnstile(sb) -> bool:
    if _click_turnstile(sb):
        return True
    coords = js(sb, TS_COORDS_JS)
    if coords:
        try:
            if hasattr(sb, "cdp") and hasattr(sb.cdp, "gui_click_x_y"):
                print(f"🖱️ 坐标点击 Turnstile ({coords['cx']},{coords['cy']})")
                sb.cdp.gui_click_x_y(int(coords["cx"]), int(coords["cy"]))
                return True
        except Exception as e:
            print(f"⚠️ 坐标点击失败: {e}")
    try:
        if hasattr(sb, "cdp") and hasattr(sb.cdp, "click_captcha"):
            print("🖱️ 兜底调用 cdp 点击 ...")
            sb.cdp.click_captcha()
            return True
        print("⚠️ 当前 SeleniumBase 版本无 sb.cdp.click_captcha")
    except Exception as e:
        print(f"⚠️ click_captcha 出错: {e}")
    return False


def solve_turnstile(sb, timeout=90, tag="Turnstile", first_wait=6) -> bool:
    if turnstile_token(sb):
        print(f"✅ {tag}已通过(已获取 token)")
        return True

    deadline = time.time() + timeout
    next_click = time.time() + first_wait
    next_execute = time.time() + 3
    clicks = 0
    while time.time() < deadline:
        if turnstile_token(sb):
            print(f"✅ {tag}已通过(已获取 token)")
            return True
        if time.time() >= next_execute:
            js(sb, TURNSTILE_EXECUTE_JS, False)
            next_execute = time.time() + 15
        if time.time() >= next_click:
            clicks += 1
            print(f"🖱️ 第 {clicks} 次点击 Turnstile 验证框...")
            click_turnstile(sb)
            next_click = time.time() + 10 + random.uniform(0, 3)
        time.sleep(2)
    ok = bool(turnstile_token(sb))
    print(f"{'✅' if ok else '❌'} {tag}{'已通过' if ok else '未通过'}")
    return ok


def handle_turnstile(sb) -> bool:
    print("🛡️ 处理 Turnstile 验证...")
    return solve_turnstile(sb, timeout=90, tag="Turnstile", first_wait=6)


# ---------------- 日期 / 倒计时 ----------------
MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

DATE_PATTERNS = [
    (r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", lambda m: (int(m.group(1)), int(m.group(2)), int(m.group(3)))),
    (r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", lambda m: (int(m.group(3)), int(m.group(1)), int(m.group(2)))),
    (r"(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})",
     lambda m: (int(m.group(3)), MONTHS.get(m.group(2).lower()[:3], 0), int(m.group(1)))),
    (r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})",
     lambda m: (int(m.group(3)), MONTHS.get(m.group(1).lower()[:3], 0), int(m.group(2)))),
]


def _find_date(text: str):
    for pattern, parse in DATE_PATTERNS:
        for match in re.finditer(pattern, text):
            try:
                year, month, day = parse(match)
            except Exception:
                continue
            if 2000 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31:
                return f"{year}/{month:02d}/{day:02d}"
    return None


def extract_expiry_date(text: str):
    if not text:
        return None
    keywords = ["free renewal", "renewal due", "renews", "expires", "expiry", "due", "next renewal"]
    for keyword in keywords:
        for match in re.finditer(re.escape(keyword), text, re.I):
            segment = text[max(0, match.start() - 100): match.end() + 140]
            found = _find_date(segment)
            if found:
                return found
    return _find_date(text)


def extract_countdown(text: str):
    if not text:
        return None
    match = re.search(r"\b(\d{1,2}:\d{2}:\d{2})\b", text)
    return match.group(1) if match else None


def format_countdown(countdown_str: str) -> str:
    try:
        h, m, _ = countdown_str.split(":")
        h, m = int(h), int(m)
        return f"{h}h{m}min" if h > 0 else f"{m}min"
    except Exception:
        return countdown_str


# ---------------- 登录 / 续期 ----------------
def dismiss_review_prompt(sb):
    """登录后偶尔会弹出评价提示，尽量点掉，避免挡住账单页。"""
    text = page_text(sb)
    if not text:
        return
    if re.search(r"(review|rate us|feedback)", text, re.I):
        for selector in [
            'button:contains("Not now")', 'button:contains("Maybe later")',
            'button:contains("Close")', 'button:contains("Dismiss")',
            '[role="dialog"] .bd-tools button',
        ]:
            try:
                if sb.is_element_visible(selector):
                    sb.click(selector)
                    sb.sleep(1)
                    print("🧹 已关闭登录后的提示弹窗")
                    return
            except Exception:
                pass


def login(sb) -> bool:
    print("🚀 启动浏览器...")
    sb.open(f"{BASE_URL}/login")
    sb.wait_for_ready_state_complete()
    sb.sleep(2)

    # 第一步：邮箱 -> Continue with email
    if not sb.is_element_present("#ea-password"):
        email_selector = "#ea-email" if sb.is_element_present("#ea-email") else "#email"
        if not wait_for_any(sb, [email_selector], 20):
            print("❌ 登录页未加载出邮箱输入框")
            return False
        print("📧 填写邮箱...")
        sb.type(email_selector, EMAIL)
        sb.sleep(0.5)
        print("🖱️ 点击 Continue with email")
        sb.click('button[type="submit"]')
        if not wait_for_any(sb, ["#ea-password"], 30):
            print("❌ 点击 Continue with email 后未出现密码框")
            return False
        # 部分情况下切换步骤会清空邮箱，补填一次
        try:
            current_email = sb.get_attribute("#ea-email", "value") or ""
        except Exception:
            current_email = ""
        if not current_email.strip():
            sb.type("#ea-email", EMAIL)
    else:
        sb.type("#ea-email", EMAIL)

    # 第二步：密码 + Turnstile -> Sign in
    print("🔑 填写密码...")
    sb.type("#ea-password", PASSWORD)
    sb.sleep(1)

    if wait_turnstile_present(sb, timeout=15):
        if not handle_turnstile(sb):
            print("⚠️ Turnstile 首次未通过，再试一次兜底点击...")
            try:
                sb.cdp.click_captcha()
            except Exception:
                pass
            sb.sleep(4)
            if not turnstile_token(sb):
                print("❌ Turnstile 验证未通过")
                return False
    else:
        print("ℹ️ 未检测到 Turnstile")

    print("🖱️ 提交登录")
    sb.click('button[type="submit"]')

    deadline = time.time() + 40
    while time.time() < deadline:
        url = sb.get_current_url()
        if "/login" not in url:
            print(f"✅ 登录请求已跳转: {url}")
            break
        sb.sleep(1)

    url = sb.get_current_url()
    if "/login" in url:
        error_text = page_text(sb)
        print(f"❌ 登录后仍停留在登录页: {url}")
        if re.search(r"(invalid|incorrect|wrong|failed|banned|error)", error_text, re.I):
            print(f"   页面提示: {error_text[:200]}")
        return False

    dismiss_review_prompt(sb)

    # 进入账单页确认登录状态（/a/billings 会 308 到 /dash/billings）
    print(f"🌐 打开账单页 {BILLINGS_URL}")
    sb.open(BILLINGS_URL)
    sb.wait_for_ready_state_complete()
    sb.sleep(3)
    url = sb.get_current_url()
    print(f"📝 当前URL: {url}, Title: {sb.get_title()}")
    if "/login" in url or "error=" in url:
        print(f"❌ 访问账单页被重定向，登录状态无效: {url}")
        return False
    print("✅ 登录成功, 已到达账单页")
    return True


RENEW_CONTROLS_JS = """
var out = [];
var els = document.querySelectorAll('button, a, [role="button"]');
for (var i = 0; i < els.length; i++) {
    var el = els[i];
    var txt = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
    if (!/renew/i.test(txt)) continue;
    if (/renewals in|renewed once|renewal history/i.test(txt)) continue;
    var r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    out.push({
        text: txt.slice(0, 160),
        tag: el.tagName,
        disabled: !!(el.disabled || el.getAttribute('aria-disabled') === 'true'),
        x: Math.round(r.x + r.width / 2),
        y: Math.round(r.y + r.height / 2)
    });
}
return out;
"""

JS_CLICK_RENEW_JS = """
var els = document.querySelectorAll('button, a, [role="button"]');
for (var i = 0; i < els.length; i++) {
    var el = els[i];
    var txt = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
    if (/^renew\\b/i.test(txt) && !el.disabled) { el.click(); return txt; }
}
return null;
"""

RENEW_TARGET_JS = """
var els = document.querySelectorAll('button, a, [role="button"]');
for (var i = 0; i < els.length; i++) {
    var el = els[i];
    var txt = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
    if (!/^renew\\b/i.test(txt) || el.disabled) continue;
    el.scrollIntoView({block: 'center', inline: 'center'});
    var r = el.getBoundingClientRect();
    return {
        text: txt.slice(0, 160),
        x: Math.round(r.x + r.width / 2),
        y: Math.round(r.y + r.height / 2)
    };
}
return null;
"""


def renew(sb) -> None:
    text = wait_stable_text(sb, timeout=30)

    workspace = re.search(r"([^\n]{1,40})'s Workspace", text)
    if workspace:
        print(f"👤 站点用户名: {workspace.group(1)}")

    if re.search(r"no renewal needed while you have no bots|cycle starts when you deploy", text, re.I):
        print("ℹ️ 当前没有部署，免费续期周期尚未开始，无需续期")
        send_telegram_message(format_notification(
            "ℹ️ 无需续期",
            extra="当前没有部署，4 天续期周期从部署后开始",
        ))
        return

    current_expiry = extract_expiry_date(text)
    if current_expiry:
        print(f"📅 当前到期日期: {current_expiry}")
    else:
        print("⚠️ 未能提取当前到期日期")

    controls = js(sb, RENEW_CONTROLS_JS, []) or []
    enabled = [c for c in controls if not c.get("disabled")]
    if controls:
        for c in controls:
            print(f"   [renew] '{c.get('text')}' disabled={c.get('disabled')}")

    if not enabled:
        countdown = None
        for c in controls:
            countdown = extract_countdown(c.get("text", "")) or countdown
        countdown = countdown or extract_countdown(text)
        if countdown:
            friendly = format_countdown(countdown)
            print(f"⏳ 未到续期时间，倒计时: {countdown} ({friendly})")
            send_telegram_message(format_notification(
                "⏳ 未到续期时间",
                extra=f"⏱️ 可续期时间: {friendly}后",
                expiry_date=current_expiry or "（未获取到）",
            ))
        else:
            print("ℹ️ 未找到可用的续期按钮或倒计时，状态未知")
            debug_page(sb, text)
            send_telegram_message(format_notification(
                "ℹ️ 无需续期",
                extra="当前状态未知，请手动检查",
                expiry_date=current_expiry or "（未获取到）",
            ))
        return

    target = enabled[0]
    print(f"🔄 点击续期按钮: '{target.get('text')}'")
    target = js(sb, RENEW_TARGET_JS, target) or target
    sb.sleep(0.6)
    clicked = False
    try:
        ax, ay = viewport_to_screen(sb, target["x"], target["y"])
        _xdotool_click(ax, ay)
        clicked = True
    except Exception as e:
        print(f"⚠️ 底层点击续期按钮失败: {e}")
    if not clicked:
        js(sb, JS_CLICK_RENEW_JS, None)

    if not wait_for_any(sb, ["#renew-dialog", 'div[role="dialog"]'], 25):
        print("❌ 点击后未出现续期弹窗")
        screenshot(sb, "renew-dialog-missing")
        send_telegram_message(format_notification(
            "❌ 续期失败", error="未出现续期弹窗", expiry_date=current_expiry or "（未获取到）",
        ))
        return

    sb.sleep(1)
    if wait_turnstile_present(sb, timeout=15):
        if not handle_turnstile(sb):
            print("❌ 弹窗内 Turnstile 验证失败")
            screenshot(sb, "renew-turnstile-failed")
            send_telegram_message(format_notification(
                "❌ 续期失败", error="Turnstile 验证未通过", expiry_date=current_expiry or "（未获取到）",
            ))
            return
    else:
        print("ℹ️ 弹窗内未检测到 Turnstile")

    print("🖱️ 点击续期确认按钮")
    clicked_confirm = False
    for selector in ['#renew-dialog button.btn-primary', 'div[role="dialog"] button.btn-primary']:
        try:
            sb.click(selector, timeout=8)
            clicked_confirm = True
            break
        except Exception as e:
            print(f"⚠️ 确认按钮点击失败 ({selector}): {e}")
    if not clicked_confirm:
        screenshot(sb, "renew-confirm-missing")
        send_telegram_message(format_notification(
            "❌ 续期失败", error="未找到续期确认按钮", expiry_date=current_expiry or "（未获取到）",
        ))
        return

    # 等待结果：成功 toast / 错误提示 / 到期时间变化
    success_markers = ["renewed for 4 days", "plan rescued", "renewed for"]
    failure_markers = [
        "automatic renewals are not allowed",
        "renewal failed",
        "renew failed",
    ]
    deadline = time.time() + 35
    result = None
    error_message = ""
    while time.time() < deadline:
        current_text = page_text(sb)
        lowered = current_text.lower()
        for marker in success_markers:
            if marker in lowered:
                result = "success"
                break
        for marker in failure_markers:
            if marker in lowered:
                result = "failure"
                error_message = marker
                break
        if result:
            break
        # 弹窗已关闭且出现新的倒计时，也视为成功
        if not sb.is_element_present("#renew-dialog") and not sb.is_element_present('div[role="dialog"]'):
            countdown = extract_countdown(current_text)
            if countdown:
                result = "success"
                break
        sb.sleep(1)

    sb.sleep(3)
    new_text = page_text(sb)
    new_expiry = extract_expiry_date(new_text)
    new_countdown = extract_countdown(new_text)

    if result == "success" or (new_expiry and new_expiry != current_expiry):
        print("✅ 续期成功")
        if new_expiry:
            print(f"📅 新的到期日期: {new_expiry}")
        if new_countdown:
            print(f"⏱️ 新的倒计时: {new_countdown}")
        send_telegram_message(format_notification(
            "✅ 续期成功",
            extra=(f"⏱️ 可续期时间: {format_countdown(new_countdown)}后" if new_countdown else "到期时间已更新"),
            expiry_date=new_expiry or current_expiry or "（未获取到）",
        ))
        return

    if result == "failure":
        print(f"❌ 续期失败: {error_message}")
        send_telegram_message(format_notification(
            "❌ 续期失败",
            error="站点拒绝自动续期（Automatic renewals are not allowed）"
            if "automatic" in error_message else error_message,
            expiry_date=new_expiry or current_expiry or "（未获取到）",
        ))
        return

    print("⚠️ 续期结果未知，到期日期未变化，请手动检查")
    screenshot(sb, "renew-unknown")
    send_telegram_message(format_notification(
        "⚠️ 续期可能未成功",
        extra="请登录后台检查",
        expiry_date=new_expiry or current_expiry or "（未获取到）",
    ))


# ---------------- 出口 IP ----------------
def get_current_ip(proxy_server: str = "") -> str:
    proxies = None
    if proxy_server:
        proxies = {"http": proxy_server, "https": proxy_server}
    last_error = None
    for url in ["https://api.ipify.org", "https://api.ip.sb/ip", "https://ifconfig.me/ip"]:
        try:
            response = requests.get(url, proxies=proxies, timeout=15)
            response.raise_for_status()
            return response.text.strip()
        except Exception as e:
            last_error = e
    raise last_error or RuntimeError("无法获取出口 IP")


# ---------------- 主流程 ----------------
def main():
    print("#" * 25)
    print("   Bot-hosting 自动续期")
    print("#" * 25)
    print(f"👤 登录账号(脱敏): {mask_email(EMAIL)}")

    proxy_server = ""
    if IS_PROXY:
        parsed = urlparse(PROXY_SERVER)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 1080
        if tcp_alive(host, port):
            proxy_server = PROXY_SERVER
            print(f"🔗 挂载代理: {proxy_server}")
        else:
            print(f"⚠️ 代理 {PROXY_SERVER} 不可用，改为直连")
    else:
        print("🍭 未使用代理，直连访问")

    sb_kwargs = {"uc": True, "headless": HEADLESS, "locale_code": "en-US"}
    if proxy_server:
        sb_kwargs["proxy"] = proxy_server

    with SB(**sb_kwargs) as sb:
        try:
            ip = get_current_ip(proxy_server)
            print(f"📍 当前出口IP: {ip}")
        except Exception as e:
            print(f"⚠️ 获取出口 IP 失败: {e}")

        try:
            ok = login(sb)
        except Exception as e:
            print(f"❌ 登录过程异常: {type(e).__name__}: {str(e)[:200]}")
            screenshot(sb, "login-exception")
            ok = False

        if not ok:
            screenshot(sb, "login-failed")
            send_telegram_message(format_notification("❌ 登录失败", error="Password 登录失败"))
            return

        try:
            renew(sb)
        except Exception as e:
            print(f"❌ 续期过程异常: {type(e).__name__}: {str(e)[:200]}")
            screenshot(sb, "renew-exception")
            send_telegram_message(format_notification("❌ 续期失败", error=f"{type(e).__name__}: {str(e)[:120]}"))

        print("🏁 脚本执行完毕")


if __name__ == "__main__":
    main()
