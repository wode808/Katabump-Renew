import os
import hashlib
from pathlib import Path
import time
import subprocess
import urllib.request
import urllib.parse
import json
import random
import datetime
from camoucat.sync_api import Camoucat

_account = os.environ["KATABUMP_ACCOUNT"].split(",")
USERNAME = _account[0].strip()
PASSWORD = _account[1].strip()
LOCAL_PROXY = "http://127.0.0.1:8080"

TARGET_SERVER_ID = os.environ.get("KATABUMP_SERVER_ID", "").strip()
TARGET_URL = f"https://dashboard.katabump.com/servers/edit?id={TARGET_SERVER_ID}"

_tg = os.environ["TG_BOT"].split(",")
TG_CHAT_ID = _tg[0].strip()
TG_TOKEN = _tg[1].strip()

# ============================================================
# cron-job.org 写回
# CRON_JOB 格式：API_KEY,JOB_ID
# 每次根据服务器到期日，写回到期前一天 11:00-11:59（上海时间）
# ============================================================
CRON_JOB = os.environ.get("CRON_JOB", "").strip()

if CRON_JOB:
    try:
        CRON_API_KEY, CRON_JOB_ID = [x.strip() for x in CRON_JOB.split(",", 1)]
    except ValueError:
        CRON_API_KEY = ""
        CRON_JOB_ID = ""
else:
    CRON_API_KEY = ""
    CRON_JOB_ID = ""


def update_cronjob_schedule_for_expiry(expiry: str) -> bool:
    """将 cron-job.org 写回到期前一天 11:00-11:59（Asia/Shanghai）。"""
    if not CRON_API_KEY or not CRON_JOB_ID:
        print("ℹ️ 未配置 CRON_JOB，跳过 Cron 写回")
        return False

    if not expiry:
        print("⚠️ 没有获取到到期日期，无法写回 Cron")
        return False

    try:
        expiry_date = datetime.datetime.strptime(expiry.strip(), "%Y-%m-%d").date()
    except ValueError:
        print(f"⚠️ 到期日期格式无法解析：{expiry}")
        return False

    # 到期前一天，上海时间 11:00-11:59 内随机一分钟
    run_date = expiry_date - datetime.timedelta(days=1)
    run_minute = random.randint(0, 59)

    url = f"https://api.cron-job.org/jobs/{CRON_JOB_ID}"
    payload = {
        "job": {
            "schedule": {
                "timezone": "Asia/Shanghai",
                "expiresAt": 0,
                "hours": [11],
                "minutes": [run_minute],
                "mdays": [run_date.day],
                "months": [run_date.month],
                "wdays": [-1],
            }
        }
    }

    print(
        f"🕚 Cron 写回目标：{run_date.strftime('%Y-%m-%d')} "
        f"11:{run_minute:02d}（上海时间）"
    )

    data = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {CRON_API_KEY}",
        "Content-Type": "application/json",
        "User-Agent": "XServer-Renew/1.0",
    }

    for attempt in range(1, 4):
        try:
            req = urllib.request.Request(
                url, data=data, headers=headers, method="PATCH"
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                status = resp.getcode()
                body = resp.read().decode("utf-8", errors="ignore")

            if 200 <= status < 300:
                print("✅ Cron 写回成功")
                return True

            print(f"⚠️ Cron 写回 HTTP {status}: {body[:300]}")
            if attempt < 3:
                time.sleep(5 * attempt)

        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="ignore")
            print(f"⚠️ Cron 写回 HTTP {e.code}: {body[:300]}")

            if e.code == 429:
                retry_after = e.headers.get("Retry-After")
                try:
                    wait = max(1, int(retry_after)) if retry_after else 15 * attempt
                except ValueError:
                    wait = 15 * attempt
            else:
                wait = 5 * attempt

            if attempt < 3:
                print(f"⏳ {wait} 秒后重试 Cron 写回...")
                time.sleep(wait)

        except Exception as e:
            print(f"⚠️ Cron 写回异常（第 {attempt}/3 次）：{e}")
            if attempt < 3:
                time.sleep(5 * attempt)

    print("❌ Cron 写回失败，但不影响本次续期结果")
    return False



# ============================================================
# TG 推送
# ============================================================

def now_str():
    import datetime
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')

