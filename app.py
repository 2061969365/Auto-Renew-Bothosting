#!/usr/bin/env python3
"""Bot-hosting 自动续期 — Camoufox 版（Playwright + Camoufox 替代 SeleniumBase，解决 Turnstile 环境指纹被拒）。"""

import json
import os
import random
import re
import socket
import sys
import time
from urllib.parse import urlparse

import requests
from camoufox.sync_api import Camoufox

EMAIL = os.environ.get("EMAIL") or ""
PASSWORD = os.environ.get("PASSWORD") or ""
TG_CHAT_ID = os.environ.get("TG_CHAT_ID") or ""
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN") or ""

ACCOUNTS = os.environ.get("ACCOUNTS") or ""
SLEEP_BETWEEN_ACCOUNTS = int(os.environ.get("SLEEP_BETWEEN_ACCOUNTS", "30") or "30")
IS_PROXY = (os.environ.get("IS_PROXY", "false").strip().lower() in ("1", "true", "yes", "on"))
PROXY_SERVER = os.environ.get("PROXY_SERVER", "").strip() or "socks5://127.0.0.1:1080"
HEADLESS = (os.environ.get("HEADLESS", "false").strip().lower() in ("1", "true", "yes", "on"))

BASE_URL = "https://bot-hosting.net"
BILLINGS_URL = f"{BASE_URL}/dash/billings"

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


def parse_account_line(line: str):
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    delim = "|" if "|" in line else ","
    parts = [p.strip() for p in line.split(delim, 3)]
    if len(parts) < 2 or not parts[0] or not parts[1]:
        return None
    account = {"email": parts[0], "password": parts[1]}
    if len(parts) >= 3 and parts[2]:
        account["tg_chat_id"] = parts[2]
    if len(parts) >= 4 and parts[3]:
        account["proxy"] = parts[3]
    return account


def load_accounts():
    accounts = []
    raw = ACCOUNTS.strip()
    if raw:
        if raw.startswith("["):
            try:
                data = json.loads(raw)
            except Exception as e:
                print(f"❌ ACCOUNTS JSON 解析失败: {e}", flush=True)
                return []
            for item in data:
                if isinstance(item, str):
                    account = parse_account_line(item)
                elif isinstance(item, dict):
                    account = {"email": str(item.get("email", "")).strip(), "password": str(item.get("password", "")).strip()}
                    if item.get("tg_chat_id"):
                        account["tg_chat_id"] = str(item["tg_chat_id"]).strip()
                    if item.get("proxy"):
                        account["proxy"] = str(item["proxy"]).strip()
                else:
                    account = None
                if account and account.get("email") and account.get("password"):
                    accounts.append(account)
                else:
                    print("⚠️ 跳过无效的 ACCOUNTS 条目", flush=True)
        else:
            for line in raw.splitlines():
                account = parse_account_line(line)
                if account:
                    accounts.append(account)
    if not accounts and EMAIL and PASSWORD:
        accounts.append({"email": EMAIL, "password": PASSWORD})

    seen, unique = set(), []
    for a in accounts:
        k = a["email"].lower()
        if k not in seen:
            seen.add(k)
            unique.append(a)
    return unique


def send_telegram_message(message: str, chat_id: str = "", token: str = ""):
    chat_id = chat_id or TG_CHAT_ID
    token = token or TG_BOT_TOKEN
    if not token or not chat_id:
        print("⚠️ Telegram 未配置，跳过通知", flush=True)
        return
    try:
        resp = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                             json={"chat_id": chat_id, "text": message, "disable_web_page_preview": True}, timeout=15)
        print("✅ Telegram 通知已发送" if resp.ok else f"❌ Telegram 发送失败: HTTP {resp.status_code}", flush=True)
    except Exception as e:
        print(f"❌ Telegram 发送失败: {e}", flush=True)


def mask_email(email: str) -> str:
    if "@" in email:
        name, domain = email.split("@", 1)
        return f"{name[:2]}****{name[-2:]}@{domain}" if len(name) > 4 else f"{name}@{domain}"
    return email[:2] + "****"


