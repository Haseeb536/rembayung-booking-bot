"""
Hybrid UMAI booking test.
==========================
Use `requests` for the stable read-only setup steps:
  1. venues/info        → auth_token, venue_id
  2. altcha challenge   → solve PoW → verify → X-Altcha-Token
  3. register_domains   → register session
  4. v2/slots           → pick slot → table_ids, room_id, turn_time, availability_id

Use Selenium/browser `fetch()` for the security-gated POSTs:
  5. permanent_guests   → register guest → primary_guest_id
  6. v2/reservations    → actual booking

This keeps the requests part useful while preserving the browser context
for the steps the server is actually checking.
"""

import hashlib, base64, json, re, time, uuid, threading
from urllib.parse import quote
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
TEST_TIME = "15:00"
TEST_PAX  = 3

# The manual browser capture shows the guest POST and booking POST can be tied
# to different reCAPTCHA actions. Keep these configurable so we can match the
# live widget more closely while debugging.
RECAPTCHA_ACTION_GUEST = getattr(config, "RECAPTCHA_ACTION_GUEST", "reserve")
RECAPTCHA_ACTION_BOOKING = getattr(config, "RECAPTCHA_ACTION_BOOKING", "reserve")


def get_active_user():
    """Return the configured user profile we should test with."""
    if not getattr(config, "USERS", None):
        raise RuntimeError("config.USERS is empty")
    user = config.USERS[0]
    required = ("first_name", "last_name", "phone_number", "email")
    missing = [key for key in required if not user.get(key)]
    if missing:
        raise RuntimeError(f"config.USERS[0] is missing required field(s): {', '.join(missing)}")
    return user


def user_phone(user):
    return user.get("phone_country_code", "+60").lstrip("+") + user["phone_number"]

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


def normalize_time_label(value):
    """Normalize `15:00` or `3:00 PM` into `HH:MM`."""
    if not value:
        return ""
    value = str(value).strip()
    if re.fullmatch(r"\d{2}:\d{2}", value):
        return value
    try:
        return time.strftime("%H:%M", time.strptime(value.upper(), "%I:%M %p"))
    except Exception:
        return value


def call_widget_authenticatable_type():
    """Mirror the first browser handshake."""
    print("\n[AUTH] Checking widget authenticatable type...")
    return api(
        "get",
        "widget_authenticatable_type",
        "widget_authenticatable_type",
        headers={"API-KEY": VENUE_API_KEY, "VENUE-API-KEY": ""},
    )


def make_widget_driver(date=None, pax=None):
    """Create a visible browser on the widget page with grecaptcha ready."""
    opts = ChromeOptions()
    opts.add_argument("--window-size=800,600")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)
    driver = webdriver.Chrome(options=opts)
    driver.execute_cdp_cmd(
        "Page.addScriptToEvaluateOnNewDocument",
        {"source": "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"},
    )
    url = WIDGET_URL
    qs = []
    if pax is not None:
        qs.append(f"party_size={pax}")
    if date:
        qs.append(f"date={date}")
    if qs:
        url = f"{url}?{'&'.join(qs)}"
    driver.get(url)
    for _ in range(40):
        ready = driver.execute_script(
            "return typeof grecaptcha !== 'undefined' && "
            "typeof grecaptcha.execute === 'function'"
        )
        if ready:
            break
        time.sleep(0.5)
    time.sleep(3)
    driver.execute_script("window.scrollTo(0, 200);")
    time.sleep(0.5)
    driver.execute_script("window.scrollTo(0, 0);")
    time.sleep(0.5)
    driver.set_script_timeout(30)
    return driver