def send_tg(result, expiry=""):
    msg = (
        f"🎮 Katabump 服务器续期通知\n"
        f"🕐 运行时间: {now_str()}\n"
        f"🖥 服务器: ID {TARGET_SERVER_ID}\n"
        f"📊 续期结果: {result}"
    )
    if expiry:
        msg += f"\n📅 到期时间: {expiry}"
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": TG_CHAT_ID,
        "text": msg,
    }).encode()
    try:
        req = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(f"📨 TG推送成功")
    except Exception as e:
        print(f"⚠️ TG推送失败：{e}")


# ============================================================
# 到期日提取
# ============================================================

def extract_expiry(sb) -> str:
    try:
        return sb.execute_script("""
            (function(){
                var els = document.querySelectorAll('.col-lg-9.col-md-8');
                for (var i = 0; i < els.length; i++) {
                    var text = els[i].textContent.trim();
                    if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return text;
                }
                return '';
            })()
        """) or ''
    except Exception:
        return ''


# ============================================================
# Turnstile 工具函数（登录页用）
# ============================================================

EXPAND_POPUP_JS = """
(function() {
    var turnstileInput = document.querySelector('input[name="cf-turnstile-response"]');
    if (!turnstileInput) return;
    var el = turnstileInput;
    for (var i = 0; i < 20; i++) {
        el = el.parentElement;
        if (!el) break;
        var style = window.getComputedStyle(el);
        if (style.overflow === 'hidden' || style.overflowX === 'hidden' || style.overflowY === 'hidden') {
            el.style.overflow = 'visible';
        }
        el.style.minWidth = 'max-content';
    }
})();
"""

INJECT_TOKEN_LISTENER_JS = """
(function() {
    if (window.__cf_token_listener_injected__) return;
    window.__cf_token_listener_injected__ = true;
    window.__cf_turnstile_token__ = '';

    window.addEventListener('message', function(e) {
        if (!e.origin || e.origin.indexOf('cloudflare.com') === -1) return;
        var d = e.data;
        if (!d || d.event !== 'complete' || !d.token) return;

        console.log('[TokenCapture] complete event, token length:', d.token.length);
        window.__cf_turnstile_token__ = d.token;

        var inputs = document.querySelectorAll(
            'input[name="cf-turnstile-response"], input[name="cf_turnstile_response"]'
        );
        for (var i = 0; i < inputs.length; i++) {
            try {
                var nativeSet = Object.getOwnPropertyDescriptor(
                    HTMLInputElement.prototype, 'value'
                ).set;
                nativeSet.call(inputs[i], d.token);
                inputs[i].dispatchEvent(new Event('input',  {bubbles: true}));
                inputs[i].dispatchEvent(new Event('change', {bubbles: true}));
            } catch(err) {
                inputs[i].value = d.token;
            }
        }
    });
    console.log('[TokenCapture] postMessage listener injected');
})();
"""

READ_CAPTURED_TOKEN_JS = """
(function(){
    return window.__cf_turnstile_token__ || '';
})()
"""


def xdotool_click(x, y):
    x, y = int(x), int(y)
    try:
        result = subprocess.run(
            ["xdotool", "search", "--onlyvisible", "--class", "chrome"],
            capture_output=True, text=True, timeout=3
        )
        wids = [w for w in result.stdout.strip().split('\n') if w]
        if wids:
            subprocess.run(["xdotool", "windowactivate", wids[-1]],
                           timeout=2, stderr=subprocess.DEVNULL)
            time.sleep(0.2)
        subprocess.run(["xdotool", "mousemove", str(x), str(y)], timeout=2, check=True)
        time.sleep(0.15)
        subprocess.run(["xdotool", "click", "1"], timeout=2, check=True)
        print(f"📐 坐标点击成功")
        return True
    except Exception as e:
        print(f"⚠️ xdotool点击失败：{e}")
        return False


def get_window_offset(sb):
    try:
        result = subprocess.run(
            ["xdotool", "search", "--onlyvisible", "--class", "chrome"],
            capture_output=True, text=True, timeout=3
        )
        wids = [w for w in result.stdout.strip().split('\n') if w]
        if wids:
            geo = subprocess.run(
                ["xdotool", "getwindowgeometry", "--shell", wids[-1]],
                capture_output=True, text=True, timeout=3
            ).stdout
            geo_dict = {}
            for line in geo.strip().split('\n'):
                if '=' in line:
                    k, v = line.split('=', 1)
                    geo_dict[k.strip()] = int(v.strip())
            win_x = geo_dict.get('X', 0)
            win_y = geo_dict.get('Y', 0)
            info = sb.execute_script(
                "(function(){ return { outer: window.outerHeight, inner: window.innerHeight }; })()"
            )
            toolbar = info['outer'] - info['inner']
            if not (30 <= toolbar <= 200):
                toolbar = 87
            return win_x, win_y, toolbar
    except Exception:
        pass
    try:
        info = sb.execute_script("""
            (function(){
                return {
                    screenX: window.screenX || 0,
                    screenY: window.screenY || 0,
                    outer: window.outerHeight,
                    inner: window.innerHeight
                };
            })()
        """)
        toolbar = info['outer'] - info['inner']
        if not (30 <= toolbar <= 200):
            toolbar = 87
        return info['screenX'], info['screenY'], toolbar
    except Exception:
        return 0, 0, 87