def format_notification(status: str, extra: str = "", error: str = "", expiry_date: str = "", email: str = "") -> str:
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 8 * 3600))
    lines = ["🇫🇮 Bot-hosting 续期通知", "", status, f"👤 登录账户: {mask_email(email or EMAIL)}"]
    if expiry_date:
        lines.append(f"📅 到期时间: {expiry_date}")
    if extra:
        lines.append(extra)
    if error:
        lines.append(f"⚠️ 错误信息: {error}")
    lines.append(f"⏱️ 登录时间: {now}")
    return "\n".join(lines)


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
    for keyword in ["free renewal", "renewal due", "renews", "expires", "expiry", "due", "next renewal"]:
        for match in re.finditer(re.escape(keyword), text, re.I):
            segment = text[max(0, match.start() - 100): match.end() + 140]
            found = _find_date(segment)
            if found:
                return found
    return _find_date(text)


def extract_countdown(text: str):
    m = re.search(r"\b(\d{1,2}:\d{2}:\d{2})\b", text or "")
    return m.group(1) if m else None


def format_countdown(countdown_str: str) -> str:
    try:
        h, m, _ = countdown_str.split(":")
        h, m = int(h), int(m)
        return f"{h}h{m}min" if h > 0 else f"{m}min"
    except Exception:
        return countdown_str


