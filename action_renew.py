#!/usr/bin/env python3
"""Katabump Auto Renew — Camoufox 版（解决 GitHub Actions 上 Chrome Turnstile 环境指纹被拒问题）。"""
import json
import os
import re
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
from camoufox.sync_api import Camoufox

LOGIN_URL = "https://dashboard.katabump.com/auth/login"
LOGOUT_URL = "https://dashboard.katabump.com/auth/logout"
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID")
PHOTO_DIR = Path("screenshots")
PHOTO_DIR.mkdir(exist_ok=True)
RENEW_MAX_ATTEMPTS = 3


def log(msg):
    print(msg, flush=True)


def escape_md(text: str) -> str:
    return re.sub(r"([_*`\[])", r"\\\1", str(text))


def send_tg(message: str, image_path=None):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        return
    try:
        if image_path and Path(image_path).exists():
            with open(image_path, "rb") as f:
                requests.post(
                    f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendPhoto",
                    data={"chat_id": TG_CHAT_ID, "caption": message, "parse_mode": "Markdown"},
                    files={"photo": f},
                    timeout=30,
                ).raise_for_status()
        else:
            requests.post(
                f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
                json={"chat_id": TG_CHAT_ID, "text": message, "parse_mode": "Markdown"},
                timeout=20,
            ).raise_for_status()
        log("[Telegram] 通知已发送")
    except Exception as e:
        log(f"[Telegram] 发送失败: {e}")


def parse_proxy():
    raw = (os.environ.get("HTTP_PROXY") or "").strip()
    if not raw or raw.lower() in ("true", "false"):
        return None
    try:
        u = urlparse(raw)
        host, port = u.hostname, u.port or (443 if u.scheme == "https" else 80)
        sock = socket.create_connection((host, port), timeout=2)
        sock.close()
        proxy = {"server": f"{u.scheme}://{host}:{port}"}
        if u.username:
            proxy["username"] = u.username
        if u.password:
            proxy["password"] = u.password
        log(f"[代理] 使用 HTTP_PROXY: {proxy['server']}")
        return proxy
    except Exception as e:
        log(f"[代理] 代理不可用，改为直连: {e}")
        return None


def get_users():
    raw = json.loads(os.environ.get("USERS_JSON") or "[]")
    if isinstance(raw, dict):
        if isinstance(raw.get("users"), list):
            raw = raw["users"]
        else:
            raw = [raw]
    out = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        username = item.get("username") or item.get("email")
        password = item.get("password")
        if username and password:
            out.append({"username": str(username), "password": str(password)})
    return out


def shot(page, name):
    p = str(PHOTO_DIR / name)
    try:
        page.screenshot(path=p, full_page=False, timeout=15000)
        return p
    except Exception as e:
        log(f"截图失败 {name}: {e}")
        return None


TOKEN_CHECK_JS = """() => {
    const els = document.querySelectorAll('input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]');
    for (const el of els) { if (el.value && el.value.length > 20) return el.value.length; }
    return 0;
}"""

TS_BOX_JS = """() => {
    const els = [...document.querySelectorAll('.cf-turnstile, iframe')];
    for (const el of els) {
        const r = el.getBoundingClientRect();
        if (r.width >= 180 && r.width <= 460 && r.height >= 30 && r.height <= 130) {
            if (el.tagName === 'IFRAME' || String(el.className).includes('cf-turnstile')) {
                return { x: r.x, y: r.y, w: r.width, h: r.height };
            }
        }
    }
    return null;
}"""


def find_ts_boxes(page):
    """从 Playwright 帧树拿 Turnstile iframe 坐标（可穿透 shadow DOM），DOM 查询兜底。"""
    boxes = []
    try:
        for f in page.frames:
            if "challenges.cloudflare.com" in (f.url or ""):
                try:
                    el = f.frame_element()
                    b = el.bounding_box() if el else None
                    if b and b["width"] >= 100 and b["height"] >= 20:
                        boxes.append({"x": b["x"], "y": b["y"], "w": b["width"], "h": b["height"]})
                except Exception:
                    pass
    except Exception:
        pass
    if boxes:
        return boxes
    try:
        b = page.evaluate(TS_BOX_JS)
        if b:
            boxes.append(b)
    except Exception:
        pass
    return boxes