def turnstile_exists(sb) -> bool:
    try:
        return sb.execute_script(
            "(function(){ return document.querySelector('input[name=\"cf-turnstile-response\"]') !== null; })()"
        )
    except Exception:
        return False


def check_turnstile_token(sb) -> bool:
    try:
        input_ok = sb.execute_script("""
            (function(){
                var input = document.querySelector('input[name="cf-turnstile-response"]');
                return input && input.value && input.value.length > 20;
            })()
        """)
        if input_ok:
            return True
    except Exception:
        pass
    try:
        token = sb.execute_script(READ_CAPTURED_TOKEN_JS)
        if token and len(token) > 20:
            return True
    except Exception:
        pass
    return False


def get_turnstile_token_value(sb) -> str:
    try:
        token = sb.execute_script(READ_CAPTURED_TOKEN_JS)
        if token and len(token) > 20:
            return token
    except Exception:
        pass
    try:
        token = sb.execute_script("""
            (function(){
                var input = document.querySelector('input[name="cf-turnstile-response"]');
                return (input && input.value) ? input.value : '';
            })()
        """)
        if token and len(token) > 20:
            return token
    except Exception:
        pass
    return ''


def get_turnstile_coords(sb):
    try:
        return sb.execute_script("""
            (function(){
                var container = document.querySelector('.cf-turnstile');
                if (!container) return null;
                var rect = container.getBoundingClientRect();
                if (rect.width === 0 || rect.height === 0) return null;
                return {
                    click_x: Math.round(rect.x + 22),
                    click_y: Math.round(rect.y + rect.height / 2)
                };
            })()
        """)
    except Exception:
        return None


def solve_turnstile(sb):
    """检查站点正常签发的 Turnstile 响应，不伪造或复用 token。"""
    print("📡 监控 Cloudflare Turnstile 状态...")
    for attempt in range(90):
        if check_turnstile_token(sb):
            print("✅ Cloudflare Turnstile 已完成验证")
            return True
        if attempt in (5, 30, 60):
            sb.save_screenshot(f"turnstile_wait_{attempt}.png")
            print(f"⏳ Turnstile 尚未完成（{attempt}/90 秒）")
        time.sleep(1)
    sb.save_screenshot("turnstile_fail.png")
    print("❌ Turnstile 未完成，停止登录提交")
    return False

# ============================================================
# ALTCHA 工具函数（续期弹窗用）
# ============================================================

def altcha_exists(sb) -> bool:
    try:
        return sb.execute_script("""
            (function(){
                return document.querySelector('input[name="altcha"]') !== null ||
                       document.querySelector('altcha-widget') !== null;
            })()
        """)
    except Exception:
        return False


def check_altcha_token(sb) -> bool:
    try:
        return sb.execute_script("""
            (function(){
                var el = document.querySelector('input[name="altcha"]');
                return el && el.value && el.value.length > 0;
            })()
        """)
    except Exception:
        return False


def get_altcha_token_value(sb) -> str:
    try:
        return sb.execute_script("""
            (function(){
                var el = document.querySelector('input[name="altcha"]');
                return (el && el.value) ? el.value : '';
            })()
        """) or ''
    except Exception:
        return ''


def get_altcha_coords(sb):
    try:
        return sb.execute_script("""
            (function(){
                var anchor = document.querySelector('altcha-widget') ||
                             document.querySelector('input[name="altcha"]') ||
                             document.querySelector('[class*="altcha"]');
                if (!anchor) return null;
                var rect = anchor.getBoundingClientRect();
                if (rect.width === 0 || rect.height === 0) return null;
                return {
                    click_x: Math.round(rect.left + 24),
                    click_y: Math.round(rect.top + rect.height / 2 - 12)
                };
            })()
        """)
    except Exception:
        return None