def tcp_alive(host: str, port: int, timeout=2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def resolve_proxy(account):
    candidate = account.get("proxy") or (PROXY_SERVER if IS_PROXY else "")
    if not candidate:
        print("🍭 未使用代理，直连访问", flush=True)
        return ""
    parsed = urlparse(candidate)
    host, port = parsed.hostname or "127.0.0.1", parsed.port or 1080
    if tcp_alive(host, port):
        print(f"🔗 挂载代理: {candidate}", flush=True)
        return candidate
    print(f"⚠️ 代理 {candidate} 不可用，改为直连", flush=True)
    return ""


def proxy_dict_from_url(url_str: str):
    if not url_str:
        return None
    u = urlparse(url_str)
    d = {"server": f"{u.scheme}://{u.hostname}:{u.port or 1080}"}
    if u.username:
        d["username"] = u.username
    if u.password:
        d["password"] = u.password
    return d


def page_text(page) -> str:
    try:
        return page.evaluate("() => document.body ? document.body.innerText : ''") or ""
    except Exception:
        return ""


def screenshot(page, name: str):
    try:
        os.makedirs("screenshots", exist_ok=True)
        path = f"screenshots/{re.sub(r'[^a-zA-Z0-9_-]', '_', name)}.png"
        page.screenshot(path=path, full_page=False, timeout=15000)
        print(f"📸 截图已保存: {path}", flush=True)
    except Exception as e:
        print(f"⚠️ 截图失败: {e}", flush=True)


def wait_stable_text(page, timeout=30, min_len=100, stable_for=3) -> str:
    end = time.time() + timeout
    last, stable_since = "", time.time()
    while time.time() < end:
        txt = page_text(page)
        if txt == last:
            if time.time() - stable_since >= stable_for and len(txt) >= min_len:
                return txt
        else:
            last, stable_since = txt, time.time()
        time.sleep(0.5)
    return last


def wait_for_any(page, selectors, timeout=20) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        for sel in selectors:
            try:
                if page.locator(sel).first.is_visible(timeout=300):
                    return True
            except Exception:
                continue
        time.sleep(0.5)
    return False


TOKEN_LEN_JS = """() => {
    for (const el of document.querySelectorAll('input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]')) {
        if (el.value && el.value.length > 20) return el.value.length;
    }
    return 0;
}"""

TS_BOX_JS = """() => {
    // 优先弹窗内的组件，其次页面上的组件
    const roots = [...document.querySelectorAll('div[role="dialog"], #renew-dialog'), document];
    for (const root of roots) {
        const els = root.querySelectorAll ? root.querySelectorAll('.cf-turnstile, iframe') : [];
        for (const el of els) {
            const r = el.getBoundingClientRect();
            if (r.width >= 180 && r.width <= 460 && r.height >= 30 && r.height <= 130) {
                return { x: r.x, y: r.y, w: r.width, h: r.height };
            }
        }
    }
    return null;
}"""


def find_ts_boxes(page):
    """从 Playwright 帧树拿 Turnstile iframe 坐标（穿透闭合 shadow DOM）。"""
    boxes = []
    try:
        for f in page.frames:
            u = f.url or ""
            if "challenges.cloudflare.com" in u:
                try:
                    el = f.frame_element()
                    b = el.bounding_box() if el else None
                    if b and b["width"] >= 100 and b["height"] >= 20:
                        boxes.append({"x": b["x"], "y": b["y"], "w": b["width"], "h": b["height"]})
                except Exception:
                    pass
    except Exception:
        pass
    return boxes


def turnstile_present(page) -> bool:
    return bool(find_ts_boxes(page))


def solve_turnstile(page, timeout=90, tag="Turnstile") -> bool:
    print(f"🔍 {tag}: 开始处理 Turnstile...", flush=True)
    start = time.time()
    attempt = 0
    while time.time() - start < timeout:
        try:
            tlen = page.evaluate(TOKEN_LEN_JS)
            if tlen > 20:
                print(f"✅ {tag}: Turnstile 通过 (token len={tlen})", flush=True)
                return True
            boxes = find_ts_boxes(page)
            if boxes:
                # 弹窗内有多个组件时优先弹窗内（最后一个通常是弹窗的）
                box = boxes[-1] if len(boxes) > 1 else boxes[0]
                offset = 27 if attempt % 3 != 2 else min(95, box["w"] * 0.3)
                x, y = box["x"] + offset, box["y"] + box["h"] / 2
                page.mouse.move(x - 40, y + 20, steps=8)
                time.sleep(0.15)
                page.mouse.move(x, y, steps=5)
                page.mouse.click(x, y)
                print(f"🖱️ {tag}: 点击 ({int(x)},{int(y)}) 第 {attempt + 1} 次", flush=True)
                attempt += 1
                for _ in range(6):
                    time.sleep(1)
                    if page.evaluate(TOKEN_LEN_JS) > 20:
                        print(f"✅ {tag}: Turnstile 通过", flush=True)
                        return True
            else:
                time.sleep(1.5)
        except Exception as e:
            print(f"⚠️ {tag} 轮询异常: {e}", flush=True)
            time.sleep(2)
    print(f"❌ {tag}: Turnstile 超时", flush=True)
    return False


def dismiss_review_prompt(page):
    text = page_text(page)
    if text and re.search(r"(review|rate us|feedback)", text, re.I):
        page.evaluate("""() => {
            for (const b of document.querySelectorAll('button')) {
                const t = (b.innerText || '').trim();
                if (/^(Not now|Maybe later|Close|Dismiss)$/i.test(t) && b.getBoundingClientRect().width > 0) { b.click(); return true; }
            }
            return false;
        }""")
        time.sleep(1)


def fill_input(page, selectors, value, label):
    last_err = ""
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=5000)
                loc.fill(value, timeout=8000)
                v = loc.input_value(timeout=3000)
                if v and v.strip() == value.strip():
                    return True
        except Exception as e:
            last_err = str(e)[:120]
            continue
    # 原生 JS setter 兜底（Firefox/React 输入框偶发 click/fill 不稳定时使用）
    try:
        ok = page.evaluate("""({sels, v}) => {
            for (const sel of sels) {
                const el = document.querySelector(sel);
                if (!el) continue;
                const d = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
                if (d && d.set) d.set.call(el, v); else el.value = v;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new Event('blur', { bubbles: true }));
                if (el.value === v) return true;
            }
            return false;
        }""", {"sels": selectors, "v": value})
        print(f"{label} JS 兜底填写: {ok}", flush=True)
        if ok:
            return True
    except Exception as e:
        last_err = str(e)[:120]
    print(f"⚠️ {label} 填写失败 ({last_err})", flush=True)
    return False