def solve_recaptcha_in_driver(driver, action="reserve"):
    """Return a fresh reCAPTCHA token from the current browser page."""
    print(f"  Using site key: {RECAPTCHA_SITE_KEY}")
    print(f"  Action: {action}")
    token = driver.execute_async_script("""
        var callback = arguments[arguments.length - 1];
        var siteKey  = arguments[0];
        var action   = arguments[1];
        try {
            grecaptcha.execute(siteKey, {action: action})
                .then(function(t) { callback(t); })
                .catch(function(e) { callback(''); });
        } catch(e) { callback(''); }
    """, RECAPTCHA_SITE_KEY, action)
    token = token or ""
    print(f"  Token ({len(token)} chars): {token[:40]}...")
    return token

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
    driver = make_widget_driver()
    try:
        token = solve_recaptcha_in_driver(driver)
        return {"token": token, "cookies": driver.get_cookies()}
    except Exception as e:
        print(f"  Error: {e}")
        return {"token": "", "cookies": []}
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

    # Actual structure: item["slots"] = {"2026-05-14 11:00:00 +0800": [entry, ...], ...}
    # entry has: start_time, room, tables, spots_open, spots_total, reservation_availability_id
    all_times = []
    for slot in slots:
        ra = slot.get("reservation_availability", {})
        ra_id = ra.get("id")
        slots_dict = slot.get("slots", {})  # dict keyed by datetime string
        for dt_str, entries in slots_dict.items():
            if isinstance(entries, list):
                for e in entries:
                    e["_ra_id"] = ra_id
                all_times.extend(entries)

    print(f"  Found {len(all_times)} time option(s)\n")
    print(f"  {'Time':<8} {'Room':<14} {'Area':<12} {'Table(s)':<16} {'Open':>5} {'Max':>5}")
    print(f"  {'-'*62}")
    for t in all_times:
        tm   = str(t.get("start_time",""))[11:16]
        room = (t.get("room") or {}).get("name","?")[:13]
        area = (t.get("room_area") or {}).get("name","?")[:11]
        tbls = ",".join(str(tb.get("name","")) for tb in t.get("tables",[]))[:15]
        print(f"  {tm:<8} {room:<14} {area:<12} {tbls:<16} {t.get('spots_open','?'):>5} {t.get('spots_total','?'):>5}")

    target_hhmm = normalize_time_label(target_time)

    available = [t for t in all_times if (t.get("spots_open") or 0) > 0]
    exact = [t for t in available if str(t.get("start_time", ""))[11:16] == target_hhmm]
    pool = exact or available

    if pool:
        preferred_area = (getattr(config, "PREFERRED_LOCATION", "") or "Indoor").strip().lower()
        preferred = [
            t for t in pool
            if (t.get("room_area") or {}).get("name", "").strip().lower() == preferred_area
        ]
        chosen = preferred[0] if preferred else pool[0]
        room = (chosen.get("room") or {}).get("name", "?")
        area = (chosen.get("room_area") or {}).get("name", "?")
        print(f"\n  ✅ Auto-selected: {chosen.get('start_time')}  "
              f"Room={room}  Area={area}  "
              f"Open={chosen.get('spots_open')}")
        return chosen

    print("  ⚠️  No slots with open spots — try a different TEST_DATE")
    return {}


# ── Register permanent guest ──────────────────────────────────

def register_guest(altcha_token, recaptcha_token):
    print("\n[GUEST] Registering permanent guest...")
    user = get_active_user()
    phone = user_phone(user)
    payload = {
        "guest": {
            "first_name":    user["first_name"],
            "last_name":     user["last_name"],
            "email":         user["email"],
            "phone":         "+" + phone if not phone.startswith("+") else phone,
            "sign_up_source": "widget",
        }
    }
    if user.get("birthday"):
        payload["partner_master_guest_profile"] = {"birthday": user["birthday"]}
    r = api("post", f"permanent_guests?recaptchaToken={recaptcha_token}",
            "GUEST",
            headers={**vhdr(), "Content-Type": "application/json",
                     "X-Altcha-Token": altcha_token},
            json=payload)
    if r.status_code == 400:
        # Try with empty partner profile, matching older browser captures.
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
    user = get_active_user()
    phone = user_phone(user)

    # time_entry comes from reservation_availability.times[]
    start_time = str(time_entry.get("start_time", ""))  # "2026-05-14 15:00:00 +0800"
    tables     = time_entry.get("tables", [])
    table_ids  = [t["id"] for t in tables]
    room_id    = (time_entry.get("room_area") or {}).get("id") or (time_entry.get("room") or {}).get("id")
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
            "first_name":        user["first_name"],
            "last_name":         user["last_name"],
            "email":             user["email"],
            "phone":             "+" + phone if not phone.startswith("+") else phone,
            "table_ids":         table_ids,
            "deposit":           False,
            "turn_time":         turn_time,
            "reservation_type":  "Regular",
            "display_end_time":  False,
            "tag_ids":           None,
            "guest_tag_ids":     None,
        },
        "external_partner_id":          "",
        "payable_fee_id":               None,
        "combination_id":               None,
        "room_id":                      room_id,
        "reservation_date_time":        start_time,
        "secure_id":                    None,
        "reservation_availability_id":  ra_id,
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