def solve_altcha(sb):
    print("⏳ 等待网站完成 ALTCHA 验证...")
    for _ in range(90):
        if check_altcha_token(sb):
            print("✅ ALTCHA 验证完成")
            return True
        time.sleep(1)
    sb.save_screenshot("altcha_pending.png")
    return False

# ============================================================
# 主流程
# ============================================================

class BrowserAdapter:
    def __init__(self, page):
        self.page = page
    def open(self, url):
        self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
    def uc_open_with_reconnect(self, url, reconnect_time=4):
        self.open(url)
        time.sleep(reconnect_time)
    def execute_script(self, script, *args):
        return self._evaluate(script, args)
    def _evaluate(self, script, args):
        # Selenium executes a script body with `arguments`; Playwright evaluates a function.
        return self.page.evaluate("(args) => { const arguments = args; " + ("return " + script.strip().rstrip(";") + ";" if script.lstrip().startswith("(") else script) + " }", list(args))
    def save_screenshot(self, path):
        self.page.screenshot(path=path, full_page=True)
    def get_text(self, selector):
        return self.page.locator(selector).first.inner_text(timeout=5000)
    def get_current_url(self):
        return self.page.url
    def wait_for_element_visible(self, selector, timeout=20):
        self.page.locator(selector).first.wait_for(state="visible", timeout=timeout*1000)
    def type(self, selector, value):
        self.page.locator(selector).first.fill(value)
    def click(self, selector):
        self.page.locator("xpath=" + selector if selector.startswith("//") else selector).first.click(timeout=15000)
    def is_element_visible(self, selector):
        try:
            if selector.startswith("//"):
                selector = "xpath=" + selector
            return self.page.locator(selector).first.is_visible()
        except Exception:
            return False

PROFILE_DIR = Path.home() / ".cache" / "katabump_profiles_camoucat" / hashlib.sha256(USERNAME.encode()).hexdigest()[:12]
PROFILE_DIR.mkdir(parents=True, exist_ok=True)