def login(page, email: str, password: str) -> bool:
    print("🌐 打开登录页", flush=True)
    try:
        page.goto(f"{BASE_URL}/login", wait_until="domcontentloaded", timeout=60000)
    except Exception as e:
        print(f"⚠️ 登录页 goto 异常: {e}", flush=True)
    page.wait_for_timeout(2500)

    has_pwd = page.locator("#ea-password").count() > 0
    if not has_pwd:
        if not wait_for_any(page, ["#ea-email", "#email"], 20):
            print("❌ 登录页未加载出邮箱输入框", flush=True)
            return False
        print("📧 填写邮箱...", flush=True)
        if not fill_input(page, ["#ea-email", "#email"], email, "email"):
            print("❌ 邮箱填写失败", flush=True)
            return False
        page.evaluate("() => { const b = document.querySelector('button[type=\"submit\"]'); if (b) b.click(); }")
        print("🖱️ 点击 Continue with email", flush=True)
        if not wait_for_any(page, ["#ea-password"], 30):
            print("❌ 点击 Continue with email 后未出现密码框", flush=True)
            return False
        cur_email = page.evaluate("() => (document.querySelector('#ea-email') || {}).value || ''")
        if not cur_email.strip():
            fill_input(page, ["#ea-email"], email, "email")
    else:
        fill_input(page, ["#ea-email"], email, "email")

    print("🔑 填写密码...", flush=True)
    if not fill_input(page, ["#ea-password"], password, "password"):
        return False
    time.sleep(1)

    end_wait = time.time() + 15
    while time.time() < end_wait and not turnstile_present(page):
        time.sleep(1)
    if turnstile_present(page):
        if not solve_turnstile(page, timeout=90, tag="登录"):
            print("⚠️ Turnstile 首次未通过，再试一次兜底...", flush=True)
            if not solve_turnstile(page, timeout=50, tag="登录兜底"):
                return False
    else:
        print("ℹ️ 未检测到 Turnstile", flush=True)

    print("🖱️ 提交登录", flush=True)
    page.evaluate("() => { const b = document.querySelector('button[type=\"submit\"]'); if (b) b.click(); }")

    deadline = time.time() + 45
    while time.time() < deadline:
        if "/login" not in page.url:
            print(f"✅ 登录请求已跳转: {page.url}", flush=True)
            break
        time.sleep(1)

    if "/login" in page.url:
        # 兜底：首次提交时验证码可能尚未渲染出来；若此时组件已出现且提示 captcha，补过验证码再提交一次
        if turnstile_present(page) or "captcha" in page_text(page).lower():
            print("🔄 首次提交缺少 captcha，补做 Turnstile 后重新提交...", flush=True)
            if solve_turnstile(page, timeout=90, tag="登录补做"):
                page.evaluate("() => { const b = document.querySelector('button[type=\"submit\"]'); if (b) b.click(); }")
                d2 = time.time() + 45
                while time.time() < d2:
                    if "/login" not in page.url:
                        break
                    time.sleep(1)

    if "/login" in page.url:
        print(f"❌ 登录后仍停留在登录页: {page.url}", flush=True)
        print(f"   页面文本片段: {page_text(page)[:300]}", flush=True)
        return False

    dismiss_review_prompt(page)
    print(f"🌐 打开账单页 {BILLINGS_URL}", flush=True)
    try:
        page.goto(BILLINGS_URL, wait_until="domcontentloaded", timeout=60000)
    except Exception:
        pass
    time.sleep(4)
    url = page.url
    print(f"📝 当前URL: {url}", flush=True)
    if "/login" in url or "error=" in url:
        print(f"❌ 访问账单页被重定向，登录状态无效: {url}", flush=True)
        return False
    print("✅ 登录成功, 已到达账单页", flush=True)
    return True


RENEW_FIND_JS = """() => {
    var out = [];
    var els = document.querySelectorAll('button, a, [role="button"]');
    for (var i = 0; i < els.length; i++) {
        var el = els[i];
        var txt = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
        if (!/renew/i.test(txt)) continue;
        if (/renewals in|renewed once|renewal history/i.test(txt)) continue;
        var r = el.getBoundingClientRect();
        if (r.width < 1 || r.height < 1) continue;
        out.push({ idx: i, text: txt.slice(0, 160), disabled: !!(el.disabled || el.getAttribute('aria-disabled') === 'true'), x: r.x + r.width / 2, y: r.y + r.height / 2 });
    }
    return out;
}"""


