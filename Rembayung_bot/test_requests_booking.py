"""
Requests-based UMAI booking — correct payload structure.
=========================================================
Flow (from captured real browser session):
  1. venues/info        → auth_token, venue_id
  2. altcha challenge   → solve PoW → verify → X-Altcha-Token
  3. register_domains   → register session
  4. v2/slots           → pick slot → table_ids, room_id, turn_time, availability_id
  5. permanent_guests   → register guest → primary_guest_id
  6. v2/reservations    → actual booking

reCAPTCHA: steps 5+6 require ?recaptchaToken=...
  We use a small Selenium instance just to call grecaptcha.execute() in the page.

Usage:
    python test_requests_booking.py
"""

import hashlib, base64, json, re, time, uuid, threading
from curl_cffi.requests import Session
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
import config

# ── Config ────────────────────────────────────────────────────
BASE_URL   = "https://letsumai.com/widget/api"
WIDGET_URL = "https://reservation.umai.io/en/widget/kantan-damas"  # gateway

# Use kantan-damas key (works for API) — swap to Rembayung key when available
VENUE_API_KEY = "ce33986c-62f9-4466-a52d-ee3bfc88a139"

TEST_DATE = "2026-05-14"   # adjust to an available date
TEST_TIME = "11hi:00"
TEST_PAX  = 3
USER      = config.USERS[0]
PHONE     = USER.get("phone_country_code", "+60").lstrip("+") + USER["phone_number"]

# reCAPTCHA site key (discovered from widget page)
RECAPTCHA_SITE_KEY = "6Ld6mxcrAAAAAJlI1yMbfPiS4lGwMlJGFOYythBm"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

# Shared session — persists cookies
sess = Session(impersonate="chrome")
sess.headers.update({
    "Origin":    "https://reservation.umai.io",
    "Referer":   "https://reservation.umai.io/en/widget/kantan-damas",
    "User-Agent": UA,
    "Accept":    "application/json",
})


# ── Helpers ───────────────────────────────────────────────────

def api(method, path, label, **kwargs):
    url = path if path.startswith("http") else f"{BASE_URL}/{path}"
    r = getattr(sess, method)(url, **kwargs)
    body = ""
    try:   body = json.dumps(r.json(), indent=2)[:600]
    except: body = r.text[:600]
    print(f"  [{label}] {r.status_code}  {url.split('?')[0]}")
    if r.status_code not in (200, 201, 204):
        print(f"  [{label}] body: {body}")
    return r


def vhdr(key=None):
    return {"VENUE-API-KEY": key or VENUE_API_KEY}

# ── ALTCHA ────────────────────────────────────────────────────

def get_altcha_token():
    print("\n[ALTCHA] Solving PoW...")
    r = api("get", "v2/altcha/challenge", "challenge", headers=vhdr())
    ch = r.json()
    salt, target = ch["salt"], ch["challenge"]
    for number in range(5_000_000):
        if hashlib.sha256(f"{salt}{number}".encode()).hexdigest() == target:
            print(f"  Solved at {number}")
            break
    else:
        raise RuntimeError("PoW unsolved")
    sol_b64 = base64.b64encode(json.dumps({
        "algorithm": ch["algorithm"], "salt": salt, "number": number,
        "challenge": target, "signature": ch["signature"]
    }).encode()).decode()
    r2 = api("post", "v2/altcha/verify", "verify",
             headers={**vhdr(), "Content-Type": "application/json"},
             json={"solution": sol_b64})
    token = r2.json().get("token")
    print(f"  Token: {token[:40]}...")
    return token


# ── reCAPTCHA (via Selenium) ──────────────────────────────────

def get_recaptcha_token():
    """Get reCAPTCHA v3 token via VISIBLE browser (headless gets score<0.3 = rejected)."""
    print("\n[reCAPTCHA] Getting token (visible browser for high score)...")
    opts = ChromeOptions()
    # NO headless — visible window gets reCAPTCHA score 0.7-0.9 vs 0.1 for headless
    opts.add_argument("--window-size=800,600")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)
    driver = webdriver.Chrome(options=opts)
    try:
        driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument",
            {"source": "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"})
        driver.get(WIDGET_URL)

        # Wait for grecaptcha to load
        for _ in range(40):
            ready = driver.execute_script(
                "return typeof grecaptcha !== 'undefined' && "
                "typeof grecaptcha.execute === 'function'")
            if ready:
                break
            time.sleep(0.5)

        print(f"  Using site key: {RECAPTCHA_SITE_KEY}")

        # execute_async_script: last argument is the callback
        token = driver.execute_async_script("""
            var callback = arguments[arguments.length - 1];
            var siteKey  = arguments[0];
            try {
                grecaptcha.execute(siteKey, {action: 'reserve'})
                    .then(function(t) { callback(t); })
                    .catch(function(e) { callback(''); });
            } catch(e) { callback(''); }
        """, RECAPTCHA_SITE_KEY)

        token = token or ""
        print(f"  Token ({len(token)} chars): {token[:40]}...")
        return token
    except Exception as e:
        print(f"  Error: {e}")
        return ""
    finally:
        driver.quit()