def try_click_ts_frame(page):
    """在 Turnstile iframe 内直接点击复选框（若 DOM 可访问）；否则返回 False 走坐标点击。"""
    for f in page.frames:
        if "challenges.cloudflare.com" not in (f.url or ""):
            continue
        for sel in ('input[type="checkbox"]', '[role="checkbox"]', 'label'):
            try:
                loc = f.locator(sel).first
                if loc.count() > 0:
                    loc.click(timeout=3000)
                    return True
            except Exception:
                continue
    return False


def solve_turnstile(page, timeout_s=60, stage="Turnstile"):
    end = time.time() + timeout_s
    attempt = 0
    first_seen = None
    log(f"[{stage}] 检测并尝试通过 Turnstile...")
    # 先给自动通过一点时间
    while time.time() < end:
        try:
            tlen = page.evaluate(TOKEN_CHECK_JS)
            if tlen > 20:
                log(f"[{stage}] ✅ Turnstile token len={tlen}")
                return True
            boxes = find_ts_boxes(page)
            if boxes:
                if first_seen is None:
                    first_seen = time.time()
                    time.sleep(2)  # 等组件进入可交互状态再点
                if time.time() - first_seen < 3:
                    time.sleep(0.5)
                    continue
                box = boxes[0]
                if attempt % 3 == 0 and try_click_ts_frame(page):
                    log(f"[{stage}] iframe 内点击复选框")
                else:
                    offset = 27 if attempt % 3 != 2 else min(95, box["w"] * 0.3)
                    x, y = box["x"] + offset, box["y"] + box["h"] / 2
                    try:
                        page.mouse.move(x - 45, y + 20, steps=8)
                        time.sleep(0.15)
                        page.mouse.move(x, y, steps=5)
                        page.mouse.click(x, y)
                    except Exception:
                        pass
                    log(f"[{stage}] 点击复选框 ({int(x)},{int(y)}) 第 {attempt + 1} 次")
                attempt += 1
                for _ in range(8):
                    time.sleep(1)
                    if page.evaluate(TOKEN_CHECK_JS) > 20:
                        log(f"[{stage}] ✅ Turnstile 已通过 (token len={page.evaluate(TOKEN_CHECK_JS)})")
                        return True
            else:
                # 没有可见验证框时，若页面原本没验证码直接视为通过
                has_ts = page.evaluate("() => !!document.querySelector('.cf-turnstile, iframe[src*=\"challenges.cloudflare.com\"]')")
                if not has_ts:
                    log(f"[{stage}] 页面无 Turnstile，跳过")
                    return True
                time.sleep(2)
        except Exception as e:
            log(f"[{stage}] 轮询异常: {e}")
            time.sleep(2)
    log(f"[{stage}] ⚠️ Turnstile 超时未通过")
    return False


