"""
Rembayung Reservation Bot - ULTRA FAST Edition
===============================================
Maximum speed: JS-based interactions, instant form filling, smart waits.
No human simulation delays - every action fires as fast as the browser allows.
"""

import json
import time
import threading
import queue as _queue
import urllib.request
import re
from datetime import datetime
from pathlib import Path
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException,
    StaleElementReferenceException,
)
import config


class RembayungBot:
    def __init__(self, user):
        self.driver = None
        self.user = user
        self.user_label = user.get("name", "User")
        self.failed_times = set()
        self.last_seen_slots = []
        self.alerted_slots = {}
        self.current_selected_date = None
        self.current_selected_pax = None

    # ── Logging ───────────────────────────────────────────────

    def log(self, msg, level="INFO"):
        ts = datetime.now().strftime("%H:%M:%S")
        icon = {"INFO": "ℹ️", "OK": "✅", "WARN": "⚠️", "ERR": "❌", "WAIT": "⏳", "CLICK": "🖱️"}.get(level, "")
        print(f"[{ts}] [{self.user_label}] {icon}  {msg}")

    # ── Smart wait helper ─────────────────────────────────────

    def alert(self, title, lines=None):
        """Trigger local terminal/audio alerts and an optional webhook."""
        lines = lines or []
        self.log(title, "OK")
        for line in lines:
            self.log(line, "INFO")

        try:
            import winsound
        except ImportError:
            winsound = None

        repeat_count = max(1, int(getattr(config, "ALERT_REPEAT_COUNT", 3)))
        repeat_interval = max(0, float(getattr(config, "ALERT_REPEAT_INTERVAL", 1)))

        for _ in range(repeat_count):
            print("\a")
            if winsound:
                try:
                    winsound.Beep(1400, 500)
                except RuntimeError:
                    pass
            time.sleep(repeat_interval)

        webhook_url = getattr(config, "SLOT_ALERT_WEBHOOK_URL", "").strip()
        if webhook_url:
            payload = {
                "event": "restaurant_slot_found",
                "restaurant": "Rembayung",
                "user": self.user_label,
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "title": title,
                "details": lines,
            }
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                webhook_url,
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as response:
                    self.log(f"Webhook alert sent ({response.status})", "OK")
            except Exception as exc:
                self.log(f"Webhook alert failed: {exc}", "WARN")

        self.send_telegram_message(title, lines)

    def send_telegram_message(self, title, lines=None):
        """Send a Telegram bot message when bot token and chat ID are configured."""
        lines = lines or []
        bot_token = getattr(config, "TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = str(getattr(config, "TELEGRAM_CHAT_ID", "")).strip()
        if not bot_token or not chat_id:
            return

        text_lines = [title, *lines]
        payload = {
            "chat_id": chat_id,
            "text": "\n".join(text_lines),
            "disable_web_page_preview": True,
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                self.log(f"Telegram alert sent ({response.status})", "OK")
        except Exception as exc:
            self.log(f"Telegram alert failed: {exc}", "WARN")

    def wait_until(self, condition_fn, timeout=10, poll=0.1, desc="condition"):
        """Poll condition_fn() every `poll` seconds until True or timeout."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if condition_fn():
                    return True
            except Exception:
                pass
            time.sleep(poll)
        self.log(f"Timed out waiting for: {desc}", "WARN")
        return False

    def fetch_latest_api_key(self, silent=False):
        """Fetch the latest API key from the Rembayung page source.

        Args:
            silent: If True, suppress log output (used during tight polling).
        Returns:
            The API key string, or None if not found.
        """
        if not silent:
            self.log("🔑 Fetching latest API key from source...", "INFO")
        try:
            url = "https://letsumai.com/e/tQ2dyw"
            req = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=10) as response:
                page_source = response.read().decode("utf-8", errors="ignore")

            for marker in re.finditer(r"widgetApiKey", page_source, flags=re.IGNORECASE):
                start = max(0, marker.start() - 500)
                end = min(len(page_source), marker.end() + 1000)
                snippet = page_source[start:end]
                match = re.search(
                    r'value\s*=\s*["\']?([A-Za-z0-9-]{20,})["\']?',
                    snippet,
                    flags=re.IGNORECASE,
                )
                if match:
                    new_key = match.group(1).strip()
                    if len(new_key) > 20:
                        if not silent:
                            self.log(f"✅ Found API key: {new_key[:20]}...", "OK")
                        return new_key
        except Exception as e:
            if not silent:
                self.log(f"Failed to fetch API key from source: {e}", "WARN")
        return None

    def monitor_for_key_change(self, known_bad_key, num_threads=5):
        """Phase 3: Multi-threaded zero-sleep hot-poll.

        Spins `num_threads` daemon threads that each fire back-to-back HTTP
        requests with NO sleep between them.  The instant any thread sees a
        key that differs from `known_bad_key` it signals a threading.Event
        and this method returns — latency is bounded only by network RTT.

        Args:
            known_bad_key: The key that failed — wait until something different
                           appears in the page source.
            num_threads:   Number of parallel request threads (default 5).
        Returns:
            The new API key string the moment it is detected.
        """
        self.log(
            f"👁️  PHASE 3 — Multi-threaded key monitor "
            f"({num_threads} parallel threads, zero sleep)...",
            "WAIT",
        )

        found_event = threading.Event()
        result_q    = _queue.Queue()
        poll_count  = [0]           # shared counter — GIL makes int ops safe
        count_lock  = threading.Lock()

        def _poller():
            while not found_event.is_set():
                try:
                    key = self.fetch_latest_api_key(silent=True)
                    with count_lock:
                        poll_count[0] += 1
                        n = poll_count[0]
                    if key and key != known_bad_key:
                        result_q.put(key)
                        found_event.set()
                        return
                    # Heartbeat every 50 polls across all threads
                    if n % 50 == 0:
                        self.log(
                            f"   Watching... {n} polls fired, key unchanged.",
                            "WAIT",
                        )
                except Exception:
                    pass  # network hiccup — loop immediately

        threads = [
            threading.Thread(target=_poller, daemon=True, name=f"key-poll-{i}")
            for i in range(num_threads)
        ]
        for t in threads:
            t.start()

        found_event.wait()          # blocks main thread — zero busy-wait
        new_key = result_q.get()
        self.log(
            f"🔥 Key changed after {poll_count[0]} total polls! "
            f"New key: {new_key[:20]}...",
            "OK",
        )
        return new_key

    def update_config_api_key(self, new_key):
        """Update the UMAI_API_KEY in config.py file."""
        try:
            config_path = Path(__file__).with_name("config.py")
            with config_path.open("r", encoding="utf-8") as f:
                config_content = f.read()

            updated, count = re.subn(
                r"(?m)^UMAI_API_KEY\s*=.*$",
                f'UMAI_API_KEY = "{new_key}"',
                config_content,
                count=1,
            )
            if count == 0:
                self.log("Could not find UMAI_API_KEY line in config.py", "WARN")
                return False

            with config_path.open("w", encoding="utf-8") as f:
                f.write(updated)

            self.log(f"✅ Config updated with new API key", "OK")
            config.UMAI_API_KEY = new_key
            return True
        except Exception as e:
            self.log(f"Failed to update config: {e}", "WARN")
            return False

    # ── JS helpers ────────────────────────────────────────────

    def js(self, script, *args):
        """Execute JavaScript and return result."""
        return self.driver.execute_script(script, *args)

    def js_click(self, element, desc="element"):
        """Instant JS click - fastest possible click strategy."""
        try:
            self.js("arguments[0].scrollIntoView({block:'center'});", element)
            self.js("""
                var el = arguments[0];
                el.dispatchEvent(new MouseEvent('mousedown', {bubbles:true,cancelable:true}));
                el.dispatchEvent(new MouseEvent('mouseup',   {bubbles:true,cancelable:true}));
                el.dispatchEvent(new MouseEvent('click',     {bubbles:true,cancelable:true}));
            """, element)
            self.log(f"Clicked: {desc}", "CLICK")
            return True
        except Exception:
            pass
        try:
            element.click()
            self.log(f"Direct-clicked: {desc}", "CLICK")
            return True
        except Exception:
            pass
        self.log(f"Click failed: {desc}", "ERR")
        return False

    def js_fill(self, element, value):
        """Instantly fill a text field via JS - no char-by-char delay."""
        self.js("""
            var el = arguments[0];
            var val = arguments[1];
            el.focus();
            var nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            nativeSetter.call(el, val);
            el.dispatchEvent(new Event('input',  {bubbles:true}));
            el.dispatchEvent(new Event('change', {bubbles:true}));
            el.blur();
        """, element, value)

    # ── Browser Setup ─────────────────────────────────────────

    def setup_browser(self):
        self.log("Setting up browser...")
        options = ChromeOptions()
        if config.HEADLESS:
            options.add_argument("--headless=new")
        options.add_argument("--window-size=1280,900")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--lang=en-US")
        # Anti-throttle flags
        options.add_argument("--disable-backgrounding-occluded-windows")
        options.add_argument("--disable-renderer-backgrounding")
        options.add_argument("--disable-background-timer-throttling")
        options.add_argument("--disable-hang-monitor")
        options.add_argument("--disable-features=CalculateNativeWinOcclusion")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)

        self.driver = webdriver.Chrome(options=options)
        self.driver.implicitly_wait(2)

        # Hide webdriver
        self.driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
            "source": "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"
        })
        # Always-visible override
        self.driver.execute_cdp_cmd("Emulation.setFocusEmulationEnabled", {"enabled": True})
        self.driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
            "source": """
                Object.defineProperty(document,'visibilityState',{value:'visible',writable:false});
                Object.defineProperty(document,'hidden',{value:false,writable:false});
                document.addEventListener('visibilitychange',function(e){e.stopImmediatePropagation();},true);
            """
        })
        self.log("Browser ready.", "OK")

    def navigate(self):
        self.log(f"Opening: {config.GATEWAY_URL}")
        self.driver.get(config.GATEWAY_URL)
        # Wait for page to be interactive
        self.wait_until(
            lambda: self.driver.execute_script("return document.readyState") == "complete",
            timeout=15, desc="page load"
        )

    # ── Phase 0: Cloudflare ───────────────────────────────────

    def is_cloudflare_waiting_room(self):
        try:
            src = self.driver.page_source
            title = self.driver.title or ""
            return any([
                "Waiting Room" in title,
                "Waiting Room" in src,
                "cloudflare-logo" in src,
                "waitTime" in src,
                "Anda kini dalam talian" in src,
            ])
        except Exception:
            return False

    def wait_through_cloudflare_queue(self):
        if not self.is_cloudflare_waiting_room():
            return True
        self.log("🛡️  CLOUDFLARE WAITING ROOM - waiting in queue...", "WAIT")
        start = time.time()
        while self.is_cloudflare_waiting_room():
            elapsed = int(time.time() - start)
            self.log(f"In queue: {elapsed}s", "WAIT")
            time.sleep(10)
        self.log("Passed Cloudflare queue!", "OK")
        time.sleep(2)
        return True

    # ── Phase 1: API Key Swap ─────────────────────────────────

    def swap_api_key(self):
        self.log("🔑 Waiting for 'Make a reservation' button...")

        # Wait for button to appear (up to 20s)
        found = self.wait_until(lambda: any(
            "Make a reservation" in (b.text or "")
            for b in self.driver.find_elements(By.TAG_NAME, "button")
        ), timeout=20, desc="Make a reservation button")

        if not found:
            self.log("Button not found!", "ERR")
            return False

        result = self.js("""
            var NEW_KEY = arguments[0];
            var btn = Array.from(document.querySelectorAll('button'))
                .find(b => b.innerText.includes('Make a reservation'));
            if (!btn) return 'NOT_FOUND';
            var newBtn = btn.cloneNode(false);
            btn.parentNode.replaceChild(newBtn, btn);
            newBtn.style.border = '2px solid #00ff00';
            (newBtn.querySelector('span') || newBtn).innerText = '✅ Make a reservation';
            newBtn.addEventListener('click', function(e) {
                e.preventDefault(); 
                e.stopPropagation();
                console.log('Button clicked, NEW_KEY:', NEW_KEY);
                console.log('window.umaiWidget:', window.umaiWidget);
                if (window.umaiWidget && typeof window.umaiWidget.openWidget === 'function') {
                    window.umaiWidget.apiKey = NEW_KEY;
                    window.umaiWidget.openWidget();
                } else {
                    window.location.href = 'https://reservation.umai.io/en/widget/' + NEW_KEY + '?widgetType=reservation';
                }
            });
            return 'HIJACKED';
        """, config.UMAI_API_KEY)

        if result == "HIJACKED":
            self.log("✅ API key swap armed.", "OK")
            return True
        self.log(f"Swap failed: {result}", "ERR")
        return False

    # ── Phase 2: Click Make a Reservation ────────────────────

    def click_make_reservation(self):
        self.log("Clicking 'Make a reservation'...")
        buttons = self.driver.find_elements(By.TAG_NAME, "button")
        for btn in buttons:
            try:
                if "Make a reservation" in btn.text:
                    self.js_click(btn, "Make a reservation")
                    return True
            except StaleElementReferenceException:
                continue
        self.log("Button not found", "ERR")
        return False

    # ── Phase 3a: Wait for Widget ─────────────────────────────

    def wait_for_widget(self):
        self.log("Waiting for booking widget...")
        found = self.wait_until(lambda: bool(
            self.driver.find_elements(By.CSS_SELECTOR,
                ".ReactModal__Content, .um-widget--modal, #widget-modal, "
                ".ReactModalPortal .ReactModal__Content"
            )
        ), timeout=7, poll=0.2, desc="widget modal")
        if found:
            self.log("Widget ready!", "OK")
            return True
        self.log("Widget did not load", "ERR")
        return False

    def is_rembayung_page_opened(self):
        """Return True when the Rembayung widget page is visibly loaded."""
        try:
            if "reservation.umai.io/en/widget" not in (self.driver.current_url or ""):
                return False

            header = self.driver.find_elements(By.CSS_SELECTOR, "header.ums-header")
            if not header:
                return False

            title = self.driver.find_elements(By.CSS_SELECTOR, "h1.ums-header__venue-name-title")
            if title:
                text = title[0].text.strip().lower()
                if text == "rembayung":
                    return True

            page_text = (self.driver.page_source or "").lower()
            return "ums-header__venue-name-title" in page_text and "rembayung" in page_text
        except Exception:
            return False

    def wait_for_rembayung_page(self, timeout=20):
        """Wait for Rembayung to appear; fail fast once the page settles without it.

        Fast-fail triggers (in priority order):
          1. Explicit 'not valid widget api key' error text → fail immediately.
          2. Widget/header content visible >1.5s but no Rembayung → fail fast.
          3. NOTHING at all appeared within NO_CONTENT_TIMEOUT seconds → fail fast.
             (handles the silent-fail case where a bad key causes zero DOM changes)
        Absolute fallback: timeout (default 20s).
        """
        NO_CONTENT_TIMEOUT = 6  # seconds; if widget never even starts loading, give up

        self.log("Waiting for Rembayung page to open...")
        deadline = time.time() + timeout
        widget_appeared_at = None
        start = time.time()

        while time.time() < deadline:
            # ── 1. Success ────────────────────────────────────
            if self.is_rembayung_page_opened():
                self.log("✅ Rembayung page opened.", "OK")
                return True

            try:
                src = self.driver.page_source

                # ── 2. Explicit error text ────────────────────
                if "not valid widget api key" in src.lower():
                    self.log("Invalid API key error — failing fast.", "WARN")
                    return False

                # ── 3. Widget settled without Rembayung ───────
                content_els = self.driver.find_elements(
                    By.CSS_SELECTOR,
                    ".ReactModal__Content, .um-widget--modal, "
                    "header.ums-header, .ums-header"
                )
                if content_els:
                    if widget_appeared_at is None:
                        widget_appeared_at = time.time()
                    elif time.time() - widget_appeared_at > 1.5:
                        self.log("Widget settled, no Rembayung — failing fast.", "WARN")
                        return False
                else:
                    widget_appeared_at = None
                    # ── 4. Nothing at all appeared yet ────────
                    if time.time() - start > NO_CONTENT_TIMEOUT:
                        self.log(
                            f"Nothing loaded after {NO_CONTENT_TIMEOUT}s — failing fast.",
                            "WARN",
                        )
                        return False

            except Exception:
                pass

            time.sleep(0.1)

        self.log("Timed out waiting for: Rembayung page", "WARN")
        self.log("Rembayung page did not open.", "ERR")
        return False

    def _restart_with_key(self, new_key):
        """Save key, restart the browser, navigate, and arm the swap."""
        self.update_config_api_key(new_key)
        self.log("♻️  Restarting browser with new key...", "INFO")
        if self.driver:
            try:
                self.driver.quit()
            except Exception:
                pass
            finally:
                self.driver = None
        self.setup_browser()
        self.navigate()
        self.wait_through_cloudflare_queue()
        return self.swap_api_key()

    # ── Phase 3c: Date Selection ──────────────────────────────

    def select_date(self):
        self.log("Selecting date...")

        for target_date in config.TARGET_DATES:
            dt = datetime.strptime(target_date, "%Y-%m-%d")
            day, month_name, year = dt.day, dt.strftime("%B"), dt.year
            aria_suffix = f"{month_name} {year}"

            # Open calendar - retry up to 3 times, wait up to 10s total
            calendar_ready = False
            for open_attempt in range(3):
                self.js("""
                    var btn = document.querySelector('#um-reservation-date-picker, .um-filters__date-button');
                    if (btn) {
                        btn.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,cancelable:true}));
                        btn.dispatchEvent(new MouseEvent('mouseup',  {bubbles:true,cancelable:true}));
                        btn.dispatchEvent(new MouseEvent('click',    {bubbles:true,cancelable:true}));
                    }
                """)
                calendar_ready = self.wait_until(
                    lambda: (self.js("return document.querySelectorAll('button.day-content').length;") or 0) > 0,
                    timeout=10, poll=0.2, desc="calendar render"
                )
                if calendar_ready:
                    break
                self.log(f"Calendar not open (attempt {open_attempt+1}/3) - retrying...", "WARN")

            if not calendar_ready:
                self.log(f"Calendar never loaded for {target_date}", "WARN")
                continue
            self.log("Calendar loaded", "OK")

            # Navigate to correct month
            for _ in range(12):
                visible = self.js("""
                    var labels = document.querySelectorAll('.rdp-caption_label');
                    for (var l of labels) {
                        if (l.textContent.includes(arguments[0]) && l.textContent.includes(arguments[1]))
                            return true;
                    }
                    return false;
                """, month_name, str(year))
                if visible:
                    break
                clicked = self.js("""
                    var btn = document.querySelector('button[name="next-month"], .rdp-nav_button_next');
                    if (btn) { btn.dispatchEvent(new MouseEvent('click',{bubbles:true})); return true; }
                    return false;
                """)
                if not clicked:
                    break
                time.sleep(0.2)

            # Click the date (retry 3x for stale DOM)
            result = None
            for _ in range(3):
                result = self.js("""
                    var day = arguments[0], suffix = arguments[1];
                    var btns = document.querySelectorAll('button.day-content');
                    for (var b of btns) {
                        var label = b.getAttribute('aria-label') || '';
                        if (b.textContent.trim() === String(day) && label.includes(suffix)
                                && !b.className.includes('closed') && !b.disabled) {
                            b.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,cancelable:true}));
                            b.dispatchEvent(new MouseEvent('mouseup',  {bubbles:true,cancelable:true}));
                            b.dispatchEvent(new MouseEvent('click',    {bubbles:true,cancelable:true}));
                            return 'SELECTED:' + label;
                        }
                    }
                    return 'NOT_FOUND';
                """, day, aria_suffix)
                if result and result.startswith("SELECTED:"):
                    break
                time.sleep(0.2)

            if result and result.startswith("SELECTED:"):
                self.log(f"Selected date: {target_date}", "OK")
                # Wait for time slots to appear
                self.wait_until(
                    lambda: len(self.driver.find_elements(By.CSS_SELECTOR,
                        "button.um-timeslot__button, [class*='um-timeslot'] button")) > 0,
                    timeout=4, poll=0.2, desc="time slots after date select"
                )
                return target_date

            self.log(f"Could not select {target_date}", "WARN")

        self.log("No target date selected", "ERR")
        return None

    # ── Phase 3d: Time Slot ───────────────────────────────────

    def _scan_available_slots(self):
        """Get available (non-disabled) time slot buttons."""
        buttons = self.driver.find_elements(By.CSS_SELECTOR,
            "button.um-timeslot__button, [class*='um-timeslot'] button"
        )
        slots = []
        for btn in buttons:
            try:
                if btn.get_attribute("disabled") is not None:
                    continue
                if "disabled" in (btn.get_attribute("class") or "").lower():
                    continue
                spans = btn.find_elements(By.CSS_SELECTOR, ".um-timeslot__time, span")
                text = next((s.text.strip() for s in spans if s.text.strip()), btn.text.strip())
                if text:
                    slots.append((text, btn))
            except StaleElementReferenceException:
                continue
        return slots

    def _match_preferred_slot(self, slots):
        for preferred in config.PREFERRED_TIMES:
            if preferred in self.failed_times:
                continue
            pclean = preferred.lower().replace(" ", "")
            for text, el in slots:
                if pclean in text.lower().replace(" ", "") or preferred.lower() in text.lower():
                    return (text, el)
        return None

    def _refresh_date(self):
        """Re-click the selected date to refresh time slots from server."""
        refreshed = self.js(
            "var sel = document.querySelector("
            "'button.day-content--selected, button.day-content[aria-pressed=\\'true\\'], button.day-content.rdp-day_selected');"
            "if (sel) { sel.dispatchEvent(new MouseEvent('click',{bubbles:true})); return 'OK'; }"
            "return 'NOT_FOUND';"
        )
        if refreshed == "NOT_FOUND":
            for target_date in config.TARGET_DATES:
                dt = datetime.strptime(target_date, "%Y-%m-%d")
                self.js(
                    "var day = arguments[0], suffix = arguments[1];"
                    "var btns = document.querySelectorAll('button.day-content');"
                    "for (var b of btns) {"
                    "  if (b.textContent.trim() === String(day) && (b.getAttribute('aria-label')||'').includes(suffix)) {"
                    "    b.dispatchEvent(new MouseEvent('click',{bubbles:true})); break;"
                    "  }"
                    "}",
                    dt.day, "{} {}".format(dt.strftime("%B"), dt.year)
                )

    def _format_slot_snapshot(self, slots):
        return [text for text, _ in slots]

    def _log_slot_changes(self, slots):
        current = self._format_slot_snapshot(slots)
        if current != self.last_seen_slots:
            if current:
                self.log("Available slots changed: {}".format(", ".join(current)), "INFO")
            else:
                self.log("Available slots changed: none visible", "INFO")
            if getattr(config, "TELEGRAM_NOTIFY_ON_SLOT_CHANGE", False):
                selected_date = self.current_selected_date or "unknown"
                pax = self.current_selected_pax or "unknown"
                self.send_telegram_message(
                    "Slot update: visible reservation slots changed",
                    [
                        f"Date: {selected_date}",
                        f"Pax: {pax}",
                        "Visible slots: {}".format(", ".join(current) if current else "none"),
                    ],
                )
            self.last_seen_slots = current

    def _handle_matching_slot(self, selected_date, pax, matched_text, slots):
        cooldown = max(0, int(getattr(config, "ALERT_COOLDOWN_SECONDS", 900)))
        slot_key = f"{selected_date}|{pax}|{matched_text}"
        now = time.time()
        last_sent = self.alerted_slots.get(slot_key, 0)
        if now - last_sent < cooldown:
            self.log(f"Match still available, cooldown active for {matched_text}", "INFO")
            return False

        self.alerted_slots[slot_key] = now
        slot_names = self._format_slot_snapshot(slots)
        title = "Slot alert: preferred reservation time is available"
        lines = [
            f"Date: {selected_date}",
            f"Time: {matched_text}",
            f"Pax: {pax or 'unknown'}",
            "Visible slots: {}".format(", ".join(slot_names) if slot_names else "none"),
        ]
        if getattr(config, "ALERT_ON_MATCH", True):
            self.alert(title, lines)
        if getattr(config, "MONITOR_ONLY", False):
            self.log("Monitor-only mode active. Continuing to watch for more slots.", "OK")
            return True
        return False

    def select_time(self, selected_date, pax):
        """Monitor slots until a preferred time appears."""
        self.current_selected_date = selected_date
        self.current_selected_pax = pax
        self.log("Monitoring time slots for: {}".format(config.PREFERRED_TIMES))
        self.log("Poll: 1s | Refresh: 5s", "INFO")

        poll_count = 0
        last_refresh = time.time()
        POLL = 1
        REFRESH = 5

        while True:
            poll_count += 1
            slots = self._scan_available_slots()
            self._log_slot_changes(slots)

            if poll_count == 1:
                for t, _ in slots:
                    self.log(f"  Available: {t}", "INFO")

            match = self._match_preferred_slot(slots)
            if match:
                text, el = match
                self._handle_matching_slot(selected_date, pax, text, slots)
                if getattr(config, "MONITOR_ONLY", False):
                    time.sleep(1)
                    continue
                self.js_click(el, f"time: {text}")
                # Wait briefly for any dialog/confirmation to appear
                time.sleep(0.5)
                self.log(f"🎉 Selected time: {text}", "OK")
                return text

            self.log(f"Waiting... poll #{poll_count}", "WAIT")

            if time.time() - last_refresh >= REFRESH:
                self.log("🔄 Refreshing slots...", "INFO")
                self._refresh_date()
                last_refresh = time.time()
                time.sleep(0.5)
            else:
                time.sleep(POLL)

    # ── Turntime dialog ───────────────────────────────────────

    def handle_turntime_dialog(self):
        self.log("Checking turntime dialog...")
        # Give it up to 2s to appear
        appeared = self.wait_until(lambda: bool(
            self.driver.find_elements(By.CSS_SELECTOR,
                ".um-dialog.um-short-turntime, .um-short-turntime, [class*='short-turntime']")
        ), timeout=2, poll=0.2, desc="turntime dialog")

        if not appeared:
            self.log("No turntime dialog", "INFO")
            return True

        self.log("⏱️  Turntime dialog - confirming...", "OK")
        confirm = self.driver.find_elements(By.CSS_SELECTOR,
            ".um-dialog__button--confirm, [class*='dialog__button--confirm']"
        )
        if confirm:
            text = confirm[0].text.strip()
            self.js_click(confirm[0], f"confirm: {text}")
            time.sleep(1)
            self.log(f"Confirmed: {text}", "OK")
            return True
        return False

    # ── Location popover ──────────────────────────────────────

    def select_location(self):
        self.log("Checking location popover...")
        appeared = self.wait_until(lambda: bool(
            self.driver.find_elements(By.CSS_SELECTOR,
                "nav.um-location-popover, [class*='location-popover']")
        ), timeout=2, poll=0.2, desc="location popover")

        if not appeared:
            self.log("No location popover", "INFO")
            return True

        preferred = getattr(config, "PREFERRED_LOCATION", "Indoor")
        btns = self.driver.find_elements(By.CSS_SELECTOR,
            ".um-location-popover__button, [class*='location-popover'] button"
        )
        for btn in btns:
            try:
                if preferred.lower() in btn.text.strip().lower():
                    self.js_click(btn, f"location: {btn.text.strip()}")
                    time.sleep(0.5)
                    self.log(f"Selected: {btn.text.strip()}", "OK")
                    return True
            except StaleElementReferenceException:
                continue
        if btns:
            self.js_click(btns[0], "location: first option")
            time.sleep(0.5)
        return True

    # ── Phase 4: Fill Contact Form ────────────────────────────

    def fill_contact_form(self):
        """Instantly fill the contact form using JS - skips fields that already have content."""
        self.log("Filling contact form...")
        # Wait for website to auto-populate (2s)
        self.log("Waiting for auto-populate...", "INFO")
        time.sleep(2)

        filled = 0

        def fill_if_empty(field_id, value):
            nonlocal filled
            els = self.driver.find_elements(By.ID, field_id)
            if not els:
                self.log(f"#{field_id} not found", "WARN")
                return
            current = (els[0].get_attribute("value") or "").strip()
            if current:
                self.log(f"#{field_id} already has content - skipping", "INFO")
                filled += 1
                return
            self.js_fill(els[0], value)
            self.log(f"Filled #{field_id} → {value}", "OK")
            filled += 1

        fill_if_empty("um-field--first-name", self.user["first_name"])
        fill_if_empty("um-field--last-name",  self.user["last_name"])
        fill_if_empty("um-field--email",       self.user["email"])

        # Wait for email validation (website makes API call after email)
        time.sleep(1.5)
        self.log("Email validation wait done", "INFO")

        # Phone
        phone = self.user["phone_number"]
        phone_el = self.driver.find_elements(By.ID, "um-field--phone-number")
        if not phone_el:
            phone_el = self.driver.find_elements(By.CSS_SELECTOR,
                "input[name='phone'], input.PhoneInputInput"
            )
        if phone_el:
            current = (phone_el[0].get_attribute("value") or "").strip()
            digits = ''.join(filter(str.isdigit, current))
            # Only skip if there are 6+ digits - country code like '+60' only has 2 digits
            if len(digits) >= 6:
                self.log(f"Phone already has content ('{current}') - skipping", "INFO")
                filled += 1
            else:
                self.js_fill(phone_el[0], phone)
                self.log(f"Filled phone → {phone}", "OK")
                filled += 1

        self.log(f"Form filled ({filled} fields)", "INFO")
        return filled > 0

    # ── Error checks ──────────────────────────────────────────

    def check_invalid_api_key_error(self):
        """Check if page shows 'Not valid widget api key' error."""
        try:
            src = self.driver.page_source.lower()
            if "not valid widget api key" in src or "invalid" in src and "api key" in src:
                self.log("⛔ Invalid API key error detected!", "ERR")
                return True
        except Exception:
            pass
        return False

    def check_time_exceeded_error(self):
        try:
            src = self.driver.page_source.lower()
            phrases = [
                "time chosen has already exceeded", "exceeded the set limit", "select another time",
                "masa yang dipilih telah melebihi", "sila pilih masa lain",
                "tempo escolhido já excedeu", "selecione outro horário",
            ]
            if any(p in src for p in phrases):
                self.log("⏰ Time exceeded error!", "ERR")
                return True
        except Exception:
            pass
        return False

    def check_security_error(self):
        try:
            if "security check failed" in self.driver.page_source.lower():
                self.log("⛔ Security check failed!", "ERR")
                return True
        except Exception:
            pass
        return False

    # ── Main Flow ─────────────────────────────────────────────

    def run(self):
        self.log("=" * 55)
        self.log("⚡ REMBAYUNG BOT - ULTRA FAST EDITION")
        self.log(f"   Dates: {config.TARGET_DATES}")
        self.log(f"   Times: {config.PREFERRED_TIMES}")
        self.log(f"   Pax:   {config.PAX_PREFERENCES}")
        self.log("=" * 55)

        try:
            self.setup_browser()
            self.navigate()
            self.wait_through_cloudflare_queue()

            if getattr(config, "MONITOR_ONLY", False):
                self.send_telegram_message(
                    "Monitor started: Rembayung slot watcher is online",
                    [
                        f"Dates: {', '.join(config.TARGET_DATES)}",
                        f"Times: {', '.join(config.PREFERRED_TIMES)}",
                        f"Pax: {', '.join(str(p) for p in config.PAX_PREFERENCES)}",
                        f"User: {self.user_label}",
                    ],
                )

            # ── PHASE 1: Try the key already in config ────────
            self.log("=== PHASE 1: Trying config API key ===", "INFO")
            if not self.swap_api_key():
                self.log("Could not arm swap — proceeding to Phase 2.", "WARN")
            else:
                self.click_make_reservation()
                if self.wait_for_rembayung_page(timeout=20):
                    self.log("✅ PHASE 1 SUCCESS — Rembayung page open!", "OK")
                    if getattr(config, "MONITOR_ONLY", False):
                        self.log("Monitor-only mode. Keeping browser open.", "OK")
                        while True:
                            time.sleep(1)
                    return
                self.log("Phase 1 failed — page did not open.", "WARN")

            # ── PHASE 2: Immediately fetch latest key from source
            self.log("=== PHASE 2: Fetching latest key from source ===", "INFO")
            phase2_key = self.fetch_latest_api_key()
            if phase2_key and phase2_key != config.UMAI_API_KEY:
                self.log(f"Phase 2 found a different key — trying it...", "INFO")
                if self._restart_with_key(phase2_key):
                    self.click_make_reservation()
                    if self.wait_for_rembayung_page(timeout=20):
                        self.log("✅ PHASE 2 SUCCESS — Rembayung page open!", "OK")
                        if getattr(config, "MONITOR_ONLY", False):
                            self.log("Monitor-only mode. Keeping browser open.", "OK")
                            while True:
                                time.sleep(1)
                        return
                    self.log("Phase 2 key also failed.", "WARN")
                else:
                    self.log("Phase 2 swap arm failed.", "WARN")
            elif phase2_key:
                self.log(
                    "Phase 2: source key same as config key — already failed.",
                    "WARN",
                )
            else:
                self.log("Phase 2: could not read a key from source.", "WARN")

            # ── PHASE 3: Hot-monitor source until key changes ──
            self.log("=== PHASE 3: Watching source for key rotation ===", "WARN")
            # The 'bad' key is whichever was last tried (phase2 key if found, else config)
            bad_key = phase2_key or config.UMAI_API_KEY
            new_key = self.monitor_for_key_change(bad_key)

            # New key arrived — go immediately
            self.log(f"🚀 Key rotated! Launching with new key...", "OK")
            if self._restart_with_key(new_key):
                self.click_make_reservation()
                if self.wait_for_rembayung_page(timeout=20):
                    self.log("✅ PHASE 3 SUCCESS — Rembayung page open!", "OK")
                    if getattr(config, "MONITOR_ONLY", False):
                        self.log("Monitor-only mode. Keeping browser open.", "OK")
                        while True:
                            time.sleep(1)
                    return
                # If even the brand-new key fails, loop Phase 3 again
                self.log(
                    "New key also failed — re-entering Phase 3 monitor.", "WARN"
                )
                # Tail-recurse by jumping back into Phase 3 with the new bad key
                while True:
                    next_key = self.monitor_for_key_change(new_key)
                    self.log(f"🚀 Another rotation detected — retrying...", "OK")
                    if self._restart_with_key(next_key):
                        self.click_make_reservation()
                        if self.wait_for_rembayung_page(timeout=20):
                            self.log("✅ SUCCESS after re-monitor!", "OK")
                            if getattr(config, "MONITOR_ONLY", False):
                                self.log("Monitor-only mode. Keeping browser open.", "OK")
                                while True:
                                    time.sleep(1)
                            return
                    new_key = next_key  # slide the window forward
            else:
                self.log("Browser restart failed after Phase 3.", "ERR")

        except KeyboardInterrupt:
            self.log("Stopped by user.", "INFO")
        except Exception as e:
            self.log(f"Unexpected error: {e}", "ERR")
            import traceback
            traceback.print_exc()
        finally:
            if self.driver:
                try:
                    self.driver.quit()
                except Exception:
                    pass


if __name__ == "__main__":
    bot = RembayungBot(config.USERS[0])
    bot.run()
