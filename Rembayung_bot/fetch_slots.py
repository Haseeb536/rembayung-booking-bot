"""
fetch_slots.py
--------------
Fetches all currently available Rembayung booking slots via the UMAI API
and prints full details for every open slot.

Borrows the live session + ALTCHA solver from rembayung.py (curl_cffi
with Chrome impersonation — plain requests gets 403'd).

Usage:
  python3 fetch_slots.py                    # one-shot scan, all pax sizes 3-8
  python3 fetch_slots.py --pax 4            # one-shot, specific pax
  python3 fetch_slots.py --monitor          # keep polling until slots appear
  python3 fetch_slots.py --monitor --pax 4  # monitor for a specific pax
  python3 fetch_slots.py --interval 3       # poll every 3s (default: 5s)
  python3 fetch_slots.py --json             # raw JSON dump (one-shot only)
  python3 fetch_slots.py --auto-book        # auto-book best slot when found
  python3 fetch_slots.py --monitor --auto-book # monitor + auto-book

Auto-booking:
  - Requires: config.USERS to be populated with at least one user profile
  - Priority: DINE IN > TAKEAWAY > OTHER
  - User details from config.py:
    * first_name, last_name, email, phone_number, phone_country_code
  - Automatically triggers booking when slots are detected
  - Stops monitoring after successful booking

Example config.py setup:
  USERS = [
    {
        "first_name": "Jane",
        "last_name": "Doe",
        "phone_country_code": "+60",
        "phone_number": "123456789",
        "email": "you@example.com",
    }
  ]
"""

import argparse
import json
import sys
import time
import uuid
from datetime import datetime, timedelta

try:
    import config
except ImportError:
    config = None

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.common.exceptions import StaleElementReferenceException

from rembayung import (
    sess,
    BASE_URL,
    vhdr,
    get_altcha_token,
    bootstrap_venue_api_key,
    refresh_live_api_key,
    format_calendar_date,
    get_active_user,
    user_phone,
    register_guest,
    charging_fees_check,
    browser_submit_guest_and_booking,
    extract_bookable_entries,
    bookable_entry_to_time_entry,
    build_booking_payload,
    VENUE_API_KEY,
)

MAX_DAYS = 15
ALL_PAX  = [3, 4, 5, 6, 7, 8]

ALTCHA_TTL       = 900   # seconds the token is valid
ALTCHA_REFRESH   = 90    # refresh when < this many seconds remain
KEY_REFRESH_INTV = 60    # check for rotated API key once per minute


# ─── Bypass Helper Functions ──────────────────────────────────────────────────