ALCHA_STATUS_JS = """() => {
    const norm = v => (v == null ? '' : String(v).trim());
    // 收集所有 altcha-widget（含打开的 shadow 树），优先挑可见且尺寸正常的那个
    function collectAll(root, acc) {
        root.querySelectorAll('altcha-widget').forEach(e => acc.push(e));
        for (const el of root.querySelectorAll('*')) {
            if (el.shadowRoot) collectAll(el.shadowRoot, acc);
        }
        return acc;
    }
    const widgets = collectAll(document, []);
    const visWidgets = widgets.filter(w => {
        const r = w.getBoundingClientRect();
        return r.width > 80 && r.height > 15 && getComputedStyle(w).display !== 'none' && getComputedStyle(w).visibility !== 'hidden';
    });
    const widget = visWidgets[0] || widgets[0] || null;
    const inputs = [...document.querySelectorAll('input[name="altcha"], textarea[name="altcha"], input[name*="altcha" i], textarea[name*="altcha" i]')];
    const filled = inputs.find(i => norm(i.value).length > 0);
    const sr = widget ? widget.shadowRoot : null;
    const cb = sr ? sr.querySelector('input[type="checkbox"], [role="checkbox"]') : null;
    const stateProp = norm(widget ? widget.state : '');
    const stateAttr = norm(widget ? widget.getAttribute('state') : '');
    const valueProp = norm(widget ? widget.value : '');
    const valueAttr = norm(widget ? widget.getAttribute('value') : '');
    const hiddenVal = norm(filled ? filled.value : '');
    const checked = cb && typeof cb.checked === 'boolean' ? cb.checked : null;
    const ariaChecked = norm(cb ? cb.getAttribute('aria-checked') : '');
    const busy = norm(widget ? widget.getAttribute('aria-busy') : '');
    const state = stateProp || stateAttr || '';
    const solved = state === 'verified' || valueProp.length > 0 || valueAttr.length > 0 || hiddenVal.length > 0;
    const verifying = !solved && (state === 'verifying' || state === 'processing' || state === 'working' || checked === true || ariaChecked === 'true' || busy === 'true');
    let cbPos = null;
    if (sr) {
        const target = sr.querySelector('input[type="checkbox"], [role="checkbox"], label') || cb;
        if (target) {
            const r = target.getBoundingClientRect();
            if (r.width > 0 && r.height > 0) cbPos = { x: r.left + r.width / 2, y: r.top + r.height / 2 };
        }
    }
    const wr = widget ? widget.getBoundingClientRect() : null;
    const hasVisibleWidget = visWidgets.length > 0;
    // JS 原生触发 shadow checkbox（确保触发 change 事件）
    if (hasVisibleWidget && widget && widget.shadowRoot) {
        const c = widget.shadowRoot.querySelector('input[type="checkbox"]');
        if (c) window.__altchaCbFound = true;
    }
    return { exists: hasVisibleWidget || (wr && wr.width > 0), solved, verifying, state, cbPos, wRect: (wr && wr.width > 0) ? { x: wr.x, y: wr.y, w: wr.width, h: wr.height } : null, valueLen: hiddenVal.length, widgetCount: widgets.length, hasVisibleWidget };
}"""

ALTCHA_JS_CLICK = """() => {
    function collectAll(root, acc) {
        root.querySelectorAll('altcha-widget').forEach(e => acc.push(e));
        for (const el of root.querySelectorAll('*')) { if (el.shadowRoot) collectAll(el.shadowRoot, acc); }
        return acc;
    }
    const ws = collectAll(document, []).filter(w => { const r = w.getBoundingClientRect(); return r.width > 80 && r.height > 15; });
    for (const w of ws) {
        if (w.shadowRoot) {
            const cb = w.shadowRoot.querySelector('input[type="checkbox"]');
            if (cb && !cb.checked) { cb.click(); return 'cb.click'; }
            const lb = w.shadowRoot.querySelector('label');
            if (lb) { lb.click(); return 'label.click'; }
        }
        w.click();
        return 'widget.click';
    }
    return 'none';
}"""


def solve_altcha(page, max_attempts=12, timeout_s=120):
    log("[Renew] 开始处理 ALTCHA...")
    start = time.time()
    clicks = 0
    saw_altcha = False
    last_desc = ""
    while time.time() - start < timeout_s:
        try:
            st = page.evaluate(ALCHA_STATUS_JS)
        except Exception:
            time.sleep(1)
            continue
        if st["exists"]:
            saw_altcha = True
        desc = f"state={st['state']} solved={st['solved']} verifying={st['verifying']} valLen={st['valueLen']} visWidgets={st.get('hasVisibleWidget')} totalWidgets={st.get('widgetCount')}"
        if st["exists"] and desc != last_desc:
            log(f"[ALTCHA] {desc}")
            last_desc = desc
        if st["solved"]:
            log("[ALTCHA] ✅ 验证通过")
            return True
        if not st["exists"]:
            time.sleep(1)
            if time.time() - start > 6:
                # 弹窗里等了几秒仍没有 ALTCHA，按原逻辑放行
                return True
            continue
        if st["verifying"]:
            time.sleep(1)
            continue
        if clicks >= max_attempts:
            time.sleep(2)
            continue
        pos = st.get("cbPos")
        if pos:
            cx, cy = pos["x"], pos["y"]
        elif st.get("wRect"):
            cx = st["wRect"]["x"] + min(25, max(12, st["wRect"]["w"] * 0.15))
            cy = st["wRect"]["y"] + st["wRect"]["h"] / 2
        else:
            time.sleep(1)
            continue
        try:
            page.mouse.move(cx - 30, cy + 15, steps=6)
            time.sleep(0.15)
            page.mouse.click(cx, cy)
            time.sleep(0.4)
            jres = page.evaluate(ALTCHA_JS_CLICK)
            log(f"[ALTCHA] JS 辅助触发: {jres} 坐标=({int(cx)},{int(cy)})")
        except Exception as e:
            log(f"[ALTCHA] 点击异常: {e}")
        clicks += 1
        log(f"[ALTCHA] 点击 ({int(cx)},{int(cy)}) 第 {clicks}/{max_attempts} 次，等待 PoW...")
        click_start = time.time()
        observed_verifying = False
        while time.time() - click_start < 8:
            time.sleep(1)
            st2 = page.evaluate(ALCHA_STATUS_JS)
            if st2["solved"]:
                log("[ALTCHA] ✅ PoW 验证完成")
                return True
            if st2["verifying"]:
                observed_verifying = True
            elif not observed_verifying and time.time() - click_start >= 3:
                break
    if not saw_altcha:
        log("[ALTCHA] 弹窗中无 ALTCHA，放行")
        return True
    log("[ALTCHA] ⚠️ 验证超时")
    return False