def charging_fees_check(auth_token, altcha_token, time_entry, pax):
    """Mirror the browser's pre-booking charging fees lookup."""
    start_time = str(time_entry.get("start_time", ""))
    encoded_start_time = quote(start_time, safe="")
    path = (
        f"v2/venues/{auth_token}/charging_fees/check"
        f"?auth_token={auth_token}"
        f"&guest_count={pax}"
        f"&start_date_time={encoded_start_time}"
    )
    print("\n[FEES] Checking charging fees...")
    return api(
        "get",
        path,
        "charging_fees/check",
        headers={**vhdr(), "X-Altcha-Token": altcha_token},
    )


def build_guest_payload():
    user = get_active_user()
    phone = user_phone(user)
    payload = {
        "guest": {
            "first_name": user["first_name"],
            "last_name": user["last_name"],
            "email": user["email"],
            "phone": "+" + phone if not phone.startswith("+") else phone,
            "sign_up_source": "widget",
        }
    }
    payload["partner_master_guest_profile"] = {"birthday": user.get("birthday", "")}
    return payload


def build_booking_payload(time_entry, primary_guest_id):
    user = get_active_user()
    phone = user_phone(user)
    start_time = str(time_entry.get("start_time", ""))
    tables = time_entry.get("tables", [])
    table_ids = [t["id"] for t in tables]
    room_id = (time_entry.get("room_area") or {}).get("id") or (time_entry.get("room") or {}).get("id")
    turn_time = tables[0].get("turn_time", 90) if tables else 90
    ra_id = time_entry.get("_ra_id") or time_entry.get("reservation_availability_id")
    return {
        "reservation": {
            "error_override": False,
            "locale": "en",
            "primary_guest_id": primary_guest_id,
            "guest_count": TEST_PAX,
            "notes": "",
            "first_name": user["first_name"],
            "last_name": user["last_name"],
            "email": user["email"],
            "phone": "+" + phone if not phone.startswith("+") else phone,
            "table_ids": table_ids,
            "deposit": False,
            "turn_time": turn_time,
            "reservation_type": "Regular",
            "display_end_time": False,
            "tag_ids": None,
            "guest_tag_ids": None,
        },
        "external_partner_id": "",
        "payable_fee_id": None,
        "combination_id": None,
        "room_id": room_id,
        "reservation_date_time": start_time,
        "secure_id": None,
        "reservation_availability_id": ra_id,
        "source_of_reservation": "widget",
    }