# ── Slots → pick matching slot ────────────────────────────────

def get_slot(altcha_token, pax, date, target_time):
    print(f"\n[SLOTS] Getting slots for {date} pax={pax}...")
    r = api("get", f"v2/slots?party_size={pax}&date={date}", "slots",
            headers={**vhdr(), "X-Altcha-Token": altcha_token})
    data = r.json()
    # Print full response to understand structure
    print(f"  Full response: {json.dumps(data, indent=2)[:800]}")

    slots = []
    if isinstance(data, list):
        slots = data
    elif isinstance(data, dict):
        for key in ("slots", "data", "availabilities", "times"):
            if key in data and isinstance(data[key], list) and data[key]:
                slots = data[key]; break
        if not slots:
            for v in data.values():
                if isinstance(v, list) and v:
                    slots = v; break

    # Filter out slots with id=-1 (no real data)
    real_slots = [s for s in slots
                  if not (isinstance(s.get("reservation_availability"), dict)
                          and s["reservation_availability"].get("id") == -1)]
    if real_slots:
        slots = real_slots

    # Each slot = reservation_availability object; actual times are nested inside
    # Structure: slot['reservation_availability']['times'] = [{start_time, room, tables, spots_open, ...}]
    all_times = []
    for slot in slots:
        ra = slot.get("reservation_availability", {})
        ra_id = ra.get("id")
        times = ra.get("times", [])
        for t in times:
            t["_ra_id"] = ra_id  # attach parent id
        all_times.extend(times)

    print(f"  Found {len(all_times)} time slot(s) across {len(slots)} availability block(s)")

    # Print available slots table
    print(f"  {'Time':<10} {'Room':<15} {'Tables':<20} {'Open':>6} {'Total':>6}")
    print(f"  {'-'*65}")
    for t in all_times:
        st   = str(t.get("start_time", ""))[11:16]  # "HH:MM" from datetime
        room = t.get("room", {}).get("name", "?")[:14]
        tbls = ",".join(str(tb.get("id","")) for tb in t.get("tables", []))[:19]
        open_spots = t.get("spots_open", "?")
        total      = t.get("spots_total", "?")
        print(f"  {st:<10} {room:<15} {tbls:<20} {open_spots:>6} {total:>6}")

    # Find matching time
    for t in all_times:
        st = str(t.get("start_time", ""))
        if target_time.replace(":", "") in st.replace(":", "").replace("-", "").replace("+", ""):
            print(f"  ✅ Selected: {t.get('start_time')}")
            return t

    if all_times:
        print(f"  Exact time not found — using first available: {all_times[0].get('start_time')}")
        return all_times[0]

    print("  ⚠️  No time slots — try a different TEST_DATE")
    return {}


# ── Register permanent guest ──────────────────────────────────

def register_guest(altcha_token, recaptcha_token):
    print("\n[GUEST] Registering permanent guest...")
    # Try minimal payload first (no partner_master_guest_profile)
    payload = {
        "guest": {
            "first_name":    USER["first_name"],
            "last_name":     USER["last_name"],
            "email":         USER["email"],
            "phone":         "+" + PHONE,
            "sign_up_source": "widget",
        }
    }
    r = api("post", f"permanent_guests?recaptchaToken={recaptcha_token}",
            "GUEST",
            headers={**vhdr(), "Content-Type": "application/json",
                     "X-Altcha-Token": altcha_token},
            json=payload)
    if r.status_code == 400:
        # Try with empty partner profile
        payload["partner_master_guest_profile"] = None
        r = api("post", f"permanent_guests?recaptchaToken={recaptcha_token}",
                "GUEST-retry",
                headers={**vhdr(), "Content-Type": "application/json",
                         "X-Altcha-Token": altcha_token},
                json=payload)
    data = r.json() if r.status_code in (200, 201) else {}
    print(f"  Full response: {json.dumps(data, indent=2)[:300]}")
    guest_id = None
    if isinstance(data, dict):
        guest_id = (data.get("guest") or {}).get("id") or data.get("id")
    print(f"  primary_guest_id: {guest_id}")
    return guest_id