class BypassBrowser:
    """Helper class for API key swap bypass flow (Kantan → Rembayung)."""
    
    def __init__(self):
        self.driver = None
    
    def setup_browser(self):
        """Create Chrome browser with anti-detection measures."""
        print("[BYPASS] Setting up browser...")
        options = ChromeOptions()
        if getattr(config, "HEADLESS", False):
            options.add_argument("--headless=new")
        options.add_argument("--window-size=1280,900")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--lang=en-US")
        options.add_argument("--disable-background-timer-throttling")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        
        self.driver = webdriver.Chrome(options=options)
        self.driver.implicitly_wait(2)
        
        # Hide webdriver
        self.driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
            "source": "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"
        })
        print("[BYPASS] Browser ready.")
    
    def js(self, script, *args):
        """Execute JavaScript."""
        return self.driver.execute_script(script, *args)
    
    def navigate(self, url):
        """Navigate to URL and wait for page load."""
        print(f"[BYPASS] Opening: {url}")
        
        # Retry DNS if needed (Chrome sometimes has DNS resolution issues)
        max_retries = 3
        for attempt in range(max_retries):
            try:
                self.driver.get(url)
                self.wait_until(
                    lambda: self.driver.execute_script("return document.readyState") == "complete",
                    timeout=15, desc="page load"
                )
                print("[BYPASS] Page loaded successfully.")
                return
            except Exception as e:
                if "ERR_NAME_NOT_RESOLVED" in str(e) and attempt < max_retries - 1:
                    print(f"[BYPASS] DNS resolution error, retrying... (attempt {attempt+1}/{max_retries})")
                    time.sleep(2)
                    continue
                raise
    
    def wait_until(self, condition_fn, timeout=10, poll=0.1, desc="condition"):
        """Poll condition until true or timeout."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if condition_fn():
                    return True
            except Exception:
                pass
            time.sleep(poll)
        print(f"[BYPASS] Timed out waiting for: {desc}")
        return False
    
    def is_cloudflare_waiting_room(self):
        """Check if Cloudflare waiting room is showing."""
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
        """Wait through Cloudflare waiting room if needed."""
        if not self.is_cloudflare_waiting_room():
            return True
        print("[BYPASS] 🛡️  Cloudflare waiting room — waiting...")
        start = time.time()
        while self.is_cloudflare_waiting_room():
            elapsed = int(time.time() - start)
            print(f"[BYPASS] In queue: {elapsed}s", end="\r")
            time.sleep(5)
        print("[BYPASS] Passed Cloudflare queue!")
        time.sleep(2)
        return True
    
    def swap_api_key(self):
        """Swap API key in 'Make a reservation' button."""
        print("[BYPASS] 🔑 Waiting for 'Make a reservation' button...")
        
        found = self.wait_until(lambda: any(
            "Make a reservation" in (b.text or "")
            for b in self.driver.find_elements(By.TAG_NAME, "button")
        ), timeout=20, desc="Make a reservation button")
        
        if not found:
            print("[BYPASS] Button not found!")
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
                if (window.umaiWidget && typeof window.umaiWidget.openWidget === 'function') {
                    window.umaiWidget.apiKey = NEW_KEY;
                    window.umaiWidget.openWidget();
                } else {
                    window.location.href = 'https://reservation.umai.io/en/widget/' + NEW_KEY + '?widgetType=reservation';
                }
            });
            return 'HIJACKED';
        """, VENUE_API_KEY)
        
        if result == "HIJACKED":
            print("[BYPASS] ✅ API key swap armed.")
            return True
        print(f"[BYPASS] Swap failed: {result}")
        return False
    
    # def click_make_reservation(self):
    #     """Click the 'Make a reservation' button."""
    #     print("[BYPASS] Clicking 'Make a reservation'...")
    #     buttons = self.driver.find_elements(By.TAG_NAME, "button")
    #     for btn in buttons:
    #         try:
    #             if "Make a reservation" in btn.text:
    #                 self.js("arguments[0].dispatchEvent(new MouseEvent('click',{bubbles:true}));", btn)
    #                 print("[BYPASS] Button clicked!")
    #                 return True
    #         except StaleElementReferenceException:
    #             continue
    #     print("[BYPASS] Button not found")
    #     return False
    

    def click_make_reservation(self):
        print("Clicking 'Make a reservation'...")
        buttons = self.driver.find_elements(By.TAG_NAME, "button")
        for btn in buttons:
            try:
                if "Make a reservation" in btn.text:
                    self.js("arguments[0].dispatchEvent(new MouseEvent('click',{bubbles:true}));", btn)
                    print("[BYPASS] Button clicked!")
                    return True
            except StaleElementReferenceException:
                continue
        print("[BYPASS] Button not found")
        return False

    def is_rembayung_page_opened(self):
        """Check if Rembayung page is loaded."""
        try:
            if "reservation.umai.io/en/widget" not in (self.driver.current_url or ""):
                return False
            
            title_els = self.driver.find_elements(By.CSS_SELECTOR, "h1.ums-header__venue-name-title")
            if title_els:
                text = title_els[0].text.strip().lower()
                if text == "rembayung":
                    return True
            
            return "rembayung" in self.driver.page_source.lower()
        except Exception:
            return False
    
    def wait_for_rembayung_page(self, timeout=20):
        """Wait for Rembayung widget to load with fast-fail checks."""
        NO_CONTENT_TIMEOUT = 15
        print("[BYPASS] Waiting for Rembayung page...")
        deadline = time.time() + timeout
        widget_appeared_at = None
        start = time.time()
        checked_url = False
        
        while time.time() < deadline:
            if self.is_rembayung_page_opened():
                print("[BYPASS] ✅ Rembayung page opened!")
                return True
            
            # Debug: print URL and page title
            if not checked_url:
                try:
                    current_url = self.driver.current_url or "unknown"
                    title = self.driver.title or "no title"
                    print(f"[BYPASS] Debug: URL={current_url}, Title={title}")
                    checked_url = True
                except:
                    pass
            
            try:
                src = self.driver.page_source.lower()
                
                # Check for explicit error
                if "not valid widget api key" in src:
                    print("[BYPASS] Invalid API key error — failing fast.")
                    return False
                
                # Check if widget settled without Rembayung
                content_els = self.driver.find_elements(By.CSS_SELECTOR,
                    ".ReactModal__Content, .um-widget--modal, header.ums-header"
                )
                if content_els:
                    if widget_appeared_at is None:
                        widget_appeared_at = time.time()
                    elif time.time() - widget_appeared_at > 1.5:
                        print("[BYPASS] Widget settled, no Rembayung — failing fast.")
                        return False
                else:
                    widget_appeared_at = None
                    if time.time() - start > NO_CONTENT_TIMEOUT:
                        print(f"[BYPASS] Nothing loaded after {NO_CONTENT_TIMEOUT}s — failing fast.")
                        return False
            
            except Exception:
                pass
            
            time.sleep(0.1)
        
        print("[BYPASS] Timed out waiting for Rembayung page")
        return False
    
    def cleanup(self):
        """Close browser."""
        if self.driver:
            try:
                self.driver.quit()
            except Exception:
                pass
            finally:
                self.driver = None
    
    def extract_recaptcha_token(self, timeout=30):
        """
        Extract reCAPTCHA v3 token from current page.
        Waits for grecaptcha to be available and calls execute().
        """
        print("[reCAPTCHA] Extracting token...")
        
        # Wait for grecaptcha.ready to be available
        try:
            self.wait_until(
                lambda: self.js("return typeof grecaptcha !== 'undefined'") is True,
                timeout=timeout,
                desc="grecaptcha object"
            )
        except Exception as e:
            print(f"[reCAPTCHA] grecaptcha not found: {e}")
            return None
        
        # Execute reCAPTCHA
        try:
            token = self.js("""
                return new Promise((resolve, reject) => {
                    grecaptcha.ready(() => {
                        grecaptcha.execute(window.siteKey || '6LeIxAcTAAAAAJcZVRqyHh71UMIEGNQ_MXjiZKhI', 
                                         {action: 'reserve'})
                            .then(token => resolve(token))
                            .catch(err => reject(err));
                    });
                });
            """)
            if token:
                print(f"[reCAPTCHA] ✅ Token obtained ({len(token)} chars)")
                return token
        except Exception as e:
            print(f"[reCAPTCHA] Token extraction failed: {e}")
        
        return None