def fill_input(page, selectors, value, label):
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            if loc.is_visible(timeout=3000):
                loc.click()
                loc.fill(value)
                # 回读确认
                v = loc.input_value(timeout=2000)
                if v == value:
                    log(f"{label} 填写成功 ({sel})")
                    return True
        except Exception:
            continue
    # JS setter 兜底
    ok = page.evaluate("""({sels, v}) => {
        for (const sel of sels) {
            const el = document.querySelector(sel);
            if (!el) continue;
            const d = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
            d.set.call(el, v);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
            if (el.value === v) return true;
        }
        return false;
    }""", {"sels": selectors, "v": value})
    log(f"{label} JS 兜底填写: {ok}")
    return ok


def click_exact_btn(page, text, scope_sel=None):
    return page.evaluate("""({text, scopeSel}) => {
        const root = scopeSel ? document.querySelector(scopeSel) : document;
        if (!root) return false;
        const btns = [...root.querySelectorAll('button')];
        for (const b of btns) {
            const r = b.getBoundingClientRect();
            if (r.width <= 0 || r.height <= 0 || b.disabled) continue;
            if ((b.innerText || b.textContent || '').trim() === text) { b.click(); return true; }
        }
        return false;
    }""", {"text": text, "scopeSel": scope_sel})


def process_user(browser, user):
    username = user["username"]
    safe = re.sub(r"[^a-z0-9]", "_", username)
    page = browser.new_page()
    page.on("dialog", lambda d: d.accept())
    page.set_default_timeout(30000)
    try:
        log(f"\n=== 处理用户: {username} ===")
        try:
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
        except Exception:
            time.sleep(2)
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
        time.sleep(3)

        has_form = page.locator('input[type="email"], input[name*="email" i]').count() > 0
        if has_form or "/login" in page.url:
            ts_ok = False
            for login_try in range(1, 4):
                if login_try > 1:
                    log(f"[登录阶段] Turnstile 未通过，刷新登录页重试 ({login_try}/3)...")
                    try:
                        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
                    except Exception:
                        pass
                    time.sleep(3)
                ts_ok = solve_turnstile(page, 60, "登录阶段")
                if ts_ok:
                    break
                time.sleep(2)
            if not ts_ok:
                log(f"::error::用户 {username} 登录 Turnstile 连续 3 次未通过")
                send_tg(f"❌ *{escape_md(username)}*\n登录 Turnstile 连续 3 次未通过", shot(page, f"{safe}_turnstile_fail.png"))
                return False
            email_ok = fill_input(page, ['input[type="email"]', 'input[name*="email" i]', 'input[name="username"]'], username, "Email")
            pass_ok = fill_input(page, ['input[type="password"]'], user["password"], "Password")
            if not email_ok or not pass_ok:
                raise RuntimeError(f"凭据填写失败 email={email_ok} password={pass_ok}")
            time.sleep(0.5)
            if not click_exact_btn(page, "Login"):
                page.keyboard.press("Enter")
            time.sleep(3)
            end = time.time() + 30
            while time.time() < end:
                see_visible = page.evaluate("() => [...document.querySelectorAll('a,button')].some(e => (e.innerText||'').trim() === 'See' && e.getBoundingClientRect().width > 0)")
                if "login" not in page.url or see_visible:
                    break
                time.sleep(1)
            time.sleep(2)
            shot(page, f"{safe}_after_login.png")

        # 找 See 链接并点击
        see_clicked = False
        for _ in range(15):
            see_clicked = page.evaluate("""() => {
                const els = [...document.querySelectorAll('a,button')];
                for (const e of els) {
                    const t = (e.innerText || e.textContent || '').trim();
                    if (t === 'See' && e.getBoundingClientRect().width > 0) { e.click(); return true; }
                }
                return false;
            }""")
            if see_clicked:
                break
            time.sleep(1)

        if not see_clicked:
            body = page.evaluate("() => document.body.innerText").strip()
            shot(page, f"{safe}_see_notfound.png")
            if "You not have servers" in body or "0 Servers" in body or "0 servers" in body:
                log("暂无服务器可续期，视为成功跳过")
                send_tg(f"ℹ️ *{escape_md(username)}*\n暂无服务器可续期，已跳过")
                return True
            log(f"未找到 See 按钮，当前 URL: {page.url}")
            log(f"::error::用户 {username} 未找到 See 按钮，登录可能失败")
            send_tg(f"❌ *{escape_md(username)}*\n登录失败或未找到 See 按钮 (url={page.url})", shot(page, f"{safe}_login_fail.png"))
            return False

        log("已点击 See，进入服务器页面")
        time.sleep(4)
        renew_success = False
        fail_reason = f"续期失败，{RENEW_MAX_ATTEMPTS}次尝试均未成功"

        for attempt in range(1, RENEW_MAX_ATTEMPTS + 1):
            if "login" in page.url:
                log("页面回到登录页，中止续期重试")
                break
            log(f"\n[尝试 {attempt}/{RENEW_MAX_ATTEMPTS}] 点击 Renew...")
            clicked = page.evaluate("""() => {
                for (const b of document.querySelectorAll('button')) {
                    const t = (b.innerText || '').trim();
                    if (t === 'Renew' && b.getBoundingClientRect().width > 0 && !b.disabled) { b.click(); return true; }
                }
                return false;
            }""")
            if not clicked:
                log("未找到 Renew 按钮，结束尝试")
                break
            time.sleep(2)

            # 等弹窗
            modal_ok = False
            for _ in range(10):
                modal_ok = page.evaluate("""() => {
                    const m = [...document.querySelectorAll('.modal-content, [role="dialog"], .modal')].find(e => e.getBoundingClientRect().width > 0 && (e.innerText || '').includes('Renew'));
                    return !!m;
                }""")
                if modal_ok:
                    break
                time.sleep(1)
            if not modal_ok:
                log("模态框未出现，重试...")
                continue

            shot(page, f"{safe}_modal_{attempt}.png")
            altcha_ok = solve_altcha(page, max_attempts=12, timeout_s=120)
            if not altcha_ok:
                log("ALTCHA 未通过，刷新重试...")
                page.reload(wait_until="domcontentloaded")
                time.sleep(3)
                continue

            confirmed = page.evaluate("""() => {
                const modals = [...document.querySelectorAll('.modal-content, [role="dialog"], .modal')].filter(e => e.getBoundingClientRect().width > 0);
                for (const m of modals) {
                    for (const b of m.querySelectorAll('button')) {
                        if ((b.innerText || '').trim() === 'Renew' && !b.disabled) { b.click(); return true; }
                    }
                }
                return false;
            }""")
            if not confirmed:
                log("未找到弹窗确认按钮，刷新重试...")
                page.reload(wait_until="domcontentloaded")
                time.sleep(3)
                continue
            log("已点击确认 Renew")

            captcha_err = False
            not_yet_text = None
            for _ in range(20):
                st = page.evaluate("""() => {
                    const txt = document.body.innerText || '';
                    const vis = re => [...document.querySelectorAll('div,span,p,small,strong')].some(e => e.getBoundingClientRect().width > 0 && re.test((e.innerText||'').trim()) && (e.innerText||'').length < 300);
                    return { cap: vis(/Please complete the captcha to continue/), notYet: (txt.match(/You can't renew your server yet[^\\n]{0,200}/) || [null])[0] };
                }""")
                if st["cap"]:
                    captcha_err = True
                    break
                if st["notYet"]:
                    not_yet_text = st["notYet"]
                    break
                time.sleep(0.2)
            time.sleep(2)

            if not_yet_text:
                m = re.search(r"as of\s+(.*?)\s*\(", not_yet_text)
                date_str = m.group(1) if m else not_yet_text[:120]
                log(f"⏳ 暂无法续期 (还没到时间)。下次可续期: {date_str}")
                page.evaluate("""() => {
                    const modals = [...document.querySelectorAll('.modal-content, [role="dialog"], .modal')].filter(e => e.getBoundingClientRect().width > 0);
                    for (const m of modals) {
                        const c = m.querySelector('[aria-label="Close"], .btn-close, button.close');
                        if (c) { c.click(); break; }
                    }
                }""")
                time.sleep(1)
                sp = shot(page, f"{safe}_skip.png")
                send_tg(f"⏳ *{escape_md(username)}*\n暂无法续期，下次可续期时间: {escape_md(date_str)}", sp)
                renew_success = True
                break

            if captcha_err:
                log("⚠️ 服务器提示 captcha 未完成，刷新重试...")
                page.reload(wait_until="domcontentloaded")
                time.sleep(3)
                continue

            # 检查弹窗是否关闭
            closed = False
            for _ in range(10):
                modal_visible = page.evaluate("""() => {
                    return [...document.querySelectorAll('.modal-content, [role="dialog"], .modal')].some(e => {
                        const r = e.getBoundingClientRect();
                        return r.width > 0 && getComputedStyle(e).display !== 'none' && (e.innerText || '').includes('Renew');
                    });
                }""")
                if not modal_visible:
                    closed = True
                    break
                time.sleep(1)

            if closed:
                log("✅ Renew successful!")
                sp = shot(page, f"{safe}_success.png")
                send_tg(f"✅ *{escape_md(username)}*\n续期成功！", sp)
                renew_success = True
                break
            else:
                log("模态框未关闭，刷新重试...")
                page.reload(wait_until="domcontentloaded")
                time.sleep(3)

        if renew_success:
            shot(page, f"{safe}.png")
            return True
        fail_reason = f"续期失败，{RENEW_MAX_ATTEMPTS}次尝试均未成功"
        sp = shot(page, f"{safe}_renew_fail.png")
        send_tg(f"❌ *{escape_md(username)}*\n{fail_reason}", sp)
        log(f"::error::用户 {username} {fail_reason}")
        return False
    except Exception as e:
        log(f"用户 {username} 处理异常: {e}")
        log(f"::error::用户 {username} 处理异常: {e}")
        send_tg(f"❌ *{escape_md(username)}*\n处理异常: {escape_md(str(e)[:150])}", shot(page, f"{safe}_exception.png"))
        return False
    finally:
        try:
            page.close()
        except Exception:
            pass


def main():
    users = get_users()
    if not users:
        log("USERS_JSON 为空或格式错误")
        return 1
    log(f"共 {len(users)} 个用户")
    proxy = parse_proxy()
    camou_kwargs = {"headless": False, "humanize": True, "geoip": True, "locale": "en-US", "os": "windows", "i_know_what_im_doing": True}
    if proxy:
        camou_kwargs["proxy"] = proxy

    succeeded, failed = [], []
    with Camoufox(**camou_kwargs) as browser:
        for user in users:
            if process_user(browser, user):
                succeeded.append(user["username"])
            else:
                failed.append(user["username"])

    log("\n========== 执行汇总 ==========")
    log(f"✅ 成功: {len(succeeded)} 个，❌ 失败: {len(failed)} 个")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            lines = [
                "## Katabump Renew 结果",
                "",
                f"- 总账号: {len(users)}",
                f"- ✅ 成功: {len(succeeded)}",
                f"- ❌ 失败: {len(failed)} " + ("(" + ", ".join(failed) + ")" if failed else ""),
                "",
                f"**状态: {'全部成功' if not failed else '失败 (exit 1)'}**",
            ]
            with open(summary_path, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except Exception as e:
            log(f"写 Summary 失败: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