# ── Book ──────────────────────────────────────────────────────

def attempt_booking(altcha_token, recaptcha_token, time_entry, guest_id, auth_token):
    print("\n[BOOK] Submitting reservation...")

    # time_entry comes from reservation_availability.times[]
    start_time = str(time_entry.get("start_time", ""))  # "2026-05-14 15:00:00 +0800"
    tables     = time_entry.get("tables", [])
    table_ids  = [t["id"] for t in tables]
    room_id    = (time_entry.get("room") or {}).get("id")
    turn_time  = tables[0].get("turn_time", 90) if tables else 90
    ra_id      = time_entry.get("_ra_id") or time_entry.get("reservation_availability_id")

    print(f"  start_time: {start_time}")
    print(f"  table_ids:  {table_ids}")
    print(f"  room_id:    {room_id}")
    print(f"  turn_time:  {turn_time}")
    print(f"  ra_id:      {ra_id}")

    payload = {
        "reservation": {
            "error_override":    False,
            "locale":            "en",
            "primary_guest_id":  guest_id,
            "guest_count":       TEST_PAX,
            "notes":             "",
            "first_name":        USER["first_name"],
            "last_name":         USER["last_name"],
            "email":             USER["email"],
            "phone":             "+" + PHONE,
            "table_ids":         slot.get("table_ids", []),
            "deposit":           False,
            "turn_time":         slot.get("turn_time", 90),
            "reservation_type":  "Regular",
            "display_end_time":  False,
            "tag_ids":           None,
            "guest_tag_ids":     None,
        },
        "external_partner_id":          "",
        "payable_fee_id":               None,
        "combination_id":               None,
        "room_id":                      slot.get("room_id"),
        "reservation_date_time":        dt,
        "secure_id":                    None,
        "reservation_availability_id":  slot.get("id"),
        "source_of_reservation":        "widget",
    }

    print(f"  Payload: {json.dumps(payload, indent=2)[:500]}")

    hdrs = {
        **vhdr(),
        "Content-Type":    "application/json",
        "X-Altcha-Token":  altcha_token,
        "idempotency-key": str(uuid.uuid4()),
    }
    r = api("post", f"v2/reservations?recaptchaToken={recaptcha_token}",
            "BOOK", headers=hdrs, json=payload)
    print(f"\n  Status: {r.status_code}")
    try:
        print(f"  Response: {json.dumps(r.json(), indent=2)}")
    except Exception:
        print(f"  Response: {r.text}")

    if r.status_code in (200, 201):
        print("\n  🎉  BOOKING SUCCESS!")
    return r


# ── Main ──────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("REQUESTS BOOKING TEST — CORRECT PAYLOAD")
    print(f"  Date: {TEST_DATE}  Time: {TEST_TIME}  Pax: {TEST_PAX}")
    print(f"  Key: {VENUE_API_KEY[:20]}...")
    print("=" * 60)

    # 1. Venues info
    r = api("get", "venues/info", "venues/info", headers=vhdr())
    venue = r.json().get("venue", {})
    venue_id   = venue.get("id")
    auth_token = venue.get("auth_token")
    print(f"  venue_id={venue_id}  auth_token={auth_token}")

    # 2. ALTCHA
    altcha_token = get_altcha_token()

    # 3. register_domains (both domains like the real widget)
    print("\n[DOMAINS] Registering domains...")
    api("post", f"{venue_id}/register_domains", "register_domains",
        headers={**vhdr(), "Content-Type": "application/json",
                 "X-Altcha-Token": altcha_token},
        json={"domains": ["reservation.umai.io", "umai.io"]})

    # 4. Get slot
    slot = get_slot(altcha_token, TEST_PAX, TEST_DATE, TEST_TIME)
    if not slot:
        print("No slot found — check TEST_DATE/TEST_TIME"); return

    # 5. reCAPTCHA token
    recaptcha_token = get_recaptcha_token()

    # 6. Register guest
    guest_id = register_guest(altcha_token, recaptcha_token)

    # 7. Get fresh reCAPTCHA token for booking (each call needs its own)
    recaptcha_token2 = get_recaptcha_token()

    # 8. Book
    attempt_booking(altcha_token, recaptcha_token2, slot, guest_id, auth_token)

    print("\n" + "=" * 60)


if __name__ == "__main__":
    main()