def renew(page, email: str = "") -> str:
    text = wait_stable_text(page, timeout=30)
    current_expiry = extract_expiry_date(text)
    print(f"📅 当前到期日期: {current_expiry}", flush=True)

    if re.search(r"no renewal needed while you have no bots|cycle starts when you deploy", text, re.I):
        print("ℹ️ 当前没有部署，免费续期周期尚未开始，无需续期", flush=True)
        send_telegram_message(format_notification("ℹ️ 无需续期", extra="当前没有部署，4 天续期周期从部署后开始", email=email))
        return "skip"

    controls = page.evaluate(RENEW_FIND_JS) or []
    enabled = [c for c in controls if not c.get("disabled")]
    for c in controls:
        print(f"   [renew] '{c.get('text')}' disabled={c.get('disabled')}", flush=True)

    if not enabled:
        countdown = None
        for c in controls:
            countdown = extract_countdown(c.get("text", "")) or countdown
        countdown = countdown or extract_countdown(text)
        if countdown:
            friendly = format_countdown(countdown)
            print(f"⏳ 未到续期时间，倒计时: {countdown} ({friendly})", flush=True)
            send_telegram_message(format_notification("⏳ 未到续期时间", extra=f"⏱️ 可续期时间: {friendly}后", expiry_date=current_expiry or "（未获取到）", email=email))
        else:
            print("ℹ️ 未找到可用的续期按钮或倒计时，状态未知", flush=True)
            send_telegram_message(format_notification("ℹ️ 无需续期", extra="当前状态未知，请手动检查", expiry_date=current_expiry or "（未获取到）", email=email))
        return "skip"

    target = enabled[0]
    print(f"🔄 点击续期按钮: '{target.get('text')}'", flush=True)
    clicked = page.evaluate("""(tx) => {
        for (const el of document.querySelectorAll('button, a, [role="button"]')) {
            const t = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
            if (t === tx && !(el.disabled || el.getAttribute('aria-disabled') === 'true')) { el.click(); return true; }
        }
        return false;
    }""", target.get("text"))
    if not clicked:
        try:
            page.mouse.click(target["x"], target["y"])
        except Exception:
            pass

    if not wait_for_any(page, ["#renew-dialog", 'div[role="dialog"]'], 25):
        print("❌ 点击后未出现续期弹窗", flush=True)
        screenshot(page, "renew-dialog-missing")
        send_telegram_message(format_notification("❌ 续期失败", error="未出现续期弹窗", expiry_date=current_expiry or "（未获取到）", email=email))
        return "fail"

    time.sleep(1)
    end_wait = time.time() + 12
    while time.time() < end_wait and not turnstile_present(page):
        time.sleep(1)
    if turnstile_present(page):
        if not solve_turnstile(page, timeout=90, tag="续期弹窗"):
            print("❌ 弹窗内 Turnstile 验证失败", flush=True)
            screenshot(page, "renew-turnstile-failed")
            send_telegram_message(format_notification("❌ 续期失败", error="Turnstile 验证未通过", expiry_date=current_expiry or "（未获取到）", email=email))
            return "fail"
    else:
        print("ℹ️ 弹窗内未检测到 Turnstile", flush=True)

    print("🖱️ 点击续期确认按钮", flush=True)
    clicked_confirm = page.evaluate("""() => {
        for (const sel of ['#renew-dialog button.btn-primary', 'div[role="dialog"] button.btn-primary']) {
            const b = document.querySelector(sel);
            if (b) { b.click(); return true; }
        }
        for (const d of document.querySelectorAll('div[role="dialog"], #renew-dialog')) {
            for (const b of d.querySelectorAll('button')) {
                const t = (b.innerText || '').trim();
                if (/renew/i.test(t) && !b.disabled && b.getBoundingClientRect().width > 0) { b.click(); return true; }
            }
        }
        return false;
    }""")
    if not clicked_confirm:
        screenshot(page, "renew-confirm-missing")
        send_telegram_message(format_notification("❌ 续期失败", error="未找到续期确认按钮", expiry_date=current_expiry or "（未获取到）", email=email))
        return "fail"

    success_markers = ["renewed for 4 days", "plan rescued", "renewed for"]
    failure_markers = ["automatic renewals are not allowed", "renewal failed", "renew failed"]
    deadline = time.time() + 35
    result, error_message = None, ""
    while time.time() < deadline:
        current_text = page_text(page)
        lowered = current_text.lower()
        for marker in success_markers:
            if marker in lowered:
                result = "success"
                break
        for marker in failure_markers:
            if marker in lowered:
                result, error_message = "failure", marker
                break
        if result:
            break
        dialog_open = page.evaluate("() => { for (const s of ['#renew-dialog', 'div[role=\"dialog\"]']) { const e = document.querySelector(s); if (e && e.getBoundingClientRect().width > 0) return true; } return false; }")
        if not dialog_open and extract_countdown(current_text):
            result = "success"
            break
        time.sleep(1)

    time.sleep(3)
    new_text = page_text(page)
    new_expiry = extract_expiry_date(new_text)
    new_countdown = extract_countdown(new_text)

    if result == "success" or (new_expiry and new_expiry != current_expiry):
        print("✅ 续期成功", flush=True)
        send_telegram_message(format_notification(
            "✅ 续期成功",
            extra=(f"⏱️ 可续期时间: {format_countdown(new_countdown)}后" if new_countdown else "到期时间已更新"),
            expiry_date=new_expiry or current_expiry or "（未获取到）", email=email))
        return "success"

    if result == "failure":
        send_telegram_message(format_notification(
            "❌ 续期失败",
            error="站点拒绝自动续期（Automatic renewals are not allowed）" if "automatic" in error_message else error_message,
            expiry_date=new_expiry or current_expiry or "（未获取到）", email=email))
        return "fail"

    print("⚠️ 续期结果未知，到期日期未变化", flush=True)
    screenshot(page, "renew-unknown")
    send_telegram_message(format_notification("⚠️ 续期可能未成功", extra="请登录后台检查", expiry_date=new_expiry or current_expiry or "（未获取到）", email=email))
    return "fail"


