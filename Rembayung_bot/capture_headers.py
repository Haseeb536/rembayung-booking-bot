"""
Header Capturer — kantan-damas gateway bypass + header capture.
================================================================
Reuses the just_bypass.py key-swap trick to bypass the Cloudflare
waiting room, then captures the real letsumai.com request headers
once the Rembayung widget is open.

Usage:
    python capture_headers.py
"""

import json
import time
from pathlib import Path
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.common.exceptions import StaleElementReferenceException
import config

OUTPUT_FILE = Path(__file__).parent / "captured_headers.json"

INTERCEPTOR_JS = r"""
window.__captured = [];
const _origFetch = window.fetch;
window.fetch = function(...args) {
    const [url, opts = {}] = args;
    if (String(url).includes('letsumai.com') || String(url).includes('umai')) {
        const hdrs = opts.headers || {};
        window.__captured.push({
            type:    'fetch',
            url:     String(url),
            method:  opts.method || 'GET',
            headers: hdrs instanceof Headers
                        ? Object.fromEntries(hdrs.entries())
                        : (typeof hdrs === 'object' ? Object.assign({}, hdrs) : {}),
            body:    opts.body ? String(opts.body).substring(0, 2000) : null,
            ts:      new Date().toISOString()
        });
    }
    return _origFetch.apply(this, args);
};
const _origOpen      = XMLHttpRequest.prototype.open;
const _origSend      = XMLHttpRequest.prototype.send;
const _origSetHeader = XMLHttpRequest.prototype.setRequestHeader;
XMLHttpRequest.prototype.open = function(m, u) {
    this.__url = u; this.__method = m; this.__hdrs = {};
    return _origOpen.apply(this, arguments);
};
XMLHttpRequest.prototype.setRequestHeader = function(k, v) {
    this.__hdrs[k] = v; return _origSetHeader.apply(this, arguments);
};
XMLHttpRequest.prototype.send = function(body) {
    if (this.__url && (String(this.__url).includes('letsumai.com') || String(this.__url).includes('umai'))) {
        window.__captured.push({
            type: 'xhr', url: this.__url, method: this.__method,
            headers: this.__hdrs,
            body: body ? String(body).substring(0, 2000) : null,
            ts: new Date().toISOString()
        });
    }
    return _origSend.apply(this, arguments);
};
console.log('[CAPTURER] Armed');
"""


def log(msg):
    print(f"  {msg}")


def setup_browser():
    options = ChromeOptions()
    options.add_argument("--window-size=1280,900")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--lang=en-US")
    options.add_argument("--disable-backgrounding-occluded-windows")
    options.add_argument("--disable-renderer-backgrounding")
    options.add_argument("--disable-background-timer-throttling")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)

    driver = webdriver.Chrome(options=options)
    driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
        "source": "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"
    })
    driver.execute_cdp_cmd("Emulation.setFocusEmulationEnabled", {"enabled": True})
    # Inject interceptor before every page load
    driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument",
                           {"source": INTERCEPTOR_JS})
    return driver