# ─── Slot Selection & Booking ─────────────────────────────────────────────────

def select_best_slot(entries):
    """
    Select best slot with priority: DINE IN > TAKEAWAY > OTHER.
    Within each category, prefer slots with more open spots.
    Returns the best entry or None.
    """
    if not entries:
        return None
    
    # Categorize slots
    dine_in = [e for e in entries if e["service_type"] == "DINE IN"]
    takeaway = [e for e in entries if e["service_type"] == "TAKEAWAY"]
    other = [e for e in entries if e["service_type"] == "OTHER"]
    
    # Select best from highest priority category
    for category in [dine_in, takeaway, other]:
        if category:
            # Sort by spots_open descending, then by start_time
            sorted_cat = sorted(
                category,
                key=lambda x: (-x.get("spots_open", 0), x.get("start_time", ""))
            )
            return sorted_cat[0]
    
    return None


def submit_booking_via_requests(altcha_token, recaptcha_token, slot_entry, user, venue_id, pax):
    """
    Submit booking using pure requests library with reCAPTCHA token.
    Returns dict with status and result.
    """
    print(f"\n[BOOKING-REQ] Submitting via requests library...")
    print(f"  reCAPTCHA token: {recaptcha_token[:50]}...")
    print(f"  ALTCHA token: {altcha_token[:50]}...")
    
    if not recaptcha_token:
        return {"ok": False, "error": "No reCAPTCHA token"}
    
    try:
        # Step 1: Register permanent guest
        print(f"[BOOKING-REQ] Step 1: Registering guest...")
        guest_body = {
            "guest": {
                "first_name": user.get("first_name", ""),
                "last_name": user.get("last_name", ""),
                "email": user.get("email", ""),
                "phone": user_phone(user),
                "sign_up_source": "widget"
            },
            "partner_master_guest_profile": {
                "birthday": ""
            }
        }
        
        guest_response = sess.post(
            f"{BASE_URL}/permanent_guests?recaptchaToken={recaptcha_token}",
            json=guest_body,
            headers={**vhdr(), "X-Altcha-Token": altcha_token},
            timeout=15
        )
        
        print(f"  Response: {guest_response.status_code}")
        if guest_response.status_code not in (200, 201):
            error_msg = guest_response.text[:200]
            print(f"  ❌ Guest registration failed: {error_msg}")
            return {"ok": False, "error": f"Guest registration {guest_response.status_code}"}
        
        guest_data = guest_response.json()
        guest_obj = guest_data.get("guest") or guest_data.get("data", {}).get("guest") or {}
        guest_id = guest_obj.get("id")
        master_guest_id = (guest_obj.get("master_guest") or {}).get("id")
        primary_guest_id = master_guest_id or guest_id
        if not primary_guest_id:
            print("  ❌ No guest ID in response")
            return {"ok": False, "error": "No guest ID returned"}

        print(f"  ✅ Guest registered: guest={guest_id} primary={primary_guest_id}")

        # Step 2: Create reservation
        print(f"[BOOKING-REQ] Step 2: Creating reservation...")
        time_entry = bookable_entry_to_time_entry(slot_entry)
        reservation_body = build_booking_payload(time_entry, primary_guest_id)
        reservation_body["reservation"]["guest_count"] = pax
        
        # Use idempotency key to prevent duplicate bookings
        idempotency_key = str(uuid.uuid4())
        
        booking_response = sess.post(
            f"{BASE_URL}/v2/reservations?recaptchaToken={recaptcha_token}",
            json=reservation_body,
            headers={
                **vhdr(),
                "X-Altcha-Token": altcha_token,
                "idempotency-key": idempotency_key
            },
            timeout=15
        )
        
        print(f"  Response: {booking_response.status_code}")
        if booking_response.status_code not in (200, 201):
            error_msg = booking_response.text[:200]
            print(f"  ❌ Reservation failed: {error_msg}")
            return {"ok": False, "error": f"Reservation {booking_response.status_code}"}
        
        booking_data = booking_response.json()
        booking_id = booking_data.get("reservation", {}).get("id")
        
        if booking_id:
            print(f"  ✅ Reservation created: {booking_id}")
            return {"ok": True, "booking_id": booking_id, "data": booking_data}
        else:
            print(f"  ✅ Booking response received (status {booking_response.status_code})")
            return {"ok": True, "data": booking_data}
            
    except Exception as e:
        print(f"  ❌ Booking request error: {e}")
        import traceback
        traceback.print_exc()
        return {"ok": False, "error": str(e)}