def run_account(account, index: int, total: int) -> bool:
    email, password = account["email"], account["password"]
    chat_id = account.get("tg_chat_id") or TG_CHAT_ID
    print("=" * 60, flush=True)
    print(f"  账号 {index}/{total}: {mask_email(email)}", flush=True)
    print("=" * 60, flush=True)

    proxy_server = resolve_proxy(account)
    proxy_dict = proxy_dict_from_url(proxy_server)
    camou_kwargs = {"headless": False, "humanize": True, "geoip": True, "locale": "en-US", "i_know_what_im_doing": True}
    if proxy_dict:
        camou_kwargs["proxy"] = proxy_dict

    ok = False
    with Camoufox(**camou_kwargs) as browser:
        page = browser.new_page()
        page.set_default_timeout(30000)
        page.on("dialog", lambda d: d.accept())
        try:
            ok = login(page, email, password)
        except Exception as e:
            print(f"❌ 登录过程异常: {type(e).__name__}: {str(e)[:200]}", flush=True)
            screenshot(page, f"login-exception-{index}")
            ok = False

        if not ok:
            screenshot(page, f"login-failed-{index}")
            send_telegram_message(format_notification("❌ 登录失败", error="登录失败（验证码或凭据/页面跳转异常）", email=email), chat_id=chat_id)
            page.close()
            return False

        try:
            status = renew(page, email)
            page.close()
            return status in ("success", "skip")
        except Exception as e:
            print(f"❌ 续期过程异常: {type(e).__name__}: {str(e)[:200]}", flush=True)
            screenshot(page, f"renew-exception-{index}")
            send_telegram_message(format_notification("❌ 续期失败", error=f"{type(e).__name__}: {str(e)[:120]}", email=email), chat_id=chat_id)
            page.close()
            return False


def main():
    print("#" * 25, flush=True)
    print("   Bot-hosting 自动续期 (Camoufox)", flush=True)
    print("#" * 25, flush=True)
    accounts = load_accounts()
    if not accounts:
        print("ℹ️ 未配置账号：请在 Secrets 添加 EMAIL/PASSWORD，或 ACCOUNTS（多账号推荐）。", flush=True)
        sys.exit(1)

    print(f"👥 共 {len(accounts)} 个账号: " + ", ".join(mask_email(a["email"]) for a in accounts), flush=True)
    all_ok = True
    for index, account in enumerate(accounts, 1):
        try:
            all_ok = run_account(account, index, len(accounts)) and all_ok
        except Exception as e:
            print(f"❌ 账号 {index} 执行异常: {type(e).__name__}: {str(e)[:200]}", flush=True)
            send_telegram_message(format_notification("❌ 执行异常", error=f"{type(e).__name__}: {str(e)[:120]}", email=account["email"]),
                                  chat_id=account.get("tg_chat_id") or TG_CHAT_ID)
            all_ok = False

        if index < len(accounts):
            delay = SLEEP_BETWEEN_ACCOUNTS + random.randint(0, 15)
            if delay:
                print(f"⏳ 等待 {delay} 秒后处理下一个账号...", flush=True)
                time.sleep(delay)

    print("🏁 全部账号执行完毕", flush=True)
    if not all_ok:
        print("❌ 存在失败账号，run 标记为失败", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