def wait_until(driver, fn, timeout=20, poll=0.2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(poll)
    return False


def do_key_swap(driver, api_key):
    """Same JS swap as just_bypass.py — hijacks the button to open Rembayung."""
    result = driver.execute_script("""
        var NEW_KEY = arguments[0];
        var btn = Array.from(document.querySelectorAll('button'))
            .find(b => b.innerText.includes('Make a reservation'));
        if (!btn) return 'NOT_FOUND';
        var newBtn = btn.cloneNode(false);
        btn.parentNode.replaceChild(newBtn, btn);
        newBtn.style.border = '2px solid #00ff00';
        newBtn.innerText = 'Make a reservation';
        newBtn.addEventListener('click', function(e) {
            e.preventDefault(); e.stopPropagation();
            if (window.umaiWidget && typeof window.umaiWidget.openWidget === 'function') {
                window.umaiWidget.apiKey = NEW_KEY;
                window.umaiWidget.openWidget();
            } else {
                window.location.href =
                    'https://reservation.umai.io/en/widget/' + NEW_KEY + '?widgetType=reservation';
            }
        });
        return 'HIJACKED';
    """, api_key)
    return result == "HIJACKED"


def click_make_reservation(driver):
    for btn in driver.find_elements(By.TAG_NAME, "button"):
        try:
            if "Make a reservation" in btn.text:
                driver.execute_script("""
                    var el = arguments[0];
                    el.dispatchEvent(new MouseEvent('mousedown', {bubbles:true}));
                    el.dispatchEvent(new MouseEvent('mouseup',   {bubbles:true}));
                    el.dispatchEvent(new MouseEvent('click',     {bubbles:true}));
                """, btn)
                return True
        except StaleElementReferenceException:
            continue
    return False


def main():
    print("=" * 60)
    print("HEADER CAPTURER (via kantan-damas bypass)")
    print(f"  Gateway : {config.GATEWAY_URL}")
    print(f"  API key : {config.UMAI_API_KEY[:20]}...")
    print(f"  Output  : {OUTPUT_FILE.name}")
    print("=" * 60)

    driver = setup_browser()
    try:
        # ── Step 1: Open gateway ──────────────────────────────
        print(f"\n[1] Opening gateway: {config.GATEWAY_URL}")
        driver.get(config.GATEWAY_URL)

        # Wait for page to load
        wait_until(driver,
                   lambda: driver.execute_script("return document.readyState") == "complete",
                   timeout=15)

        # Check for Cloudflare waiting room on kantan-damas too
        src = driver.page_source
        if "Waiting Room" in src or "Anda kini dalam talian" in src:
            log("⚠️  kantan-damas is also in waiting room — waiting for it to clear...")
            while "Waiting Room" in driver.page_source or "Anda kini dalam talian" in driver.page_source:
                time.sleep(5)
                log("  Still in queue...")
            log("✅  Left waiting room!")
            time.sleep(2)

        # ── Step 2: Arm key swap ──────────────────────────────
        print("\n[2] Waiting for 'Make a reservation' button...")
        found = wait_until(driver, lambda: any(
            "Make a reservation" in (b.text or "")
            for b in driver.find_elements(By.TAG_NAME, "button")
        ), timeout=20)

        if not found:
            log("❌  Button not found!"); return

        if do_key_swap(driver, config.UMAI_API_KEY):
            log("✅  API key swap armed")
        else:
            log("⚠️  Swap failed — trying anyway")

        # ── Step 3: Click & open Rembayung ───────────────────
        print("\n[3] Clicking 'Make a reservation'...")
        click_make_reservation(driver)

        # ── Step 4: Wait for widget to open ──────────────────
        print("\n[4] Waiting for widget (Rembayung or kantan) to open...")

        def widget_open():
            try:
                els = driver.find_elements(By.CSS_SELECTOR,
                                           "h1.ums-header__venue-name-title")
                return len(els) > 0
            except Exception:
                return False

        if wait_until(driver, widget_open, timeout=30):
            venue_name = driver.find_element(
                By.CSS_SELECTOR, "h1.ums-header__venue-name-title").text
            log(f"✅  Widget open: {venue_name}")
        else:
            log("⚠️  Widget didn't open — continuing anyway")

        time.sleep(2)

        # ── Step 5: Wait for user to manually attempt booking ─
        print("\n" + "=" * 60)
        print("ACTION REQUIRED — BOOK IN THE BROWSER:")
        print("  1. Select a date and time in the widget")
        print("  2. Enter guest info (any name, email, phone)")
        print("  3. Click Confirm / Book / Submit")
        print("  We will capture the exact /v2/reservations request.")
        print("  Press Ctrl+C to skip and save what we have so far.")
        print("=" * 60 + "\n")

        try:
            prev_count = len(driver.execute_script("return window.__captured || [];"))
            while True:
                captured = driver.execute_script("return window.__captured || [];")
                # Look for booking POST
                booking_reqs = [r for r in captured
                                if "reservations" in r.get("url", "")
                                and r.get("method", "").upper() == "POST"]
                if booking_reqs:
                    log(f"🎯  Booking POST captured! ({len(booking_reqs)} request(s))")
                    break
                if len(captured) > prev_count:
                    new = captured[prev_count:]
                    for r in new:
                        log(f"New: {r.get('method')} {r.get('url', '')[:70]}")
                    prev_count = len(captured)
                time.sleep(0.5)
        except KeyboardInterrupt:
            log("Skipped — saving what we have")

        # ── Step 6: Save & print ──────────────────────────────
        captured = driver.execute_script("return window.__captured || [];")
        OUTPUT_FILE.write_text(json.dumps(captured, indent=2))

        print(f"\n[6] Captured {len(captured)} total request(s)")
        print("\n" + "=" * 60)
        print("ALL CAPTURED REQUESTS")
        print("=" * 60)

        booking_reqs = []
        for i, req in enumerate(captured):
            url = req.get("url", "")
            method = req.get("method", "?")
            is_booking = "reservations" in url and method.upper() == "POST"
            marker = " ← 🎯 BOOKING" if is_booking else ""
            print(f"\n[{i+1}] {method} {url[:80]}{marker}")
            for k, v in (req.get("headers") or {}).items():
                print(f"     {k}: {v}")
            if req.get("body"):
                print(f"     BODY: {req['body'][:500]}")
            if is_booking:
                booking_reqs.append(req)

        if booking_reqs:
            print("\n" + "=" * 60)
            print("🎯  BOOKING POST — EXACT DATA NEEDED:")
            print("=" * 60)
            for req in booking_reqs:
                print("\nHeaders:")
                for k, v in (req.get("headers") or {}).items():
                    print(f"  \"{k}\": \"{v}\"")
                print("\nBody (JSON):")
                try:
                    body = json.loads(req.get("body") or "{}")
                    print(json.dumps(body, indent=2))
                except Exception:
                    print(req.get("body"))
        else:
            print("\n⚠️  No booking POST captured yet.")
            print("    Run capture_headers.py again and manually submit a booking.")

        print(f"\n✅  Saved to {OUTPUT_FILE}")

    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        try:
            captured = driver.execute_script("return window.__captured || [];")
            OUTPUT_FILE.write_text(json.dumps(captured, indent=2))
        except Exception:
            pass
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