def run_script():
    print("🔧 启动浏览器...")

    with Camoucat(headless="virtual", os="linux", locale="en-US", humanize=True,
                   main_world_eval=True, persistent_context=True, user_data_dir=str(PROFILE_DIR),
                   proxy={"server": LOCAL_PROXY} if os.environ.get("GOST_PROXY") else None,
                   geoip=bool(os.environ.get("GOST_PROXY"))) as browser:
        page = browser.pages[0] if browser.pages else browser.new_page()
        sb = BrowserAdapter(page)
        print("🚀 浏览器就绪！")

        # ── IP 验证 ──────────────────────────────────────────
        print("🌐 验证出口IP...")
        try:
            sb.open("https://api.ipify.org/?format=json")
            import re as _re
            ip_text = sb.get_text('body')
            ip_text = _re.sub(r'(\d+\.\d+\.\d+\.)\d+', r'\1xx', ip_text)
            print(f"✅ 出口IP确认：{ip_text}")
        except Exception:
            print("⚠️ IP验证超时，跳过")

        # ── 登录 ─────────────────────────────────────────────
        print("🔑 打开登录页面...")
        sb.uc_open_with_reconnect("https://dashboard.katabump.com/auth/login", reconnect_time=4)
        time.sleep(3)

        already_logged_in = "/dashboard" in sb.get_current_url() and "/auth/login" not in sb.get_current_url()
        if already_logged_in:
            print("✅ 已有登录态，跳过登录表单")
        else:
            print("✏️ 填写账号密码...")
            try:
                sb.wait_for_element_visible('input[name="email"]', timeout=20)
                sb.type('input[name="email"]', USERNAME)
                sb.type('input[name="password"]', PASSWORD)
            except Exception:
                print("❌ 登录框加载失败")
                sb.save_screenshot("login_fail.png")
                send_tg("❌ 登录框加载失败")
                return

            print("⏳ 等待验证组件...")
            for _ in range(10):
                if turnstile_exists(sb):
                    print("✅ 验证组件就绪")
                    break
                time.sleep(0.5)

            if turnstile_exists(sb):
                if not solve_turnstile(sb):
                    sb.save_screenshot("login_turnstile_fail.png")
                    send_tg("❌ 登录Turnstile验证失败")
                    return
            else:
                print("➡️ 无验证组件，直接提交...")

            print("📤 提交登录请求...")
            try:
                sb.click('button[type="submit"]')
            except Exception:
                print("❌ 登录按钮不可用")
                sb.save_screenshot("login_submit_fail.png")
                send_tg("❌ 登录按钮不可用")
                return

            print("⏳ 等待登录跳转...")
            for _ in range(80):
                try:
                    if "/dashboard" in sb.get_current_url():
                        print("✅ 登录成功！")
                        break
                except Exception:
                    pass
                time.sleep(0.5)
            else:
                print("❌ 登录等待超时")
                sb.save_screenshot("login_timeout.png")
                send_tg("❌ 登录等待超时")
                return

        # ── 从 Dashboard 进入服务器详情页 ───────────────────────
        print("🔍 进入服务器页面...")

        # 直接访问 /servers/edit?id=... 会被 KataBump 重定向回 Dashboard。
        # 因此按照网页实际流程：Dashboard -> 对应服务器 -> See。
        try:
            sb.open("https://dashboard.katabump.com/dashboard")
        except Exception as e:
            pass

        time.sleep(4)

        target_id = TARGET_SERVER_ID.strip()
        pass

        # 收集 Dashboard 中实际存在的服务器链接。
        # 不再只依赖 body.innerText 搜索 ID，因为服务器表格可能由前端组件渲染，
        # body 文本与 DOM 链接的时序可能不同。
        server_links = []
        try:
            server_links = sb.execute_script("""
                (function() {
                    var result = [];
                    var links = document.querySelectorAll('a');

                    for (var i = 0; i < links.length; i++) {
                        var a = links[i];
                        var href = a.getAttribute('href') || '';
                        var text = (a.innerText || a.textContent || '')
                            .replace(/\s+/g, ' ')
                            .trim();

                        if (
                            text.toLowerCase() === 'see' ||
                            /\/servers\//i.test(href) ||
                            /\/server/i.test(href)
                        ) {
                            result.push({
                                text: text,
                                href: href
                            });
                        }
                    }

                    return result;
                })()
            """) or []

            pass
            for item in server_links:
                pass

        except Exception as e:
            pass

        # 第一优先级：
        # 1. href 中包含目标 ID
        # 2. href 中包含 /servers/ 且文字为 See
        clicked_see = False

        try:
            clicked_see = sb.execute_script("""
                (function(targetId) {
                    var links = document.querySelectorAll('a');

                    // 优先匹配 href 中的目标服务器 ID
                    for (var i = 0; i < links.length; i++) {
                        var a = links[i];
                        var href = a.getAttribute('href') || '';
                        var text = (a.innerText || a.textContent || '')
                            .replace(/\s+/g, ' ')
                            .trim();

                        if (
                            targetId &&
                            href.indexOf(targetId) !== -1 &&
                            (
                                text.toLowerCase() === 'see' ||
                                /\/servers\//i.test(href)
                            )
                        ) {
                            a.scrollIntoView({
                                behavior: 'instant',
                                block: 'center'
                            });
                            a.click();
                            return true;
                        }
                    }

                    return false;
                })(arguments[0])
            """, target_id)

            if clicked_see:
                print("✅ 已点击目标服务器的 See")
        except Exception as e:
            pass

        # 第二优先级：
        # 当前账户 Dashboard 显示只有 1 台服务器。
        # 如果只有一个服务器 See 链接，即使 TARGET_SERVER_ID 因环境变量格式问题
        # 没有匹配，也直接点击唯一的 See。
        if not clicked_see:
            try:
                clicked_see = sb.execute_script("""
                    (function() {
                        var candidates = [];
                        var links = document.querySelectorAll('a');

                        for (var i = 0; i < links.length; i++) {
                            var a = links[i];
                            var href = a.getAttribute('href') || '';
                            var text = (a.innerText || a.textContent || '')
                                .replace(/\s+/g, ' ')
                                .trim();

                            if (
                                text.toLowerCase() === 'see' &&
                                /\/servers\//i.test(href)
                            ) {
                                candidates.push(a);
                            }
                        }

                        // Dashboard 当前只有 1 台服务器时使用唯一 See。
                        if (candidates.length === 1) {
                            candidates[0].scrollIntoView({
                                behavior: 'instant',
                                block: 'center'
                            });
                            candidates[0].click();
                            return true;
                        }

                        return false;
                    })()
                """)

                if clicked_see:
                    print("✅ 已点击唯一服务器的 See")
            except Exception as e:
                pass

        # 第三优先级：如果链接没有 /servers/，但页面只有一个 See，
        # 仍允许点击唯一的 See，并由后面的 URL 检查判断是否进入正确页面。
        if not clicked_see:
            try:
                clicked_see = sb.execute_script("""
                    (function() {
                        var candidates = [];
                        var links = document.querySelectorAll('a');

                        for (var i = 0; i < links.length; i++) {
                            var a = links[i];
                            var text = (a.innerText || a.textContent || '')
                                .replace(/\s+/g, ' ')
                                .trim();

                            if (text.toLowerCase() === 'see') {
                                candidates.push(a);
                            }
                        }

                        if (candidates.length === 1) {
                            candidates[0].scrollIntoView({
                                behavior: 'instant',
                                block: 'center'
                            });
                            candidates[0].click();
                            return true;
                        }

                        return false;
                    })()
                """)

                if clicked_see:
                    print("✅ 已点击 Dashboard 唯一的 See")
            except Exception as e:
                pass

        if not clicked_see:
            print("❌ Dashboard 中无法找到可点击的 See")
            sb.save_screenshot("server_see_missing.png")
            send_tg(f"❌ 无法进入服务器详情页，目标ID: {target_id}")
            return

        # 等待跳转
        for _ in range(30):
            time.sleep(0.5)
            try:
                current_url = sb.get_current_url()
                if (
                    "/servers/" in current_url
                    and "dashboard" not in current_url
                ):
                    break
            except Exception:
                pass

        current_url = sb.get_current_url()
        pass

        if "auth/login" in current_url:
            print("❌ 被踢回登录页")
            sb.save_screenshot("server_page_login_redirect.png")
            send_tg("❌ 进入服务器页面后被踢回登录页")
            return

        if "/servers/" not in current_url or current_url.rstrip("/").endswith("/dashboard"):
            print("❌ 点击 See 后仍未进入服务器页面")
            sb.save_screenshot("server_page_fail.png")

            try:
                page_info = sb.execute_script("""
                    (function() {
                        return {
                            url: location.href,
                            title: document.title || '',
                            body: document.body
                                ? (document.body.innerText || '').substring(0, 5000)
                                : ''
                        };
                    })()
                """)

                pass
                pass
                pass
            except Exception as e:
                pass

            send_tg(f"❌ 点击 See 后未进入服务器页面，当前URL: {current_url}")
            return

        time.sleep(2)
        sb.save_screenshot("server_page.png")
        print("✅ 已进入服务器详情页面")
        # ── 点击页面上的 Renew，打开续期弹窗 ─────────────────────
        print("🔍 查找页面「Renew」按钮...")

        renew_btn = None

        # 截图确认页面底部有：
        # Delete server    Renew
        # 点击这个 Renew 后会打开一个 Renew 弹窗。
        renew_selectors = [
            '//button[normalize-space(.)="Renew"]',
            '//a[normalize-space(.)="Renew"]',
            '//*[@role="button" and normalize-space(.)="Renew"]',
            '//button[contains(normalize-space(.), "Renew")]',
            '//a[contains(normalize-space(.), "Renew")]',
        ]

        for sel in renew_selectors:
            try:
                if sb.is_element_visible(sel):
                    renew_btn = sel
                    print(f"✅ 找到页面 Renew: {sel}")
                    break
            except Exception:
                continue

        # JS 备用定位：只找当前可见、文字精确为 Renew 的可点击元素。
        if not renew_btn:
            try:
                found = sb.execute_script("""
                    (function() {
                        var els = document.querySelectorAll(
                            'button, a, [role="button"], input[type="button"], input[type="submit"]'
                        );

                        for (var i = 0; i < els.length; i++) {
                            var el = els[i];
                            var text = (el.innerText || el.textContent || el.value || '')
                                .replace(/\\s+/g, ' ')
                                .trim();
                            var r = el.getBoundingClientRect();
                            var s = window.getComputedStyle(el);

                            if (
                                text.toLowerCase() === 'renew' &&
                                r.width > 0 &&
                                r.height > 0 &&
                                s.display !== 'none' &&
                                s.visibility !== 'hidden'
                            ) {
                                el.scrollIntoView({
                                    behavior: 'instant',
                                    block: 'center'
                                });
                                window.__katabump_outer_renew__ = el;
                                return true;
                            }
                        }
                        return false;
                    })()
                """)

                if found:
                    renew_btn = "__JS_OUTER_RENEW__"
                    print("✅ JS找到页面 Renew")
            except Exception as e:
                pass

        if not renew_btn:
            print("❌ 页面 Renew 按钮缺失")
            sb.save_screenshot("no_renew_btn.png")
            send_tg("❌ 页面 Renew 按钮缺失")
            return

        # ── 点击页面 Renew，打开弹窗 ─────────────────────────────
        try:
            if renew_btn == "__JS_OUTER_RENEW__":
                clicked = sb.execute_script("""
                    (function() {
                        var el = window.__katabump_outer_renew__;
                        if (!el) return false;

                        el.scrollIntoView({
                            behavior: 'instant',
                            block: 'center'
                        });
                        el.click();
                        return true;
                    })()
                """)

                if not clicked:
                    raise Exception("JS点击页面 Renew 失败")
            else:
                sb.click(renew_btn)

            print("✅ 已点击页面 Renew，等待续期弹窗...")
        except Exception as e:
            print(f"❌ 点击页面 Renew 失败: {e}")
            sb.save_screenshot("renew_open_fail.png")
            send_tg(f"❌ 点击页面 Renew 失败：{e}")
            return

        # ── 等待 Renew 弹窗 ─────────────────────────────────────
        modal_found = False

        for _ in range(20):
            time.sleep(0.5)

            try:
                modal_found = sb.execute_script("""
                    (function() {
                        var els = document.querySelectorAll(
                            '.modal, [role="dialog"], .modal-dialog'
                        );

                        for (var i = 0; i < els.length; i++) {
                            var el = els[i];
                            var r = el.getBoundingClientRect();
                            var s = window.getComputedStyle(el);

                            if (
                                r.width > 0 &&
                                r.height > 0 &&
                                s.display !== 'none' &&
                                s.visibility !== 'hidden'
                            ) {
                                var txt = (el.innerText || el.textContent || '')
                                    .replace(/\\s+/g, ' ')
                                    .trim();

                                if (
                                    txt.indexOf('Renew') !== -1 ||
                                    txt.indexOf('extend the life') !== -1
                                ) {
                                    return true;
                                }
                            }
                        }

                        return false;
                    })()
                """)

                if modal_found:
                    break
            except Exception:
                pass

        if not modal_found:
            print("❌ Renew弹窗未出现")
            sb.save_screenshot("renew_modal_missing.png")
            send_tg("❌ Renew弹窗未出现")
            return

        print("✅ Renew弹窗已出现")
        sb.save_screenshot("renew_modal.png")

        # ── 弹窗内的第二个 Renew 才是真正提交按钮 ────────────────
        print("🔍 查找弹窗内「Renew」提交按钮...")

        confirm_btn = None

        # 优先使用实际弹窗容器。
        modal_selectors = [
            '#renew-modal',
            '.modal.show',
            '.modal[style*="display: block"]',
            '[role="dialog"]',
        ]

        for modal_sel in modal_selectors:
            try:
                # 弹窗中最后一个 Renew 按钮就是提交按钮。
                candidate = sb.execute_script("""
                    (function(selector) {
                        var modal = document.querySelector(selector);
                        if (!modal) return null;

                        var els = modal.querySelectorAll(
                            'button, a, [role="button"], input[type="button"], input[type="submit"]'
                        );

                        for (var i = els.length - 1; i >= 0; i--) {
                            var el = els[i];
                            var text = (el.innerText || el.textContent || el.value || '')
                                .replace(/\\s+/g, ' ')
                                .trim();
                            var r = el.getBoundingClientRect();
                            var s = window.getComputedStyle(el);

                            if (
                                text.toLowerCase() === 'renew' &&
                                r.width > 0 &&
                                r.height > 0 &&
                                s.display !== 'none' &&
                                s.visibility !== 'hidden'
                            ) {
                                el.scrollIntoView({
                                    behavior: 'instant',
                                    block: 'center'
                                });
                                window.__katabump_confirm_renew__ = el;
                                return true;
                            }
                        }

                        return false;
                    })(arguments[0])
                """, modal_sel)

                if candidate:
                    confirm_btn = "__JS_CONFIRM_RENEW__"
                    print(f"✅ 找到弹窗 Renew: {modal_sel}")
                    break
            except Exception:
                continue

        # 如果没有固定 modal ID，扫描当前可见弹窗。
        if not confirm_btn:
            try:
                found = sb.execute_script("""
                    (function() {
                        var modals = document.querySelectorAll(
                            '.modal, [role="dialog"], .modal-dialog'
                        );

                        for (var m = 0; m < modals.length; m++) {
                            var modal = modals[m];
                            var mr = modal.getBoundingClientRect();
                            var ms = window.getComputedStyle(modal);

                            if (
                                mr.width <= 0 ||
                                mr.height <= 0 ||
                                ms.display === 'none' ||
                                ms.visibility === 'hidden'
                            ) {
                                continue;
                            }

                            var els = modal.querySelectorAll(
                                'button, a, [role="button"], input[type="button"], input[type="submit"]'
                            );

                            for (var i = els.length - 1; i >= 0; i--) {
                                var el = els[i];
                                var text = (el.innerText || el.textContent || el.value || '')
                                    .replace(/\\s+/g, ' ')
                                    .trim();
                                var r = el.getBoundingClientRect();

                                if (
                                    text.toLowerCase() === 'renew' &&
                                    r.width > 0 &&
                                    r.height > 0
                                ) {
                                    window.__katabump_confirm_renew__ = el;
                                    return true;
                                }
                            }
                        }

                        return false;
                    })()
                """)

                if found:
                    confirm_btn = "__JS_CONFIRM_RENEW__"
                    print("✅ JS找到弹窗 Renew")
            except Exception as e:
                pass

        if not confirm_btn:
            print("❌ 弹窗内 Renew 提交按钮缺失")
            sb.save_screenshot("no_confirm_renew.png")
            send_tg("❌ 弹窗内 Renew 提交按钮缺失")
            return

        # ── 点击第二个 Renew，真正提交续期 ───────────────────────
        try:
            clicked = sb.execute_script("""
                (function() {
                    var el = window.__katabump_confirm_renew__;
                    if (!el) return false;

                    el.scrollIntoView({
                        behavior: 'instant',
                        block: 'center'
                    });

                    el.click();
                    return true;
                })()
            """)

            if not clicked:
                raise Exception("点击弹窗 Renew 失败")

            print("✅ 已点击弹窗 Renew，提交续期申请...")
        except Exception as e:
            print(f"❌ 提交续期失败: {e}")
            sb.save_screenshot("renew_submit_fail.png")
            send_tg(f"❌ 提交续期失败：{e}")
            return

        # ── 等待服务器响应 ──────────────────────────────────────
        time.sleep(5)

        # 等待页面上的成功/错误提示变化
        for _ in range(10):
            try:
                if (
                    sb.is_element_visible('.alert-success') or
                    sb.is_element_visible('.alert-danger')
                ):
                    break
            except Exception:
                pass
            time.sleep(0.5)

        # ── 判断续期结果 ────────────────────────────────────────
        try:
            if sb.is_element_visible('.alert-success'):
                alert_text = sb.get_text('.alert-success').strip()
                print(f"🎉 续期成功！{alert_text}")

                sb.save_screenshot("renew_success.png")

                expiry = extract_expiry(sb)
                if expiry:
                    print(f"📅 新到期时间：{expiry}")

                send_tg(
                    "✅ 续期成功！" +
                    (f" {alert_text}" if alert_text else ""),
                    expiry
                )
                update_cronjob_schedule_for_expiry(expiry)

            elif sb.is_element_visible('.alert-danger'):
                alert_text = sb.get_text('.alert-danger').strip()

                if "can't renew" in alert_text.lower() or "in 3 day" in alert_text.lower():
                    print("⏳ 当前仍未到可续期时间")
                    sb.save_screenshot("renew_too_early.png")

                    expiry = extract_expiry(sb)
                    if expiry:
                        print(f"📅 到期时间：{expiry}")

                    send_tg("⏳ 期限未至", expiry)
                    update_cronjob_schedule_for_expiry(expiry)
                else:
                    print(f"⚠️ 续期错误：{alert_text}")
                    sb.save_screenshot("renew_error.png")
                    send_tg(f"⚠️ 续期出错：{alert_text}")

            else:
                # 有些前端操作成功后不会立即显示 Bootstrap alert。
                # 此时重新读取页面上的 Expiry，判断是否已经变化。
                print("ℹ️ 未发现明确的成功/失败提示，检查到期时间...")
                time.sleep(2)

                expiry = extract_expiry(sb)

                if expiry:
                    print(f"📅 当前到期时间：{expiry}")

                sb.save_screenshot("renew_result_check.png")
                send_tg("ℹ️ 续期提交完成，未发现明确状态", expiry)
                update_cronjob_schedule_for_expiry(expiry)

        except Exception as e:
            print(f"❌ 续期结果判断异常：{e}")
            sb.save_screenshot("renew_result_error.png")
            send_tg(f"❌ 续期结果判断异常：{e}")


if __name__ == "__main__":
    run_script()
