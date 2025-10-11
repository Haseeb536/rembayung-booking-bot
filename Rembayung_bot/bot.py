"""
Rembayung Reservation Bot - ULTRA FAST Edition
===============================================
Maximum speed: JS-based interactions, instant form filling, smart waits.
No human simulation delays - every action fires as fast as the browser allows.
"""

import json
import time
import urllib.request
from datetime import datetime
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

    # ── Phase 3b: Pax Selection ───────────────────────────────

    def select_pax(self):
        self.log("Selecting pax...")
        time.sleep(0.3)

        for pax in config.PAX_PREFERENCES:
            self.log(f"Trying pax: {pax}...")

            # Try <select> first
            selects = self.driver.find_elements(By.CSS_SELECTOR,
                "[class*='guest'] select, select[class*='pax'], .um-content select"
            )
            for sel in selects:
                try:
                    from selenium.webdriver.support.ui import Select
                    sel_obj = Select(sel)
                    for opt in sel_obj.options:
                        if str(pax) == (opt.get_attribute("value") or "") or opt.text.strip().startswith(str(pax)):
                            sel_obj.select_by_value(opt.get_attribute("value"))
                            self.log(f"Selected {pax} pax via <select>", "OK")
                            time.sleep(0.2)
                            return pax
                except Exception:
                    continue

            # React-select dropdown: open via JS mousedown on the control
            opened = False
            for attempt in range(3):
                self.js("""
                    var controls = document.querySelectorAll('[class*="control"]');
                    for (var i = 0; i < controls.length; i++) {
                        var t = controls[i].textContent.toLowerCase();
                        if (t.includes('people') || t.includes('guest') || t.includes('pax')) {
                            controls[i].dispatchEvent(new MouseEvent('mousedown', {bubbles:true,cancelable:true}));
                            break;
                        }
                    }
                """)
                time.sleep(0.4)

                # Check if dropdown options appeared
                opts = self.driver.find_elements(By.CSS_SELECTOR,
                    "[role='option'], [class*='option'], [class*='menu'] [class*='option']"
                )
                valid = [o for o in opts if
                    (o.text.strip() and
                     ('people' in o.text.lower() or 'guest' in o.text.lower() or (o.text.strip() and o.text.strip()[0].isdigit())))
                ]
                if valid:
                    opened = True
                    break

            if not opened:
                self.log(f"Pax dropdown not opened for pax={pax}", "WARN")
                continue

            # Click the matching option
            for opt in valid:
                try:
                    t = opt.text.strip()
                    if t.startswith(str(pax)) and (len(t) == len(str(pax)) or t[len(str(pax))] == ' '):
                        self.js_click(opt, f"pax: {t}")
                        time.sleep(0.2)
                        self.log(f"Selected {pax} pax", "OK")
                        return pax
                except StaleElementReferenceException:
                    continue

            # Dismiss and try next
            self.js("document.body.dispatchEvent(new MouseEvent('mousedown',{bubbles:true}));")
            time.sleep(0.2)

        self.log("Could not select pax", "WARN")
        return None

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

    # ── Phase 5: Proceed to Payment ───────────────────────────

    def click_proceed_to_payment(self):
        self.log("Ticking terms checkbox...")

        # Tick checkbox
        checkbox = self.driver.find_elements(By.ID, "um-field-checkbox")
        if not checkbox:
            checkbox = self.driver.find_elements(By.CSS_SELECTOR,
                ".um-terms-checkbox, input[name='terms'], .um-form-checkbox__input"
            )
        if checkbox:
            if not checkbox[0].is_selected():
                self.js_click(checkbox[0], "terms checkbox")
                time.sleep(0.3)
                self.log("Checkbox ticked", "OK")
        else:
            self.log("No checkbox found", "WARN")

        # Click proceed button
        self.log("Clicking proceed to payment...")
        proceed = self.driver.find_elements(By.ID, "ums-proceed-to-add-payment-details-button")
        if not proceed:
            proceed = self.driver.find_elements(By.CSS_SELECTOR, ".ums-footer__button, button[type='submit']")
        if not proceed:
            for btn in self.driver.find_elements(By.TAG_NAME, "button"):
                try:
                    if "proceed" in btn.text.lower() or "payment" in btn.text.lower():
                        proceed = [btn]
                        break
                except StaleElementReferenceException:
                    continue

        if proceed:
            self.js_click(proceed[0], "Proceed to payment")
            time.sleep(2)
            self.log("Clicked proceed!", "OK")
            return True

        self.log("Proceed button not found", "ERR")
        return False

    # ── Error checks ──────────────────────────────────────────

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

    # ── Payment ───────────────────────────────────────────────

    def handle_payment(self):
        self.log("Waiting for payment page...")
        card_btn = None
        for _ in range(60):
            card_btn = self._find_card_button()
            if card_btn:
                break
            for iframe in self.driver.find_elements(By.TAG_NAME, "iframe"):
                try:
                    self.driver.switch_to.frame(iframe)
                    card_btn = self._find_card_button()
                    if card_btn:
                        break
                    self.driver.switch_to.default_content()
                except Exception:
                    try:
                        self.driver.switch_to.default_content()
                    except Exception:
                        pass
            if card_btn:
                break
            time.sleep(1)

        if card_btn:
            self.js_click(card_btn, "Card payment")
            time.sleep(1)
            self.log("Card payment selected!", "OK")
        else:
            try:
                self.driver.switch_to.default_content()
            except Exception:
                pass
            self.log("Card button not found - check payment page", "WARN")

        self.log("=" * 55)
        self.log("💳  PAYMENT PAGE - enter card details manually!", "OK")
        self.log("=" * 55)
        print("\a")

    def _find_card_button(self):
        btns = self.driver.find_elements(By.CSS_SELECTOR, "[data-value='card']")
        if btns:
            return btns[0]
        for btn in self.driver.find_elements(By.CSS_SELECTOR,
                ".p-AccordionButton, [class*='AccordionButton']"):
            try:
                if "card" in btn.text.lower():
                    return btn
            except StaleElementReferenceException:
                continue
        return None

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

            if not self.swap_api_key():
                self.log("API key swap failed - exiting.", "ERR")
                return

            max_retries = 10
            selected_time = None

            for attempt in range(1, max_retries + 1):
                self.log(f"=== Attempt {attempt}/{max_retries} ===", "INFO")

                # Click Make a reservation + wait for widget
                widget_loaded = False
                for click_try in range(3):
                    if click_try > 0:
                        self.log(f"Widget retry {click_try + 1}/3...", "WARN")
                    if not self.click_make_reservation():
                        self.log("Could not click button - exiting.", "ERR")
                        return
                    if self.wait_for_widget():
                        widget_loaded = True
                        break

                if not widget_loaded:
                    self.log("Widget failed after 3 clicks - exiting.", "ERR")
                    return

                # Pax → Date → Time
                pax = self.select_pax()
                if pax:
                    self.log(f"Pax: {pax}", "OK")

                selected_date = self.select_date()
                selected_time = self.select_time(selected_date, pax)

                if getattr(config, "MONITOR_ONLY", False):
                    if selected_time:
                        self.log("Matching slot found. Monitoring run complete.", "OK")
                    else:
                        self.log("Monitoring ended without a matching slot.", "WARN")
                    while True:
                        time.sleep(60)

                # Dialogs
                self.handle_turntime_dialog()
                self.select_location()

                # Fill form
                self.fill_contact_form()

                # Proceed to payment
                self.click_proceed_to_payment()
                time.sleep(1.5)

                # Error checks
                if self.check_time_exceeded_error():
                    if selected_time:
                        self.failed_times.add(selected_time)
                        self.log(f"Blacklisted: {selected_time}", "WARN")
                    self.log("Time exceeded - restarting...", "WARN")
                    self.driver.refresh()
                    time.sleep(3)
                    self.wait_through_cloudflare_queue()
                    self.swap_api_key()
                    continue

                if self.check_security_error():
                    self.log("Security error - restarting...", "WARN")
                    self.driver.refresh()
                    time.sleep(3)
                    self.wait_through_cloudflare_queue()
                    self.swap_api_key()
                    continue

                break  # Success

            # Payment
            time.sleep(2)
            self.handle_payment()

            self.log("✅ Done! Browser open for manual payment.", "OK")
            while True:
                time.sleep(60)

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