def attempt_auto_book(altcha_token, slot_entry, auth_token, venue_id, pax):
    """
    Attempt to auto-book using hybrid approach:
    1. Browser opens Kantan (gateway)
    2. Browser swaps API key to Rembayung via JavaScript
    3. Browser clicks "Make a reservation" to open Rembayung widget
    4. Browser extracts reCAPTCHA token from Rembayung page
    5. Requests POSTs guest registration + booking with token
    Returns True if booking succeeded, False otherwise.
    """
    try:
        user = get_active_user()
    except Exception as e:
        print(f"  ❌ Cannot auto-book: {e}")
        return False
    
    if slot_entry is None:
        print(f"\n{'🔓'*36}")
        print(f"  🎯  AUTO-BOOKING (Browser Mode)")
        print(f"  👥  Party: {pax} pax")
        print(f"{'🔓'*36}\n")
    else:
        print(f"\n{'🔓'*36}")
        print(f"  🎯  AUTO-BOOKING TRIGGERED!")
        print(f"  📅  {slot_entry['start_time']}")
        print(f"  👥  {slot_entry['service_type']} | Party: {pax}")
        print(f"  🏠  {slot_entry['room']} / {slot_entry['area']}")
        print(f"  🪑  Tables: {', '.join(slot_entry['table_names']) or 'TBD'}")
        print(f"{'🔓'*36}\n")
    
    bypass_browser = BypassBrowser()
    
    try:
        print("[BOOKING] Phase 1: Opening Kantan (gateway) and swapping API key...")
        
        # Setup browser
        bypass_browser.setup_browser()
        
        # Navigate to Kantan gateway
        bypass_browser.navigate(config.GATEWAY_URL)
        
        # Wait through Cloudflare if needed
        bypass_browser.wait_through_cloudflare_queue()
        
        # Arm the API key swap
        if not bypass_browser.swap_api_key():
            print("  ❌ Could not arm API key swap")
            return False
        
        # Click "Make a reservation" to trigger Rembayung widget
        if not bypass_browser.click_make_reservation():
            print("  ❌ Could not click button")
            return False
        
        # Wait for Rembayung page to load
        print("[BOOKING] Phase 2: Waiting for Rembayung to load...")
        if not bypass_browser.wait_for_rembayung_page(timeout=20):
            print("  ❌ Rembayung page failed to load")
            return False
        
        print("[BOOKING] Phase 3: Extracting reCAPTCHA token...")
        recaptcha_token = bypass_browser.extract_recaptcha_token(timeout=30)
        
        if not recaptcha_token:
            print("  ❌ Failed to extract reCAPTCHA token")
            return False
        
        print("[BOOKING] Phase 4: Closing browser (token obtained)...")
        bypass_browser.cleanup()
        
        # Now use requests to submit booking with the token
        if slot_entry is None:
            print("  ⚠️  No slot specified, cannot proceed with booking")
            return False
        
        print("[BOOKING] Phase 5: Submitting booking via requests...")
        result = submit_booking_via_requests(
            altcha_token,
            recaptcha_token,
            slot_entry,
            user,
            venue_id,
            pax
        )
        
        if result.get("ok"):
            print(f"\n{'✅'*36}")
            print(f"  🎉  BOOKING CONFIRMED!")
            print(f"  Name    : {user['first_name']} {user['last_name']}")
            print(f"  Email   : {user['email']}")
            print(f"  Party   : {pax} pax")
            if result.get("booking_id"):
                print(f"  Booking ID: {result['booking_id']}")
            print(f"{'✅'*36}\n")
            return True
        else:
            error = result.get("error", "unknown error")
            print(f"  ❌ Booking failed: {error}")
            return False
            
    except Exception as e:
        print(f"  ❌ Booking error: {e}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        bypass_browser.cleanup()


# ─── Calendar ─────────────────────────────────────────────────────────────────

def fetch_calendar(tok, pax, max_retries=3):
    today = datetime.now().date()
    end   = today + timedelta(days=MAX_DAYS - 1)
    
    url = (f"{BASE_URL}/v2/slots/calendar"
           f"?party_size={pax}"
           f"&start_date={format_calendar_date(today)}"
           f"&end_date={format_calendar_date(end)}")
    
    last_error = None
    for attempt in range(max_retries):
        try:
            r = sess.get(
                url,
                headers={**vhdr(), "X-Altcha-Token": tok},
                timeout=30,  # Increased from 15 to 30
            )
            if r.status_code not in (200, 201):
                # Log 403 errors with more detail for debugging
                if r.status_code == 403:
                    try:
                        error_body = r.json()
                    except:
                        error_body = r.text[:200]
                    raise RuntimeError(f"HTTP {r.status_code} Forbidden: {error_body}")
                raise RuntimeError(f"HTTP {r.status_code}")
            return r.json()
        except Exception as e:
            last_error = e
            error_str = str(e)
            # Retry on timeout or DNS errors, but not on auth errors
            if attempt < max_retries - 1 and any(x in error_str for x in ["timeout", "DNS", "Resolving"]):
                wait_time = 2 ** attempt  # Exponential backoff: 1s, 2s, 4s
                print(f"  [Retry {attempt+1}/{max_retries}] Retrying in {wait_time}s... ({error_str[:50]})")
                time.sleep(wait_time)
                continue
            # Re-raise auth errors immediately
            raise
    
    # If we got here, all retries failed
    raise last_error


def open_dates(calendar):
    return sorted(
        d for d, info in calendar.items()
        if isinstance(info, dict)
        and info.get("is_open")
        and not info.get("fully_reserved")
        and not info.get("no_availability")
        and info.get("within_max_advance", True)
    )


# ─── Slots ────────────────────────────────────────────────────────────────────

def fetch_slots_for_date(tok, pax, date, max_retries=3):
    url = f"{BASE_URL}/v2/slots?party_size={pax}&date={date}"
    
    last_error = None
    for attempt in range(max_retries):
        try:
            r = sess.get(
                url,
                headers={**vhdr(), "X-Altcha-Token": tok},
                timeout=30,  # Increased from 15 to 30
            )
            if r.status_code not in (200, 201):
                raise RuntimeError(f"HTTP {r.status_code}")
            return r.json()
        except Exception as e:
            last_error = e
            error_str = str(e)
            # Retry on timeout or DNS errors
            if attempt < max_retries - 1 and any(x in error_str for x in ["timeout", "DNS", "Resolving"]):
                wait_time = 2 ** attempt
                time.sleep(wait_time)
                continue
            raise
    
    raise last_error


def extract_entries(raw_groups):
    """Alias for rembayung.extract_bookable_entries (table-backed slots only)."""
    return extract_bookable_entries(raw_groups)


def slot_key(entry):
    """Unique key for deduplication across pax sizes."""
    return (entry["start_time"], str(entry["reservation_availability_id"]))


def scan_all_pax(tok, pax_list):
    """
    One full scan across all pax sizes.
    Strategy: use pax_list[0] for the calendar check (open dates are the
    same regardless of pax), then fetch slots for every pax on open dates.
    Returns: { date_str: [ entry, ... ] }  (deduped by slot_key)
    """
    # Step 1: one calendar call to find open dates
    probe_pax = pax_list[0]
    try:
        cal = fetch_calendar(tok, probe_pax)
    except Exception:
        return {}

    dates = open_dates(cal)
    if not dates:
        return {}

    # Step 2: fetch slots for each open date × each pax
    merged = {}   # date → { slot_key → entry }
    for date_str in dates:
        for pax in pax_list:
            try:
                raw = fetch_slots_for_date(tok, pax, date_str)
            except Exception:
                continue
            for e in extract_entries(raw):
                merged.setdefault(date_str, {})[slot_key(e)] = e

    return {
        d: sorted(slots.values(), key=lambda x: x["start_time"])
        for d, slots in merged.items()
        if slots
    }


# ─── Display ──────────────────────────────────────────────────────────────────

def fmt_time(s):
    try:
        return datetime.strptime(s[:16], "%Y-%m-%d %H:%M").strftime("%I:%M %p").lstrip("0")
    except Exception:
        return s[:16]


def print_results(results_by_date, header=True):
    total = sum(len(v) for v in results_by_date.values())

    if not results_by_date:
        print("  (no open slots found)\n")
        return

    if header:
        print(f"\n{'═'*72}")
        print(f"  ✅  {total} slot(s) across {len(results_by_date)} date(s)")
        print(f"{'═'*72}")

    for date_str in sorted(results_by_date):
        entries = results_by_date[date_str]
        dt = datetime.fromisoformat(date_str)
        print(f"\n  📅  {dt.strftime('%A, %d %B %Y')}  ({len(entries)} slot(s))")
        print(f"  {'─'*70}")
        print(f"  {'Time':<10} {'Type':<10} {'Session':<28} {'Room':<12} {'Open/Tot':<10} Tables")
        print(f"  {'─'*70}")

        for e in sorted(entries, key=lambda x: x["start_time"]):
            print(
                f"  {fmt_time(e['start_time']):<10} "
                f"{e['service_type']:<10} "
                f"{e['availability_name'][:27]:<28} "
                f"{e['room'][:11]:<12} "
                f"{str(e['spots_open']) + '/' + str(e['spots_total']):<10} "
                f"{', '.join(e['table_names']) or '—'}"
            )

        print()
        print(f"  {'─'*70}")
        print(f"  Booking fields (for reservation POST):")
        print(f"  {'─'*70}")
        seen = set()
        for e in sorted(entries, key=lambda x: x["start_time"]):
            aid = str(e["reservation_availability_id"])
            if aid not in seen:
                seen.add(aid)
                print(f"    reservation_availability_id : {aid}")
                print(f"    availability_name           : {e['availability_name']}")
                print(f"    turn_time_min               : {e['turn_time_min']}")
                print()
            print(
                f"    {fmt_time(e['start_time']):<10} "
                f"reservation_date_time: \"{e['start_time']}\"  "
                f"table_ids: {e['table_ids']}"
            )
        print()


def print_new_slots_alert(new_by_date):
    """Big banner printed when fresh slots are detected in monitor mode."""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = sum(len(v) for v in new_by_date.values())
    dine_in = [
        e for entries in new_by_date.values()
        for e in entries
        if e["service_type"] == "DINE IN"
    ]

    print(f"\n{'🔴'*36}")
    print(f"  🚨  SLOTS OPENED!  {ts}")
    print(f"  🚨  {total} new slot(s) detected")
    if dine_in:
        print(f"  🚨  {len(dine_in)} are DINE IN ← book NOW")
    print(f"{'🔴'*36}")
    print_results(new_by_date, header=False)


# ─── Monitor loop ─────────────────────────────────────────────────────────────

def monitor(pax_list, interval, auto_book=False):
    ts_fmt = lambda: datetime.now().strftime("%H:%M:%S")

    print(f"\n{'='*60}")
    print(f"  🔎  MONITOR MODE  —  polling every {interval}s")
    print(f"  Pax    : {', '.join(map(str, pax_list))}")
    print(f"  Window : next {MAX_DAYS} days")
    if auto_book:
        print(f"  🤖 Auto-book: ENABLED (priority: DINE IN > TAKEAWAY)")
    print(f"  Press Ctrl+C to stop")
    print(f"{'='*60}\n")

    # ── Auth init ──────────────────────────────────────────────
    print("[Auth] Bootstrapping API key...")
    try:
        bootstrap_venue_api_key()
        print("  ✅ API key validated")
    except Exception as e:
        print(f"  ⚠️  API key validation failed: {e}")
        if auto_book:
            print("  (Continuing with browser bypass mode)")
        else:
            sys.exit(1)
    
    print("[Auth] Solving initial ALTCHA PoW...")
    tok          = get_altcha_token()
    tok_born     = time.monotonic()
    last_key_chk = time.monotonic()

    # Fetch venue info if auto-booking
    auth_token = None
    venue_id = None
    if auto_book:
        print("[Auth] Fetching venue info...")
        try:
            r = sess.get(
                f"{BASE_URL}/venues/info",
                headers=vhdr(),
                timeout=15,
            )
            if r.status_code in (200, 201):
                venue = r.json().get("venue", {})
                venue_id = venue.get("id")
                auth_token = venue.get("auth_token")
                print(f"  venue_id={venue_id}  auth_token={auth_token[:20]}...")
            else:
                print(f"  ⚠️  Could not fetch venue info: {r.status_code}")
                auto_book = False
        except Exception as e:
            print(f"  ⚠️  Venue info error: {e}")
            auto_book = False

    # ── Initial snapshot ───────────────────────────────────────
    print(f"\n[{ts_fmt()}] Initial scan...")
    known = scan_all_pax(tok, pax_list)   # { date → [entries] }

    # Build known set: set of slot_key strings
    known_keys = {slot_key(e) for entries in known.values() for e in entries}

    if known:
        print(f"  Already open ({sum(len(v) for v in known.values())} slot(s)):")
        print_results(known, header=False)
    else:
        print(f"  No open slots yet — watching...\n")

    poll = 0
    backoff = interval

    # ── Poll loop ──────────────────────────────────────────────
    while True:
        time.sleep(backoff)
        poll += 1
        now = time.monotonic()

        # Refresh API key once per minute (or more aggressively on 403 errors)
        if now - last_key_chk >= KEY_REFRESH_INTV:
            refresh_live_api_key(silent=True)
            last_key_chk = now

        # Refresh ALTCHA token when < ALTCHA_REFRESH seconds remain
        if now - tok_born >= (ALTCHA_TTL - ALTCHA_REFRESH):
            print(f"[{ts_fmt()}] Refreshing ALTCHA token...")
            try:
                tok      = get_altcha_token()
                tok_born = time.monotonic()
            except Exception as exc:
                print(f"  ⚠️  ALTCHA refresh failed: {exc} — retrying next poll")
                backoff = min(backoff * 2, 30)
                continue

        print(f"[{ts_fmt()}] poll #{poll}", end="  ", flush=True)

        # ── Fresh ALTCHA token every poll (server rate-limits per-use) ──
        try:
            tok      = get_altcha_token()
            tok_born = time.monotonic()
        except Exception as exc:
            print(f"\n  ⚠️  ALTCHA solve failed: {exc} — retrying in {backoff}s")
            time.sleep(backoff)
            backoff = min(backoff * 2, 30)
            continue

        # ── One calendar probe then slots only for open dates ──
        current = {}
        need_token_refresh = False
        need_key_refresh = False
        any_error = False

        # Single calendar call — open dates are pax-independent
        try:
            cal = fetch_calendar(tok, pax_list[0])
            dates = open_dates(cal)
        except RuntimeError as exc:
            exc_str = str(exc)
            if "403" in exc_str:
                need_key_refresh = True
                print(f"\n  ⚠️  calendar error 403: {exc_str[:100]}")
                print(f"      Refreshing API key on next attempt...")
            else:
                print(f"\n  ⚠️  calendar error: {exc_str[:100]}")
                any_error = True
            dates = []
        except Exception as exc:
            print(f"\n  ⚠️  calendar error: {exc}")
            any_error = True
            dates = []

        # Force key refresh if 403 encountered
        if need_key_refresh:
            refresh_live_api_key(silent=False)
            last_key_chk = time.monotonic()
            backoff = interval  # Reset backoff after key refresh attempt
            continue

        # Drill into slots only for open dates
        for date_str in dates:
            for pax in pax_list:
                try:
                    raw = fetch_slots_for_date(tok, pax, date_str)
                except RuntimeError as exc:
                    if "403" in str(exc):
                        need_token_refresh = True
                        break
                    print(f"\n  ⚠️  slots error {date_str} pax={pax}: {exc}")
                    any_error = True
                    continue
                except Exception as exc:
                    print(f"\n  ⚠️  slots error {date_str} pax={pax}: {exc}")
                    any_error = True
                    continue
                for e in extract_entries(raw):
                    current.setdefault(date_str, {})[slot_key(e)] = e
            if need_token_refresh:
                break

        backoff = min(backoff * 2, 30) if any_error else interval

        # ── Detect new slots ───────────────────────────────────
        new_by_date = {}
        for date_str, slot_map in current.items():
            for sk, entry in slot_map.items():
                if sk not in known_keys:
                    new_by_date.setdefault(date_str, []).append(entry)

        if new_by_date:
            # Update known set
            for date_str, entries in new_by_date.items():
                for e in entries:
                    known_keys.add(slot_key(e))
                    known.setdefault(date_str, {})[slot_key(e)] = e

            print()   # newline after poll# line
            print_new_slots_alert(new_by_date)
            
            # Auto-book if enabled
            if auto_book and auth_token and venue_id:
                print(f"\n[AUTO-BOOK] Looking for best slot to book...")
                best_slot = None
                best_pax = pax_list[0]
                
                # Find the best slot (DINE IN > TAKEAWAY)
                for date_str in sorted(new_by_date.keys()):
                    selected = select_best_slot(new_by_date[date_str])
                    if selected:
                        best_slot = selected
                        break
                
                if best_slot:
                    success = attempt_auto_book(tok, best_slot, auth_token, venue_id, best_pax)
                    if success:
                        break  # Stop monitoring after successful booking
        else:
            # No change — compact status line
            total_open = sum(len(v) for v in current.values())
            open_dates_list = sorted(current.keys())
            if open_dates_list:
                print(f"no new slots  ({total_open} still open: {', '.join(open_dates_list)})")
            else:
                print("no open slots yet")


# ─── One-shot scan or Wait until found ────────────────────────────────────────

def one_shot(pax_list, as_json, interval=5.0, auto_book=False):
    print(f"\n{'='*55}")
    print(f"  Rembayung Slot Fetcher")
    print(f"  Checking pax: {', '.join(map(str, pax_list))}")
    if auto_book:
        print(f"  🤖 Auto-book: ENABLED")
    print(f"{'='*55}\n")

    print("[Auth] Bootstrapping venue API key...")
    try:
        bootstrap_venue_api_key()
        print("  ✅ API key validated")
    except Exception as e:
        print(f"  ⚠️  API key validation failed: {e}")
        if auto_book:
            print("  (Continuing with browser bypass mode)")
        else:
            sys.exit(1)
    
    print("[Auth] Solving ALTCHA PoW...")
    try:
        tok = get_altcha_token()
    except Exception as e:
        print(f"  ❌ ALTCHA failed: {e}")
        sys.exit(1)

    # Fetch venue info if auto-booking is enabled
    auth_token = None
    venue_id = None
    if auto_book:
        print("[Auth] Fetching venue info...")
        try:
            r = sess.get(
                f"{BASE_URL}/venues/info",
                headers=vhdr(),
                timeout=15,
            )
            if r.status_code in (200, 201):
                venue = r.json().get("venue", {})
                venue_id = venue.get("id")
                auth_token = venue.get("auth_token")
                print(f"  venue_id={venue_id}  auth_token={auth_token[:20]}...")
            else:
                print(f"  ⚠️  Could not fetch venue info: {r.status_code}")
                auto_book = False
        except Exception as e:
            print(f"  ⚠️  Venue info error: {e}")
            auto_book = False

    # ── Initial Scan ──
    results_by_date = {}
    all_slots_by_date = {}  # Track all slots for later selection
    calendar_failed = False
    
    for pax in pax_list:
        print(f"\n[Calendar] pax={pax} — scanning {MAX_DAYS} days...", end=" ", flush=True)
        try:
            cal = fetch_calendar(tok, pax)
        except Exception as e:
            exc_str = str(e)
            if "403" in exc_str or "401" in exc_str:
                print(f"ERROR (API Key Invalid)")
                print(f"  ⚠️  API key validation failed - switching to browser bypass mode...")
                print(f"  [DEBUG] Full error: {exc_str}")
                calendar_failed = True
                break
            else:
                print(f"ERROR ({e})")
                print(f"  [DEBUG] Full error: {exc_str}")
                continue

        bookable = open_dates(cal)
        print(f"{len(bookable)} open: {', '.join(bookable) or 'none'}")

        for date_str in bookable:
            print(f"  [Slots] pax={pax}  {date_str}...", end=" ", flush=True)
            try:
                raw = fetch_slots_for_date(tok, pax, date_str)
            except Exception as e:
                print(f"ERROR ({e})")
                continue

            entries = extract_entries(raw)
            print(f"{len(entries)} available slot(s)")

            existing = results_by_date.setdefault(date_str, {})
            slot_list = all_slots_by_date.setdefault(date_str, [])
            for e in entries:
                existing.setdefault(slot_key(e), e)
                slot_list.append(e)

    final = {
        d: sorted(slots.values(), key=lambda x: x["start_time"])
        for d, slots in results_by_date.items() if slots
    }

    if final:
        if as_json:
            print(json.dumps(final, indent=2))
        else:
            print_results(final)
        
        # Auto-book if enabled and slots found
        if auto_book and auth_token and venue_id:
            print(f"\n[AUTO-BOOK] Looking for best slot to book...")
            # Find best slot across all available
            best_slot = None
            best_pax = None
            for date_str in sorted(final.keys()):
                for slot in final[date_str]:
                    selected = select_best_slot([slot])
                    if selected:
                        best_slot = selected
                        # Try to determine pax from the response or use first available
                        best_pax = pax_list[0]
                        break
                if best_slot:
                    break
            
            if best_slot:
                # Refresh token just before booking
                try:
                    tok = get_altcha_token()
                except Exception as e:
                    print(f"  ⚠️  ALTCHA refresh failed: {e}")
                    return
                
                success = attempt_auto_book(tok, best_slot, auth_token, venue_id, best_pax)
                if success:
                    return
        return

    # If API calendar failed due to invalid key, skip API polling
    if calendar_failed:
        print("\n[BYPASS] API key is invalid and cannot be refreshed.")
        print("  ⚠️  To use auto-booking, please ensure:")
        print("      1. config.UMAI_API_KEY is set to a valid API key")
        print("      2. The key can fetch from: https://letsumai.com/e/tQ2dyw")
        print("      3. Check your network connectivity")
        return

    # If no slots found, start monitoring until slots become available
    print("\n  ❌ No open slots found. Monitoring until slots become available...")
    print(f"  Polling every {interval}s. Press Ctrl+C to stop.\n")

    poll = 0
    backoff = interval
    ts_fmt = lambda: datetime.now().strftime("%H:%M:%S")

    while True:
        time.sleep(backoff)
        poll += 1
        print(f"[{ts_fmt()}] poll #{poll}", end="  ", flush=True)

        try:
            tok = get_altcha_token()
        except Exception as exc:
            print(f"\n  ⚠️  ALTCHA solve failed: {exc} — retrying in {backoff}s")
            backoff = min(backoff * 2, 30)
            continue

        # Single calendar check first (cheap)
        try:
            cal = fetch_calendar(tok, pax_list[0])
            dates = open_dates(cal)
        except Exception as exc:
            print(f"\n  ⚠️  calendar error: {exc}")
            backoff = min(backoff * 2, 30)
            continue

        if not dates:
            print("no open slots yet")
            backoff = interval
            continue

        # Open dates detected! Scan details
        print(f"\n  📅 Detected open dates: {', '.join(dates)}")
        results = {}
        for date_str in dates:
            for pax in pax_list:
                try:
                    raw = fetch_slots_for_date(tok, pax, date_str)
                    entries = extract_entries(raw)
                    if entries:
                        existing = results.setdefault(date_str, {})
                        for e in entries:
                            existing.setdefault(slot_key(e), e)
                except Exception as exc:
                    print(f"  ⚠️  slots error {date_str} pax={pax}: {exc}")

        final = {
            d: sorted(slots.values(), key=lambda x: x["start_time"])
            for d, slots in results.items() if slots
        }

        if final:
            print_new_slots_alert(final)
            
            # Auto-book if enabled
            if auto_book and auth_token and venue_id:
                print(f"\n[AUTO-BOOK] Looking for best slot to book...")
                best_slot = None
                best_pax = None
                for date_str in sorted(final.keys()):
                    for slot in final[date_str]:
                        selected = select_best_slot([slot])
                        if selected:
                            best_slot = selected
                            best_pax = pax_list[0]
                            break
                    if best_slot:
                        break
                
                if best_slot:
                    # Refresh token
                    try:
                        tok = get_altcha_token()
                    except Exception as e:
                        print(f"  ⚠️  ALTCHA refresh failed: {e}")
                        break
                    
                    success = attempt_auto_book(tok, best_slot, auth_token, venue_id, best_pax)
                    if success:
                        break
            break
        else:
            print("no open slots yet")
            backoff = interval


# ─── Entry point ──────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Fetch / monitor Rembayung slots")
    parser.add_argument("--pax",       type=int,   default=None,  help="Party size 3-8 (default: all)")
    parser.add_argument("--monitor",   action="store_true",        help="Keep polling until new slots appear")
    parser.add_argument("--interval",  type=float, default=5.0,   help="Poll interval in seconds (default: 5)")
    parser.add_argument("--json",      action="store_true",        help="Raw JSON output (one-shot only)")
    parser.add_argument("--auto-book", action="store_true",        help="Automatically book best available slot (requires config.USERS)")
    args = parser.parse_args()

    pax_list = [args.pax] if args.pax else ALL_PAX
    if args.pax and not (3 <= args.pax <= 8):
        parser.error("Party size must be 3–8")

    if args.auto_book:
        try:
            get_active_user()
            print("  ✅ config.USERS found - auto-book enabled\n")
        except Exception as e:
            print(f"  ❌ Auto-book requires config.USERS: {e}\n")
            sys.exit(1)

    if args.monitor:
        try:
            monitor(pax_list, args.interval, auto_book=args.auto_book)
        except KeyboardInterrupt:
            print("\n\n  [stopped by user]\n")
    else:
        try:
            one_shot(pax_list, args.json, args.interval, auto_book=args.auto_book)
        except KeyboardInterrupt:
            print("\n\n  [stopped by user]\n")


if __name__ == "__main__":
    main()