def browser_submit_guest_and_booking(altcha_token, auth_token, venue_id, time_entry):
    """Use the widget page for the security-gated POSTs."""
    print("\n[BROWSER] Submitting guest + booking inside the widget page...")
    driver = make_widget_driver(
        date=str(time_entry.get("start_time", ""))[:10],
        pax=TEST_PAX,
    )
    try:
        # Recreate the browser-side session setup the live widget performs.
        register_domains_result = driver.execute_async_script("""
            var done = arguments[arguments.length - 1];
            var API_KEY = arguments[0];
            var ALTCHA  = arguments[1];
            var VENUE_ID = arguments[2];
            fetch('https://letsumai.com/widget/api/' + VENUE_ID + '/register_domains', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Accept': 'application/json',
                    'VENUE-API-KEY': API_KEY,
                    'X-Altcha-Token': ALTCHA
                },
                body: JSON.stringify({domains: ['reservation.umai.io', 'umai.io']})
            })
            .then(async r => {
                var text = await r.text();
                var data;
                try { data = JSON.parse(text); } catch (e) { data = text; }
                done({status: r.status, ok: r.ok, data: data});
            })
            .catch(e => done({error: e.toString()}));
        """, VENUE_API_KEY, altcha_token, venue_id)
        print(f"  [register_domains] {json.dumps(register_domains_result, indent=2)[:600]}")

        guest_token = solve_recaptcha_in_driver(driver, action=RECAPTCHA_ACTION_GUEST)
        guest_payload = build_guest_payload()
        print(f"  [guest payload] {json.dumps(guest_payload, indent=2)}")
        guest_result = driver.execute_async_script("""
            var done = arguments[arguments.length - 1];
            var API_KEY = arguments[0];
            var ALTCHA  = arguments[1];
            var TOKEN   = arguments[2];
            var PAYLOAD = JSON.parse(arguments[3]);
            fetch('https://letsumai.com/widget/api/permanent_guests?recaptchaToken=' + encodeURIComponent(TOKEN), {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Accept': 'application/json',
                    'VENUE-API-KEY': API_KEY,
                    'X-Altcha-Token': ALTCHA
                },
                body: JSON.stringify(PAYLOAD)
            })
            .then(async r => {
                var text = await r.text();
                var data;
                try { data = JSON.parse(text); } catch (e) { data = text; }
                done({status: r.status, ok: r.ok, data: data});
            })
            .catch(e => done({error: e.toString()}));
        """, VENUE_API_KEY, altcha_token, guest_token, json.dumps(guest_payload))
        print(f"  [guest] {json.dumps(guest_result, indent=2)[:600]}")
        guest_data = guest_result.get("data") if isinstance(guest_result, dict) else {}
        guest_id = None
        master_guest_id = None
        if isinstance(guest_data, dict):
            guest_obj = guest_data.get("guest") or {}
            guest_id = guest_obj.get("id") or guest_data.get("id")
            master_guest_id = (guest_obj.get("master_guest") or {}).get("id")
        print(f"  guest_id:        {guest_id}")
        print(f"  master_guest_id: {master_guest_id}")
        primary_guest_id = master_guest_id or guest_id
        print(f"  primary_guest_id: {primary_guest_id}")
        if not primary_guest_id:
            return {"guest": guest_result, "booking": None}

        booking_token = solve_recaptcha_in_driver(driver, action=RECAPTCHA_ACTION_BOOKING)
        booking_payload = build_booking_payload(time_entry, primary_guest_id)
        print(f"  [booking payload] {json.dumps(booking_payload, indent=2)}")
        booking_result = driver.execute_async_script("""
            var done = arguments[arguments.length - 1];
            var API_KEY = arguments[0];
            var ALTCHA  = arguments[1];
            var TOKEN   = arguments[2];
            var PAYLOAD = JSON.parse(arguments[3]);
            fetch('https://letsumai.com/widget/api/v2/reservations?recaptchaToken=' + encodeURIComponent(TOKEN), {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Accept': 'application/json',
                    'VENUE-API-KEY': API_KEY,
                    'X-Altcha-Token': ALTCHA,
                    'idempotency-key': (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()))
                },
                body: JSON.stringify(PAYLOAD)
            })
            .then(async r => {
                var text = await r.text();
                var data;
                try { data = JSON.parse(text); } catch (e) { data = text; }
                done({status: r.status, ok: r.ok, data: data});
            })
            .catch(e => done({error: e.toString()}));
        """, VENUE_API_KEY, altcha_token, booking_token, json.dumps(booking_payload))
        print(f"  [booking] {json.dumps(booking_result, indent=2)[:1200]}")
        return {"guest": guest_result, "booking": booking_result}
    finally:
        driver.quit()


# ── Main ──────────────────────────────────────────────────────

def main():
    user = get_active_user()
    phone = user_phone(user)
    print("=" * 60)
    print("REQUESTS BOOKING TEST — CORRECT PAYLOAD")
    print(f"  Date: {TEST_DATE}  Time: {TEST_TIME}  Pax: {TEST_PAX}")
    print(f"  Key: {VENUE_API_KEY[:20]}...")
    print(f"  User: {user['first_name']} {user['last_name']} <{user['email']}>")
    print(f"  Phone: +{phone}")
    print("=" * 60)

    # 0. Browser-style handshake
    call_widget_authenticatable_type()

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

    # 5. Security-gated POSTs in browser context
    results = browser_submit_guest_and_booking(altcha_token, auth_token, venue_id, slot)
    guest_result = (results or {}).get("guest")
    booking_result = (results or {}).get("booking")

    if guest_result:
        print(f"\n  Guest HTTP status : {guest_result.get('status')}")
    if booking_result:
        print(f"  Booking HTTP status: {booking_result.get('status')}")
        print(f"  Booking response   : {json.dumps(booking_result.get('data'), indent=2)}")
        if booking_result.get("ok"):
            print("\n  🎉  BOOKING SUCCESS!")
        else:
            print("\n  Booking rejected — see response above")

    print("\n" + "=" * 60)


if __name__ == "__main__":
    main()
