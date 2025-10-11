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

import hashlib, base64, json, re, time, uuid
from urllib.parse import quote
from datetime import datetime, timedelta
import urllib.request
from curl_cffi.requests import Session
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
import config

# ── Config ────────────────────────────────────────────────────
BASE_URL   = "https://letsumai.com/widget/api"
WIDGET_URL = config.GATEWAY_URL
LIVE_KEY_SOURCE_URL = "https://letsumai.com/e/tQ2dyw"

# Start with the configured key, then bootstrap to the live key if needed.
VENUE_API_KEY = config.UMAI_API_KEY

# Test mode: only watch the configured target dates.
TARGET_DATES = [
    str(date).strip()
    for date in (getattr(config, "TARGET_DATES", None) or ["2026-05-19", "2026-05-31"])
    if str(date).strip()
]
TEST_TIMES = []
TEST_PAX_OPTIONS = list(dict.fromkeys(
    getattr(config, "PAX_PREFERENCES", None) or [4, 6, 8]
))
SLOT_SEARCH_WINDOW_DAYS = getattr(config, "SLOT_SEARCH_WINDOW_DAYS", 15)
SLOT_POLL_INTERVAL_SECONDS = getattr(config, "SLOT_POLL_INTERVAL_SECONDS", 5)
SLOT_CLOSED_PROBE_EVERY = getattr(config, "SLOT_CLOSED_PROBE_EVERY", 6)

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
    "Referer":   WIDGET_URL,
    "User-Agent": UA,
    "Accept":    "application/json",
})


# ── Helpers ───────────────────────────────────────────────────

def api(method, path, label, **kwargs):
    url = path if path.startswith("http") else f"{BASE_URL}/{path}"
    r = getattr(sess, method)(url, **kwargs)
    print(f"  [{label}] {r.status_code}  {url.split('?')[0]}")
    if r.status_code not in (200, 201, 204):
        try:   body = json.dumps(r.json(), indent=2)[:400]
        except: body = r.text[:400]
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


def format_calendar_date(value):
    """Format a date value for the slots/calendar endpoint."""
    if not value:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%d-%m-%Y")
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%d-%m-%Y")
        except Exception:
            continue
    return text


def parse_target_date(value):
    """Parse a YYYY-MM-DD config date, returning None on failure."""
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except Exception:
        return None


def call_widget_authenticatable_type():
    """Mirror the first browser handshake."""
    print("\n[AUTH] Checking widget authenticatable type...")
    return api(
        "get",
        "widget_authenticatable_type",
        "widget_authenticatable_type",
        headers={"API-KEY": VENUE_API_KEY, "VENUE-API-KEY": ""},
    )


def normalize_localized_text(value):
    """Flatten API text fields that may be plain strings or locale dicts."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        parts = []
        for key in ("en", "ms", "default"):
            if value.get(key):
                parts.append(str(value[key]).strip())
        if not parts:
            parts = [str(v).strip() for v in value.values() if v]
        return " ".join(parts)
    if isinstance(value, list):
        return " ".join(normalize_localized_text(item) for item in value if item)
    return str(value).strip()


def parse_slot_response(data):
    """Return the list of slot containers from a /v2/slots response."""
    slots = []
    if isinstance(data, list):
        slots = data
    elif isinstance(data, dict):
        for key in ("slots", "data", "availabilities", "times"):
            if key in data and isinstance(data[key], list) and data[key]:
                slots = data[key]
                break
        if not slots:
            for value in data.values():
                if isinstance(value, list) and value:
                    slots = value
                    break

    if not isinstance(slots, list):
        return []

    real_slots = []
    for slot in slots:
        if not isinstance(slot, dict):
            continue
        ra = slot.get("reservation_availability")
        if isinstance(ra, dict):
            if ra.get("id") == -1:
                continue
            if ra.get("active") is False:
                continue
        real_slots.append(slot)
    return real_slots


def extract_bookable_entries(raw_groups):
    """
    Flatten /v2/slots response into bookable entries with real table_ids.
    Matches fetch_slots.py — only slots inside the slots{} dict count.
    """
    results = []
    groups = raw_groups if isinstance(raw_groups, list) else parse_slot_response(raw_groups)

    for group in groups:
        if not isinstance(group, dict):
            continue

        ra = group.get("reservation_availability") or {}
        if ra.get("id") == -1:
            continue
        if group.get("closed"):
            continue

        ra_name = normalize_localized_text(
            ra.get("localization_name") or ra.get("name") or "Unknown"
        )

        slots_field = group.get("slots")
        if not isinstance(slots_field, dict) or not slots_field:
            continue

        for time_key, entries in slots_field.items():
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue

                spots_open = entry.get("spots_open")
                if isinstance(spots_open, int) and spots_open <= 0:
                    continue

                tables = entry.get("tables") or []
                table_ids = [t["id"] for t in tables if isinstance(t, dict) and t.get("id")]
                if not table_ids:
                    continue

                ra_lower = ra_name.lower()
                if "takeaway" in ra_lower or "take away" in ra_lower:
                    svc_type = "TAKEAWAY"
                elif "dine" in ra_lower:
                    svc_type = "DINE IN"
                else:
                    svc_type = "OTHER"

                room = entry.get("room") or {}
                area = entry.get("room_area") or {}
                results.append({
                    "start_time": str(entry.get("start_time") or time_key),
                    "availability_name": ra_name,
                    "availability_id": ra.get("id"),
                    "service_type": svc_type,
                    "room": room.get("name") or "—",
                    "area": area.get("name") or "—",
                    "table_names": [str(t.get("name", t.get("id", "?"))) for t in tables],
                    "table_ids": table_ids,
                    "spots_open": spots_open,
                    "spots_total": entry.get("spots_total"),
                    "turn_time_min": tables[0].get("turn_time") if tables else None,
                    "reservation_availability_id": (
                        entry.get("reservation_availability_id") or ra.get("id")
                    ),
                    "room_id": area.get("id") or room.get("id"),
                    "_room": room,
                    "_room_area": area,
                    "_tables": tables,
                    "_ra": ra,
                })

    return results


def slot_entry_hhmm(entry):
    return str(entry.get("start_time", ""))[11:16]


def choose_bookable_entry(entries, target_times):
    """Pick a preferred DINE IN bookable entry that has table_ids."""
    if not entries:
        return None

    dine_in = [e for e in entries if e.get("service_type") == "DINE IN"]
    pool = dine_in or [e for e in entries if e.get("service_type") != "TAKEAWAY"]
    if not pool:
        return None

    if isinstance(target_times, (str, bytes)):
        target_times = [target_times]
    target_hhmm_list = [
        normalize_time_label(value)
        for value in (target_times or [])
        if str(value).strip()
    ]

    preferred_area = (getattr(config, "PREFERRED_LOCATION", "") or "").strip().lower()

    if not target_hhmm_list:
        if preferred_area:
            area_match = [
                e for e in pool
                if str(e.get("area", "")).strip().lower() == preferred_area
            ]
            if area_match:
                return area_match[0]
        return pool[0]

    for target_hhmm in target_hhmm_list:
        exact = [e for e in pool if slot_entry_hhmm(e) == target_hhmm]
        if not exact:
            continue
        if preferred_area:
            area_match = [
                e for e in exact
                if str(e.get("area", "")).strip().lower() == preferred_area
            ]
            if area_match:
                return area_match[0]
        return exact[0]

    open_times = sorted(set(slot_entry_hhmm(e) for e in pool))
    print(f"  INFO: Bookable times {open_times} but none match preferred {target_hhmm_list}")
    return None


def print_bookable_entries(entries, header=""):
    ts = datetime.now().strftime("%H:%M:%S")
    label = f" ({header})" if header else ""
    print(f"  [{ts}] Found {len(entries)} bookable slot(s){label}\n")
    print(f"  {'Time':<8} {'Type':<10} {'Session':<22} {'Room':<12} {'Area':<10} {'Open':>5} Tables")
    print(f"  {'-'*80}")
    for entry in sorted(entries, key=lambda e: e.get("start_time", "")):
        print(
            f"  {slot_entry_hhmm(entry):<8} "
            f"{entry.get('service_type', '?'):<10} "
            f"{str(entry.get('availability_name', ''))[:21]:<22} "
            f"{str(entry.get('room', ''))[:11]:<12} "
            f"{str(entry.get('area', ''))[:9]:<10} "
            f"{str(entry.get('spots_open', '?')):>5} "
            f"{', '.join(entry.get('table_names') or [])}"
        )


def bookable_entry_to_time_entry(entry):
    """Convert a fetch_slots-style entry into the booking payload shape."""
    return {
        "start_time": entry["start_time"],
        "spots_open": entry.get("spots_open"),
        "spots_total": entry.get("spots_total"),
        "room": entry.get("_room") or {"name": entry.get("room")},
        "room_area": entry.get("_room_area") or {"name": entry.get("area")},
        "tables": entry.get("_tables") or [
            {"id": tid, "turn_time": entry.get("turn_time_min") or 90}
            for tid in (entry.get("table_ids") or [])
        ],
        "_ra_id": entry.get("reservation_availability_id"),
        "reservation_availability_id": entry.get("reservation_availability_id"),
        "reservation_availability": entry.get("_ra") or {
            "name": entry.get("availability_name", ""),
        },
        "service_type": entry.get("service_type"),
        "table_ids": entry.get("table_ids") or [],
    }


def normalize_api_date(value):
    """Normalize config/API dates to YYYY-MM-DD."""
    parsed = parse_target_date(value)
    if parsed:
        return parsed.strftime("%Y-%m-%d")
    return str(value).strip()


def is_pacing_rule_active(rule):
    """Return True when a pacing rule is exposed as selectable online."""
    if not isinstance(rule, dict):
        return False
    return rule.get("online") is True and rule.get("is_enabled") is True


def extract_pacing_time_options(slot, date):
    """Build time options from reservation_availability.pacings for one date."""
    options = []
    if not isinstance(slot, dict):
        return options

    ra = slot.get("reservation_availability") or {}
    ra_id = ra.get("id")
    if not ra_id or ra_id == -1:
        return options

    date_text = normalize_api_date(date)
    rooms = ra.get("rooms") or []
    default_room = rooms[0] if rooms else {}
    room_areas = ra.get("room_areas") or []
    default_area = room_areas[0] if room_areas else {}

    for pacing in ra.get("pacings") or []:
        if pacing.get("date") != date_text:
            continue
        for rule in pacing.get("rules") or []:
            if not is_pacing_rule_active(rule):
                continue
            hhmm = normalize_time_label(rule.get("time"))
            if not hhmm:
                continue
            guests_limit = rule.get("guests_limit")
            try:
                guests_limit = int(guests_limit)
            except (TypeError, ValueError):
                guests_limit = 1
            options.append({
                "start_time": f"{date_text} {hhmm}:00 +0800",
                "spots_open": guests_limit,
                "spots_total": guests_limit,
                "room": default_room,
                "room_area": default_area,
                "tables": [],
                "reservation_availability": ra,
                "reservation_availability_id": ra_id,
                "_ra_id": ra_id,
                "_from_pacing": True,
                "_pacing_rule": rule,
            })
    return options


def extract_time_options(slots, date=None):
    """Flatten slot containers into a list of actual time options."""
    all_times = []
    for slot in slots:
        if not isinstance(slot, dict):
            continue
        ra = slot.get("reservation_availability", {}) or {}
        ra_id = ra.get("id")
        entries_added = False

        slots_dict = slot.get("slots", {})
        if isinstance(slots_dict, dict):
            for entries in slots_dict.values():
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if isinstance(entry, dict):
                        entry["_ra_id"] = ra_id
                        entry["reservation_availability"] = ra
                        all_times.append(entry)
                        entries_added = True

        if not entries_added:
            for entry in ra.get("times", []) or []:
                if isinstance(entry, dict):
                    entry["_ra_id"] = ra_id
                    entry["reservation_availability"] = ra
                    all_times.append(entry)
                    entries_added = True

        # Rembayung often leaves slots={} and exposes availability via pacings.
        if not entries_added and date:
            all_times.extend(extract_pacing_time_options(slot, date))
    return all_times


def service_mode_label(time_entry):
    """Return a short label: DINE IN / TAKEAWAY / OTHER."""
    if is_dine_in_slot(time_entry) and not is_takeaway_slot(time_entry):
        return "DINE IN"
    if is_takeaway_slot(time_entry):
        return "TAKEAWAY"
    return "OTHER"


def print_time_options(all_times, header=""):
    ts = datetime.now().strftime("%H:%M:%S")
    label = f" ({header})" if header else ""
    print(f"  [{ts}] Found {len(all_times)} time option(s){label}\n")
    print(f"  {'Time':<8} {'SvcMode':<10} {'Room':<14} {'Area':<12} {'Mode':<20} {'Table(s)':<16} {'Open':>5} {'Max':>5}")
    print(f"  {'-'*97}")
    for t in all_times:
        tm = str(t.get("start_time", ""))[11:16]
        svc = service_mode_label(t)
        room = (t.get("room") or {}).get("name", "?")[:13]
        area = (t.get("room_area") or {}).get("name", "?")[:11]
        ra = t.get("reservation_availability") or {}
        mode = normalize_localized_text(ra.get("localization_name") or ra.get("name") or "?")[:19]
        tbls = ",".join(str(tb.get("name", "")) for tb in t.get("tables", []))[:15]
        if not tbls and t.get("_from_pacing"):
            tbls = "pacing"
        open_spots = slot_spots_open(t)
        open_spots_display = open_spots if open_spots is not None else t.get('spots_open', '?')
        open_flag = "  OK" if is_slot_bookable(t) else ""
        print(f"  {tm:<8} {svc:<10} {room:<14} {area:<12} {mode:<20} {tbls:<16} {open_spots_display:>5} {t.get('spots_total', '?'):>5}{open_flag}")


def slot_mode_text(time_entry):
    """Return the normalized slot mode text for a time entry."""
    ra = time_entry.get("reservation_availability") or {}
    parts = [
        normalize_localized_text(ra.get("name", "")),
        normalize_localized_text(ra.get("localization_name", "")),
        normalize_localized_text(ra.get("description", "")),
        normalize_localized_text(ra.get("localization_description", "")),
    ]
    return " ".join(part.lower() for part in parts if part)


def slot_spots_open(time_entry):
    """Return open spots as an int, or None when the API omits the field."""
    value = time_entry.get("spots_open")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def is_slot_bookable(time_entry):
    """Return True when a time entry looks selectable in the widget."""
    if time_entry.get("_from_pacing"):
        return is_pacing_rule_active(time_entry.get("_pacing_rule") or {})

    spots_open = slot_spots_open(time_entry)
    if spots_open is not None:
        if spots_open <= 0:
            return False
    elif time_entry.get("available") is False:
        return False

    ra = time_entry.get("reservation_availability") or {}
    if ra.get("active") is False:
        return False
    if time_entry.get("closed") or time_entry.get("no_availability"):
        return False
    if not time_entry.get("tables"):
        return False
    return True


def is_dine_in_slot(time_entry):
    """Return True when a slot is clearly marked as DINE IN."""
    text = slot_mode_text(time_entry)
    return any(marker in text for marker in ("dine in", "dine-in", "dinein"))


def is_takeaway_slot(time_entry):
    """Return True when a slot is clearly marked as TAKEAWAY."""
    text = slot_mode_text(time_entry)
    return any(marker in text for marker in ("takeaway", "take away"))


def filter_service_mode_slots(all_times):
    """Keep only the slot types we want to book for Rembayung."""
    service_mode = (getattr(config, "REMBAYUNG_SERVICE_MODE", "dine_in") or "dine_in").strip().lower()
    if service_mode == "takeaway":
        takeaway_slots = [t for t in all_times if is_takeaway_slot(t)]
        if takeaway_slots:
            return takeaway_slots
        print("  WARNING: No TAKEAWAY slots found in this response.")
        return []

    # Rembayung often labels dine-in blocks as "All Day" instead of "DINE IN".
    # Prefer explicit dine-in labels, but fall back to any non-takeaway slot.
    explicit_dine_in = [
        t for t in all_times
        if is_dine_in_slot(t) and not is_takeaway_slot(t)
    ]
    if explicit_dine_in:
        return explicit_dine_in

    implicit_dine_in = [t for t in all_times if not is_takeaway_slot(t)]
    if implicit_dine_in:
        return implicit_dine_in

    print("  WARNING: No dine-in slots found in this response.")
    return []


def choose_time_from_options(all_times, target_times):
    """Choose a preferred time from the DINE IN filtered list."""
    dine_in_times = filter_service_mode_slots(all_times)
    if not dine_in_times:
        return None

    print(f"\n  ── DINE IN slots only ({len(dine_in_times)}) ──")
    print_time_options(dine_in_times, header="DINE IN only")

    if isinstance(target_times, (str, bytes)):
        target_times = [target_times]
    target_hhmm_list = [normalize_time_label(value) for value in (target_times or [])]

    available = [t for t in dine_in_times if is_slot_bookable(t)]
    preferred_area = (getattr(config, "PREFERRED_LOCATION", "") or "").strip().lower()

    if not available:
        print("  INFO: All dine-in slots are full or inactive (spots_open = 0).")
        return None

    if not target_hhmm_list:
        # No time preference — take first open slot, prefer the configured area
        preferred = [
            t for t in available
            if preferred_area and (t.get("room_area") or {}).get("name", "").strip().lower() == preferred_area
        ]
        chosen = preferred[0] if preferred else available[0]
        ts = datetime.now().strftime("%H:%M:%S")
        room = (chosen.get("room") or {}).get("name", "?")
        area = (chosen.get("room_area") or {}).get("name", "?")
        print(f"\n  [{ts}] ✅ AUTO-SELECTED (no time filter): {chosen.get('start_time')}  "
              f"Room={room}  Area={area}  Open={chosen.get('spots_open')}")
        return chosen

    for target_hhmm in target_hhmm_list:
        exact = [t for t in available if str(t.get("start_time", ""))[11:16] == target_hhmm]
        if not exact:
            continue
        preferred = [
            t for t in exact
            if preferred_area and (t.get("room_area") or {}).get("name", "").strip().lower() == preferred_area
        ]
        chosen = preferred[0] if preferred else exact[0]
        ts = datetime.now().strftime("%H:%M:%S")
        room = (chosen.get("room") or {}).get("name", "?")
        area = (chosen.get("room_area") or {}).get("name", "?")
        print(f"\n  [{ts}] ✅ MATCHED TIME {target_hhmm}: {chosen.get('start_time')}  "
              f"Room={room}  Area={area}  Open={chosen.get('spots_open')}")
        return chosen

    open_times = [str(t.get("start_time", ""))[11:16] for t in available]
    print(f"  ℹ️  Open DINE IN times found {open_times} but none match preferred {target_hhmm_list}")
    return None


def get_slots_calendar(altcha_token, pax, start_date, end_date):
    """Fetch the calendar overview used to find open dates."""
    start_date = format_calendar_date(start_date)
    end_date = format_calendar_date(end_date)
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"\n[{ts}][CALENDAR] pax={pax}  {start_date} → {end_date}")
    r = api(
        "get",
        f"v2/slots/calendar?party_size={pax}&start_date={start_date}&end_date={end_date}",
        "slots/calendar",
        headers={**vhdr(), "X-Altcha-Token": altcha_token},
    )
    data = r.json()
    # Print a compact date-status summary instead of the full JSON dump
    if isinstance(data, dict):
        for d in sorted(data):
            info = data[d]
            if not isinstance(info, dict):
                continue
            status = []
            if info.get("is_open"):             status.append("open")
            if info.get("fully_reserved"):      status.append("FULL")
            if info.get("no_availability"):     status.append("no-avail")
            if not info.get("within_max_advance", True): status.append("too-far")
            print(f"    {d}: {', '.join(status) if status else 'closed/not open'}")
    return data


def validate_target_dates(target_dates):
    """Return only valid YYYY-MM-DD dates and warn about bad config values."""
    valid = []
    invalid = []
    for value in target_dates:
        text = str(value).strip()
        parsed = parse_target_date(text)
        if parsed and parsed.strftime("%Y-%m-%d") == text:
            valid.append(text)
        else:
            invalid.append(text)
    if invalid:
        print(
            "  WARNING: Invalid TARGET_DATES ignored: "
            f"{', '.join(invalid)} (use YYYY-MM-DD, e.g. June has 30 days max)"
        )
    return valid


def warn_about_target_dates(target_dates):
    """Warn when configured dates are already in the past."""
    today = datetime.now().date()
    past_dates = []
    for value in target_dates:
        parsed = parse_target_date(value)
        if parsed and parsed < today:
            past_dates.append(value)
    if past_dates:
        print(
            "  WARNING: Target date(s) are in the past: "
            f"{', '.join(past_dates)}. Calendar may show 'open' but /v2/slots "
            "will usually return no bookable times."
        )


def summarize_slot_payload(data, date=None):
    """Return a short diagnostic string for a /v2/slots payload."""
    if not isinstance(data, list):
        return f"unexpected payload type: {type(data).__name__}"

    if not data:
        return "empty list"

    slots = parse_slot_response(data)
    entries = extract_time_options(slots, date=date)
    bookable_count = sum(1 for entry in entries if is_slot_bookable(entry))
    pacing_count = sum(1 for entry in entries if entry.get("_from_pacing"))

    return (
        f"containers={len(data)}, parsed={len(slots)}, times={len(entries)}, "
        f"pacing={pacing_count}, bookable={bookable_count}"
    )


def calendar_state_for_date(info):
    """Map a calendar day object to a compact state label."""
    if not isinstance(info, dict):
        return "absent"
    if not info.get("is_open"):
        return "closed"
    if info.get("fully_reserved") or info.get("no_availability"):
        return "full"
    if not info.get("within_max_advance", True):
        return "too-far"
    return "open"


def dates_to_probe(calendar_data, target_dates, open_dates, poll_count):
    """Choose which target dates deserve a /v2/slots lookup this poll."""
    # Always probe configured target dates. Calendar can say "closed" before
    # pacings/slots actually appear, especially right before a release window.
    return list(dict.fromkeys(list(target_dates) + list(open_dates or [])))


def refresh_security_context(altcha_token=None, venue_id=None, force_altcha=False):
    """Refresh ALTCHA and optionally re-register domains after a 403."""
    token = altcha_token
    if force_altcha or not token:
        token = get_altcha_token()
    if venue_id:
        api(
            "post",
            f"{venue_id}/register_domains",
            "register_domains-refresh",
            headers={**vhdr(), "Content-Type": "application/json", "X-Altcha-Token": token},
            json={"domains": ["reservation.umai.io", "umai.io"]},
        )
    return token


def find_candidate_dates(calendar_data, target_dates=None):
    """Return open dates from the calendar response in chronological order."""
    target_dates = set(target_dates or [])
    candidates = []
    if isinstance(calendar_data, dict):
        items = list(calendar_data.items())
        try:
            items.sort(key=lambda kv: kv[0])
        except Exception:
            pass
        for date_str, info in items:
            if not isinstance(info, dict):
                continue
            if target_dates and date_str not in target_dates:
                continue
            if (
                info.get("is_open")
                and info.get("within_max_advance", True)
                and not info.get("fully_reserved", False)
                and not info.get("no_availability", False)
            ):
                candidates.append(date_str)
    return candidates


def get_slot_for_date(altcha_token, pax, date, target_times):
    """Fetch and choose a slot for one specific date."""
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"\n[{ts}][SLOTS] date={date}  pax={pax}")
    r = api("get", f"v2/slots?party_size={pax}&date={date}", "slots",
            headers={**vhdr(), "X-Altcha-Token": altcha_token})
    data = r.json()

    slots = parse_slot_response(data)
    if not slots:
        print("  ⚠️  Slot response is empty or malformed (API returned nothing).")
        return {}

    all_times = extract_time_options(slots, date=date)
    if not all_times:
        print(f"  WARNING: No time entries found inside slot objects ({summarize_slot_payload(data, date=date)}).")
        return {}

    # ── Print EVERY slot the API returned (dine-in + takeaway + other) ──
    print(f"\n  ━━━ ALL SLOTS RETURNED BY API for {date} pax={pax} ━━━")
    print_time_options(all_times, header="ALL types")

    # ── Now filter and pick ──
    chosen = choose_time_from_options(all_times, target_times)
    if chosen:
        return chosen

    dine_in_count = len(filter_service_mode_slots(all_times))
    avail_count   = sum(1 for t in all_times if is_slot_bookable(t))
    print(f"  WARNING: No usable slot chosen  (dine-in found: {dine_in_count}, open spots: {avail_count})")
    return {}


def hydrate_slot_entry(altcha_token, pax, date, time_entry):
    """Try to replace a pacing-only entry with a table-backed slot."""
    if not time_entry.get("_from_pacing"):
        return time_entry

    ra_id = time_entry.get("_ra_id")
    target_hhmm = str(time_entry.get("start_time", ""))[11:16]
    if not ra_id or not target_hhmm:
        return time_entry

    r = sess.get(
        f"{BASE_URL}/v2/slots?party_size={pax}&date={normalize_api_date(date)}"
        f"&reservation_availability_id={ra_id}",
        headers={**vhdr(), "X-Altcha-Token": altcha_token},
    )
    if r.status_code not in (200, 201):
        return time_entry

    slots = parse_slot_response(r.json())
    for entry in extract_time_options(slots, date=date):
        if entry.get("_from_pacing"):
            continue
        if str(entry.get("start_time", ""))[11:16] != target_hhmm:
            continue
        if entry.get("tables"):
            return entry
    return time_entry


def fetch_latest_api_key(silent=False):
    """Fetch the current widget API key from the live source page."""
    if not silent:
        print("\n[KEY] Fetching latest API key from source...")
    try:
        req = urllib.request.Request(
            LIVE_KEY_SOURCE_URL,
            headers={"Cache-Control": "no-cache"},
        )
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
                        print(f"  [KEY] Found API key: {new_key[:20]}...")
                    return new_key
    except Exception as exc:
        if not silent:
            print(f"  [KEY] Failed to fetch API key: {exc}")
    return None


def bootstrap_venue_api_key():
    """Resolve a live key before making API calls."""
    global VENUE_API_KEY

    # First try the configured key silently so we can preserve it if it still works.
    probe = api(
        "get",
        "widget_authenticatable_type",
        "widget_authenticatable_type-probe",
        headers={"API-KEY": VENUE_API_KEY, "VENUE-API-KEY": ""},
    )
    if probe.status_code == 200:
        return VENUE_API_KEY

    latest_key = fetch_latest_api_key()
    if latest_key and latest_key != VENUE_API_KEY:
        VENUE_API_KEY = latest_key
        sess.headers["Referer"] = widget_page_url()
        print(f"  [KEY] Bootstrapped live API key: {VENUE_API_KEY[:20]}...")
        return VENUE_API_KEY

    print("  [KEY] Could not resolve a live Rembayung API key.")
    return None


def refresh_live_api_key(silent=True):
    """Refresh VENUE_API_KEY from the live source if it has rotated."""
    global VENUE_API_KEY
    latest_key = fetch_latest_api_key(silent=silent)
    if latest_key and latest_key != VENUE_API_KEY:
        old_key = VENUE_API_KEY
        VENUE_API_KEY = latest_key
        if not silent:
            print(
                f"  [KEY] API key rotated: {old_key[:20]}... -> {VENUE_API_KEY[:20]}..."
            )
        return True
    return False


WIDGET_SLUG = getattr(config, "WIDGET_SLUG", "rembayung")


def widget_referer_url(date=None, pax=None):
    """Canonical Rembayung widget Referer used on security-gated POSTs."""
    qs = []
    if pax is not None:
        qs.append(f"party_size={pax}")
    if date:
        qs.append(f"date={date}")
    base = f"https://reservation.umai.io/en/widget/{WIDGET_SLUG}"
    if qs:
        return f"{base}?{'&'.join(qs)}"
    return base


def widget_page_url(date=None, pax=None):
    """Backward-compatible alias for the Rembayung widget Referer URL."""
    return widget_referer_url(date=date, pax=pax)


def is_rembayung_widget_ready(driver):
    """Return True when the Rembayung widget page/modal is visibly loaded."""
    try:
        return bool(driver.execute_script("""
            var href = window.location.href || '';
            if (!href.includes('reservation.umai.io')) {
                var modal = document.querySelector(
                    '.ReactModal__Content, .um-widget--modal, #widget-modal, .ReactModalPortal .ReactModal__Content'
                );
                return !!modal;
            }
            var title = document.querySelector('h1.ums-header__venue-name-title');
            if (title && title.textContent.trim().toLowerCase() === 'rembayung') return true;
            return (document.body && document.body.innerText.toLowerCase().includes('rembayung'));
        """))
    except Exception:
        return False


def hijack_reservation_button(driver, api_key):
    """Arm the gateway button to open Rembayung with the live API key."""
    return driver.execute_script("""
        var NEW_KEY = arguments[0];
        var btn = Array.from(document.querySelectorAll('button'))
            .find(function(b) { return (b.innerText || '').includes('Make a reservation'); });
        if (!btn) return 'NOT_FOUND';
        var newBtn = btn.cloneNode(false);
        btn.parentNode.replaceChild(newBtn, btn);
        newBtn.textContent = 'Make a reservation';
        newBtn.addEventListener('click', function(e) {
            e.preventDefault();
            e.stopPropagation();
            if (window.umaiWidget && typeof window.umaiWidget.openWidget === 'function') {
                window.umaiWidget.apiKey = NEW_KEY;
                window.umaiWidget.openWidget();
            }
        });
        return 'HIJACKED';
    """, api_key)


def click_reservation_button(driver):
    """Click the hijacked Make a reservation button."""
    for btn in driver.find_elements(By.TAG_NAME, "button"):
        try:
            if "Make a reservation" in (btn.text or ""):
                driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center'});"
                    "arguments[0].dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true}));",
                    btn,
                )
                return True
        except Exception:
            continue
    return False


def is_rembayung_page_opened(driver):
    """True when the Rembayung widget (not Kantan) is loaded."""
    try:
        current = driver.current_url or ""
        if "reservation.umai.io/en/widget" not in current:
            return False
        if WIDGET_SLUG.lower() not in current.lower():
            title_els = driver.find_elements(By.CSS_SELECTOR, "h1.ums-header__venue-name-title")
            if title_els:
                text = title_els[0].text.strip().lower()
                if text == WIDGET_SLUG.lower():
                    return True
            return WIDGET_SLUG.lower() in (driver.page_source or "").lower()
        return True
    except Exception:
        return False


def wait_for_rembayung_page(driver, timeout=20):
    """Wait for Rembayung widget after gateway button click."""
    print("  [widget] waiting for Rembayung page...")
    deadline = time.time() + timeout
    widget_appeared_at = None
    start = time.time()

    while time.time() < deadline:
        if is_rembayung_page_opened(driver):
            print("  [widget] Rembayung page ready")
            return True

        try:
            src = (driver.page_source or "").lower()
            if "not valid widget api key" in src:
                print("  [widget] invalid API key on page")
                return False

            content_els = driver.find_elements(
                By.CSS_SELECTOR,
                ".ReactModal__Content, .um-widget--modal, header.ums-header",
            )
            if content_els:
                if widget_appeared_at is None:
                    widget_appeared_at = time.time()
                elif time.time() - widget_appeared_at > 1.5:
                    if not is_rembayung_widget_ready(driver):
                        print("  [widget] widget settled but not Rembayung")
                        return False
            else:
                widget_appeared_at = None
                if time.time() - start > 15:
                    print("  [widget] nothing loaded after 15s")
                    return False
        except Exception:
            pass

        time.sleep(0.1)

    print("  [widget] timed out waiting for Rembayung page")
    return False


def open_rembayung_widget(driver, date=None, pax=None):
    """Bypass Cloudflare via kantan gateway, then open Rembayung in-widget."""
    print(f"  [widget] gateway: {WIDGET_URL}")
    driver.get(WIDGET_URL)

    for _ in range(60):
        if driver.execute_script("return document.readyState") == "complete":
            break
        time.sleep(0.25)

    for _ in range(80):
        if driver.execute_script("""
            return Array.from(document.querySelectorAll('button'))
                .some(function(b){ return (b.innerText || '').includes('Make a reservation'); });
        """):
            break
        time.sleep(0.25)
    else:
        raise RuntimeError("Make a reservation button not found on gateway page")

    status = hijack_reservation_button(driver, VENUE_API_KEY)
    print(f"  [widget] button hijack: {status}  key={VENUE_API_KEY[:20]}...")
    if status != "HIJACKED":
        raise RuntimeError("Could not hijack Make a reservation button")

    if not click_reservation_button(driver):
        raise RuntimeError("Could not click Make a reservation button")

    slug_url = widget_referer_url(date=date, pax=pax)
    for _ in range(40):
        current = driver.current_url or ""
        if "restaurants.umai.io" in current:
            print("  [widget] redirected to restaurants.umai.io — loading slug URL instead")
            driver.get(slug_url)
            time.sleep(4)
            break
        if is_rembayung_page_opened(driver) or is_rembayung_widget_ready(driver):
            break
        time.sleep(0.25)

    if not wait_for_rembayung_page(driver, timeout=20):
        print("  [widget] forcing Rembayung slug URL")
        driver.get(slug_url)
        time.sleep(3)
        if not wait_for_rembayung_page(driver, timeout=15):
            raise RuntimeError("Rembayung widget did not load")

    referer = slug_url
    current = driver.current_url or ""
    if "reservation.umai.io/en/widget" in current:
        referer = current.split("#")[0]

    print(f"  [widget] page: {current[:100]}")
    print(f"  [widget] referer: {referer[:100]}")
    return referer


def wait_for_recaptcha(driver, timeout_seconds=40):
    """Wait until grecaptcha.execute is available on the page or in a widget iframe."""
    for _ in range(int(timeout_seconds / 0.5)):
        ready = driver.execute_script("""
            function hasRecaptcha(win) {
                try {
                    return win.grecaptcha && typeof win.grecaptcha.execute === 'function';
                } catch (e) {
                    return false;
                }
            }
            if (hasRecaptcha(window)) return true;
            var frames = document.querySelectorAll('iframe');
            for (var i = 0; i < frames.length; i++) {
                try {
                    if (frames[i].contentWindow && hasRecaptcha(frames[i].contentWindow)) {
                        return true;
                    }
                } catch (e) {}
            }
            return false;
        """)
        if ready:
            return True
        time.sleep(0.5)
    return False


def make_widget_driver(date=None, pax=None):
    """Create a visible browser on the Rembayung widget with grecaptcha ready."""
    opts = ChromeOptions()
    opts.add_argument("--window-size=1280,900")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_argument("--lang=en-US")
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)
    driver = webdriver.Chrome(options=opts)
    driver.execute_cdp_cmd(
        "Page.addScriptToEvaluateOnNewDocument",
        {"source": "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"},
    )
    driver.execute_cdp_cmd("Emulation.setFocusEmulationEnabled", {"enabled": True})

    referer = open_rembayung_widget(driver, date=date, pax=pax)
    driver._widget_referer = referer  # noqa: SLF001 - selenium helper attr

    if not wait_for_recaptcha(driver, timeout_seconds=40):
        raise RuntimeError(
            "grecaptcha not available — keep the Chrome window open on the Rembayung widget"
        )

    time.sleep(2)
    driver.execute_script("window.scrollTo(0, 200);")
    time.sleep(0.5)
    driver.execute_script("window.scrollTo(0, 0);")
    time.sleep(1)
    driver.set_script_timeout(60)
    return driver


def browser_referer(driver):
    """Return the widget page URL to send as Referer on security-gated POSTs."""
    return getattr(driver, "_widget_referer", None) or driver.current_url or widget_page_url()


def solve_recaptcha_in_driver(driver, action="reserve"):
    """Return a fresh reCAPTCHA token from the current browser page."""
    print(f"  Using site key: {RECAPTCHA_SITE_KEY}")
    print(f"  Action: {action}")
    token = driver.execute_async_script("""
        var callback = arguments[arguments.length - 1];
        var siteKey  = arguments[0];
        var action   = arguments[1];
        function hasRecaptcha(win) {
            try {
                return win.grecaptcha && typeof win.grecaptcha.execute === 'function';
            } catch (e) {
                return false;
            }
        }
        function findWindow() {
            if (hasRecaptcha(window)) return window;
            var frames = document.querySelectorAll('iframe');
            for (var i = 0; i < frames.length; i++) {
                try {
                    var win = frames[i].contentWindow;
                    if (win && hasRecaptcha(win)) return win;
                } catch (e) {}
            }
            return null;
        }
        try {
            var win = findWindow();
            if (!win) { callback(''); return; }
            win.grecaptcha.execute(siteKey, {action: action})
                .then(function(t) { callback(t || ''); })
                .catch(function() { callback(''); });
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

def get_slot_from_calendar(altcha_token, pax, calendar_data, target_times, target_dates=None):
    """Fetch the first usable DINE IN slot from a calendar snapshot."""
    candidate_dates = find_candidate_dates(calendar_data, target_dates=target_dates)
    if not candidate_dates:
        print("  ⚠️  No bookable DINE IN dates found in the calendar snapshot.")
        return {}

    print(f"  Calendar dates: {', '.join(candidate_dates[:10])}"
          f"{'...' if len(candidate_dates) > 10 else ''}")

    for candidate_date in candidate_dates:
        print(f"  [DINE IN] Checking date: {candidate_date}")
        chosen = get_slot_for_date(altcha_token, pax, candidate_date, target_times)
        if chosen:
            return chosen

    print("  ⚠️  Calendar showed bookable dates, but no usable slot times were found.")
    return {}


def wait_for_slot(target_dates, target_times, pax_options=None, venue_id=None, monitor_only=False):
    """Poll for an open DINE IN slot.

    Strategy (server-friendly + fast):
    ─────────────────────────────────
    1. Calendar-first: one lightweight /v2/slots/calendar call per poll.
    2. Pax rotation: check one party size per poll instead of all of them.
    3. Only drill into /v2/slots for calendar-open dates every poll.
       Closed dates are rechecked occasionally, not every 2 seconds.
    4. ALTCHA caching: reuse token until < 90 s remain.
    5. 403 / 429 back-off: slow down and refresh ALTCHA + register_domains.
    """
    pax_options = pax_options or TEST_PAX_OPTIONS
    pax_options = list(dict.fromkeys(pax_options))
    target_dates = [str(d).strip() for d in (target_dates or []) if str(d).strip()]
    if not target_dates:
        target_dates = [datetime.now().strftime("%Y-%m-%d")]
    try:
        sorted_dates = sorted(datetime.strptime(d, "%Y-%m-%d").date() for d in target_dates)
        start_dt = sorted_dates[0]
        end_dt = sorted_dates[-1]
    except Exception:
        start_dt = datetime.now().date()
        end_dt = start_dt + timedelta(days=SLOT_SEARCH_WINDOW_DAYS)
    start_date = start_dt.strftime("%d-%m-%Y")
    end_date   = end_dt.strftime("%d-%m-%Y")

    altcha_token    = None
    altcha_expire   = 0.0
    last_key_check  = 0.0
    last_cal_state  = {}
    poll_count      = 0
    base_interval   = SLOT_POLL_INTERVAL_SECONDS
    cur_interval    = base_interval
    security_blocks = 0

    while True:
        poll_count += 1
        now = time.time()
        ts  = datetime.now().strftime("%H:%M:%S")
        pax_choice = pax_options[(poll_count - 1) % len(pax_options)]

        if now - last_key_check >= 60:
            refresh_live_api_key(silent=True)
            last_key_check = now

        if altcha_token is None or now >= altcha_expire - 90:
            try:
                altcha_token  = get_altcha_token()
                altcha_expire = now + 900
                security_blocks = 0
            except Exception as exc:
                print(f"[{ts}] ALTCHA solve failed: {exc} — retrying in {cur_interval}s")
                time.sleep(cur_interval)
                continue

        print(
            f"[{ts}] poll #{poll_count}  pax={pax_choice}  "
            f"dates={', '.join(target_dates)}  interval={cur_interval}s"
        )

        try:
            cal_r = sess.get(
                f"{BASE_URL}/v2/slots/calendar"
                f"?party_size={pax_choice}&start_date={start_date}&end_date={end_date}",
                headers={**vhdr(), "X-Altcha-Token": altcha_token},
            )
        except Exception as exc:
            print(f"  [cal] network error pax={pax_choice}: {exc}")
            time.sleep(cur_interval)
            continue

        if cal_r.status_code in (403, 429):
            security_blocks += 1
            cur_interval = min(max(cur_interval * 2, base_interval * 2), 60)
            print(
                f"  [cal] {cal_r.status_code} blocked — backing off to {cur_interval}s "
                f"(block #{security_blocks})"
            )
            if cal_r.status_code == 403:
                try:
                    altcha_token = refresh_security_context(
                        altcha_token=altcha_token,
                        venue_id=venue_id,
                        force_altcha=True,
                    )
                    altcha_expire = time.time() + 900
                except Exception as exc:
                    print(f"  [cal] security refresh failed: {exc}")
            time.sleep(cur_interval)
            continue

        if cal_r.status_code not in (200, 201):
            print(f"  [cal] {cal_r.status_code} pax={pax_choice}")
            time.sleep(cur_interval)
            continue

        cur_interval = base_interval
        security_blocks = 0

        try:
            calendar_data = cal_r.json()
        except Exception as exc:
            print(f"  [cal] invalid JSON pax={pax_choice}: {exc}")
            time.sleep(cur_interval)
            continue

        new_state = {}
        open_dates = []
        for date_value in target_dates:
            info = calendar_data.get(date_value, {})
            state = calendar_state_for_date(info)
            new_state[date_value] = state
            if state == "open":
                open_dates.append(date_value)

        prev_state = last_cal_state.get(pax_choice, {})
        changed_dates = [d for d in target_dates if new_state.get(d) != prev_state.get(d)]
        if changed_dates or poll_count == 1:
            state_str = "  ".join(f"{d}:{new_state.get(d, '?')}" for d in target_dates)
            print(f"  cal pax={pax_choice}: {state_str}")
        last_cal_state[pax_choice] = new_state

        dates_to_check = dates_to_probe(calendar_data, target_dates, open_dates, poll_count)
        if not dates_to_check:
            print(f"  [slots] skip probe this poll (no calendar-open dates for pax={pax_choice})")
            time.sleep(cur_interval)
            continue

        for candidate_date in dates_to_check:
            try:
                slot_r = sess.get(
                    f"{BASE_URL}/v2/slots?party_size={pax_choice}&date={candidate_date}",
                    headers={**vhdr(), "X-Altcha-Token": altcha_token},
                )
            except Exception as exc:
                print(f"  [slots] network error {candidate_date}: {exc}")
                continue

            if slot_r.status_code in (403, 429):
                security_blocks += 1
                cur_interval = min(max(cur_interval * 2, base_interval * 2), 60)
                print(
                    f"  [slots] {slot_r.status_code} {candidate_date} — "
                    f"backing off to {cur_interval}s (block #{security_blocks})"
                )
                if slot_r.status_code == 403:
                    try:
                        altcha_token = refresh_security_context(
                            altcha_token=altcha_token,
                            venue_id=venue_id,
                            force_altcha=True,
                        )
                        altcha_expire = time.time() + 900
                    except Exception as exc:
                        print(f"  [slots] security refresh failed: {exc}")
                break

            if slot_r.status_code not in (200, 201):
                print(f"  [slots] {slot_r.status_code} {candidate_date}")
                continue

            try:
                data = slot_r.json()
            except Exception:
                print(f"  [slots] invalid JSON {candidate_date}")
                continue

            if monitor_only:
                slots = parse_slot_response(data)
                if not slots:
                    print(
                        f"  [slots] {candidate_date} pax={pax_choice}: no usable containers "
                        f"({summarize_slot_payload(data, date=candidate_date)})"
                    )
                    continue

                all_times = extract_time_options(slots, date=candidate_date)
                if not all_times:
                    print(
                        f"  [slots] {candidate_date} pax={pax_choice}: containers found but "
                        f"no time entries ({summarize_slot_payload(data, date=candidate_date)})"
                    )
                    continue

                print(f"  -- slots {candidate_date} pax={pax_choice} ({len(all_times)} entries) --")
                print_time_options(all_times, header="ALL")

                chosen = choose_time_from_options(all_times, target_times)
                if chosen:
                    ts_found = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    room = (chosen.get("room") or {}).get("name", "?")
                    area = (chosen.get("room_area") or {}).get("name", "?")
                    print(
                        f"\n[{ts_found}] SLOT FOUND -> {chosen.get('start_time')} | "
                        f"pax={pax_choice} | {room}/{area} | "
                        f"open={chosen.get('spots_open')} | {service_mode_label(chosen)}"
                    )
                    return chosen, altcha_token, pax_choice
                continue

            bookable = extract_bookable_entries(data)
            if not bookable:
                slots = parse_slot_response(data)
                pacing_count = len([
                    t for t in extract_time_options(slots, date=candidate_date)
                    if t.get("_from_pacing")
                ])
                hint = f", {pacing_count} pacing-only (not bookable)" if pacing_count else ""
                print(
                    f"  [slots] {candidate_date} pax={pax_choice}: no table-backed slots{hint} "
                    f"({summarize_slot_payload(data, date=candidate_date)})"
                )
                continue

            print(f"  -- bookable slots {candidate_date} pax={pax_choice} ({len(bookable)} entries) --")
            print_bookable_entries(bookable, header=f"{candidate_date} pax={pax_choice}")

            chosen = choose_bookable_entry(bookable, target_times)
            if chosen:
                ts_found = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                print(
                    f"\n[{ts_found}] BOOKABLE SLOT -> {chosen.get('start_time')} | "
                    f"pax={pax_choice} | {chosen.get('room')}/{chosen.get('area')} | "
                    f"open={chosen.get('spots_open')} | tables={chosen.get('table_ids')}"
                )
                return chosen, altcha_token, pax_choice

        ts_end = datetime.now().strftime("%H:%M:%S")
        print(f"[{ts_end}] no matching slot this poll — next check in {cur_interval}s")
        time.sleep(cur_interval)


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

def attempt_booking(altcha_token, recaptcha_token, time_entry, guest_id, auth_token, pax):
    print("\n[BOOK] Submitting reservation...")
    user = get_active_user()
    phone = user_phone(user)

    # time_entry comes from reservation_availability.times[]
    start_time = str(time_entry.get("start_time", ""))  # "2026-05-14 15:00:00 +0800"
    tables     = time_entry.get("tables", [])
    table_ids  = [t["id"] for t in tables]
    room_id    = (time_entry.get("room_area") or {}).get("id") or (time_entry.get("room") or {}).get("id")
    ra         = time_entry.get("reservation_availability") or {}
    turn_time  = tables[0].get("turn_time", 90) if tables else ra.get("running_time") or 90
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
            "guest_count":       pax,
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
    birthday = (user.get("birthday") or "").strip()
    if birthday:
        payload["partner_master_guest_profile"] = {"birthday": birthday}
    return payload


def build_booking_payload(time_entry, primary_guest_id):
    user = get_active_user()
    phone = user_phone(user)
    start_time = str(time_entry.get("start_time", ""))
    tables = time_entry.get("tables", [])
    table_ids = [t["id"] for t in tables if isinstance(t, dict) and t.get("id")]
    if not table_ids:
        table_ids = list(time_entry.get("table_ids") or [])
    room_id = (
        time_entry.get("room_id")
        or (time_entry.get("room_area") or {}).get("id")
        or (time_entry.get("room") or {}).get("id")
    )
    ra = time_entry.get("reservation_availability") or {}
    turn_time = tables[0].get("turn_time", 90) if tables else ra.get("running_time") or 90
    ra_id = time_entry.get("_ra_id") or time_entry.get("reservation_availability_id")
    return {
        "reservation": {
            "error_override": False,
            "locale": "en",
            "primary_guest_id": primary_guest_id,
            "guest_count": None,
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


def browser_submit_guest_and_booking(altcha_token, auth_token, venue_id, time_entry, pax):
    """Use the widget page for the security-gated POSTs."""
    print("\n[BROWSER] Submitting guest + booking inside the widget page...")
    driver = make_widget_driver(
        date=str(time_entry.get("start_time", ""))[:10],
        pax=pax,
    )
    referer = browser_referer(driver)
    try:
        register_domains_result = driver.execute_async_script("""
            var done = arguments[arguments.length - 1];
            var API_KEY = arguments[0];
            var ALTCHA  = arguments[1];
            var VENUE_ID = arguments[2];
            var REFERER = arguments[3];
            fetch('https://letsumai.com/widget/api/' + VENUE_ID + '/register_domains', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Accept': 'application/json',
                    'Origin': 'https://reservation.umai.io',
                    'Referer': REFERER,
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
        """, VENUE_API_KEY, altcha_token, venue_id, referer)
        print(f"  [register_domains] {json.dumps(register_domains_result, indent=2)[:600]}")

        guest_payload = build_guest_payload()
        guest_result = None
        for attempt in range(2):
            time.sleep(1.5)
            guest_token = solve_recaptcha_in_driver(driver, action=RECAPTCHA_ACTION_GUEST)
            if not guest_token:
                print("  [guest] empty reCAPTCHA token")
                continue
            print(f"  [guest payload] {json.dumps(guest_payload, indent=2)}")
            guest_result = driver.execute_async_script("""
                var done = arguments[arguments.length - 1];
                var API_KEY = arguments[0];
                var ALTCHA  = arguments[1];
                var TOKEN   = arguments[2];
                var PAYLOAD = JSON.parse(arguments[3]);
                var REFERER = arguments[4];
                fetch('https://letsumai.com/widget/api/permanent_guests?recaptchaToken=' + encodeURIComponent(TOKEN), {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'Accept': 'application/json',
                        'Origin': 'https://reservation.umai.io',
                        'Referer': REFERER,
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
            """, VENUE_API_KEY, altcha_token, guest_token, json.dumps(guest_payload), referer)
            print(f"  [guest] {json.dumps(guest_result, indent=2)[:600]}")
            if isinstance(guest_result, dict) and guest_result.get("ok"):
                break
            if attempt == 0:
                print("  [guest] security check failed — refreshing widget page and retrying...")
                referer = open_rembayung_widget(
                    driver,
                    date=str(time_entry.get("start_time", ""))[:10],
                    pax=pax,
                )
                driver._widget_referer = referer
                wait_for_recaptcha(driver)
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
        booking_payload["reservation"]["guest_count"] = pax
        print(f"  [booking payload] {json.dumps(booking_payload, indent=2)}")
        booking_result = driver.execute_async_script("""
            var done = arguments[arguments.length - 1];
            var API_KEY = arguments[0];
            var ALTCHA  = arguments[1];
            var TOKEN   = arguments[2];
            var PAYLOAD = JSON.parse(arguments[3]);
            var REFERER = arguments[4];
            fetch('https://letsumai.com/widget/api/v2/reservations?recaptchaToken=' + encodeURIComponent(TOKEN), {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Accept': 'application/json',
                    'Origin': 'https://reservation.umai.io',
                    'Referer': REFERER,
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
        """, VENUE_API_KEY, altcha_token, booking_token, json.dumps(booking_payload), referer)
        print(f"  [booking] {json.dumps(booking_result, indent=2)[:1200]}")
        return {"guest": guest_result, "booking": booking_result}
    finally:
        driver.quit()


# ── Main ──────────────────────────────────────────────────────

def main():
    user = get_active_user()
    phone = user_phone(user)
    monitor_only = getattr(config, "MONITOR_ONLY", False)
    auto_book = getattr(config, "AUTO_BOOK_ON_OPEN", True)
    target_dates = validate_target_dates(TARGET_DATES)
    if not target_dates:
        print("No valid TARGET_DATES in config.py — stopping.")
        return

    # Wire PREFERRED_TIMES from config into the active time filter
    preferred_times = [
        str(t).strip()
        for t in (getattr(config, "PREFERRED_TIMES", None) or [])
        if str(t).strip()
    ]
    active_times = preferred_times or TEST_TIMES

    ts_start = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print("=" * 60)
    print(f"REMBAYUNG BOOKING BOT  started {ts_start}")
    print(f"  Target dates : {', '.join(target_dates)}")
    print(f"  Time filter  : {', '.join(active_times) if active_times else 'ANY open DINE IN slot'}")
    print(f"  Pax options  : {', '.join(map(str, TEST_PAX_OPTIONS))}")
    print(f"  Key          : {VENUE_API_KEY[:20]}...")
    print(f"  User         : {user['first_name']} {user['last_name']} <{user['email']}>")
    print(f"  Phone        : +{phone}")
    print(f"  Auto-book    : {auto_book}")
    print(f"  Monitor only : {monitor_only}")
    warn_about_target_dates(target_dates)
    print("=" * 60)

    # 0. Resolve a live venue key before making any API calls.
    if not bootstrap_venue_api_key():
        print("Could not resolve a live API key — stopping.")
        return

    # 1. Browser-style handshake
    call_widget_authenticatable_type()

    # 2. Venues info
    r = api("get", "venues/info", "venues/info", headers=vhdr())
    venue = r.json().get("venue", {})
    venue_id   = venue.get("id")
    auth_token = venue.get("auth_token")
    print(f"  venue_id={venue_id}  auth_token={auth_token}")

    # 3. ALTCHA
    altcha_token = get_altcha_token()

    # 4. register_domains (both domains like the real widget)
    print("\n[DOMAINS] Registering domains...")
    api("post", f"{venue_id}/register_domains", "register_domains",
        headers={**vhdr(), "Content-Type": "application/json",
                 "X-Altcha-Token": altcha_token},
        json={"domains": ["reservation.umai.io", "umai.io"]})

    # 5. Keep monitoring until a slot opens on one of the target dates.
    slot, altcha_token, chosen_pax = wait_for_slot(
        target_dates, active_times, TEST_PAX_OPTIONS,
        venue_id=venue_id, monitor_only=monitor_only,
    )
    if not slot:
        print("No slot found — check slot availability")
        return
    if monitor_only:
        ts_found = datetime.now().strftime("%H:%M:%S")
        session = (
            slot.get("availability_name")
            or normalize_localized_text((slot.get("reservation_availability") or {}).get("name", ""))
        )
        print(
            f"[{ts_found}] SLOT FOUND — MONITOR_ONLY=True, skipping booking.\n"
            f"  Time: {slot.get('start_time')}  Pax: {chosen_pax}  Session: {session}"
        )
        try:
            import winsound
            for _ in range(3):
                print("\a", end="", flush=True)
                winsound.Beep(1400, 500)
        except Exception:
            for _ in range(3):
                print("\a", end="", flush=True)
        return

    if not auto_book:
        print("AUTO_BOOK_ON_OPEN=False — slot found, skipping booking.")
        return

    table_ids = slot.get("table_ids") or []
    if not table_ids:
        print("Chosen slot has no table_ids (pacing-only) — cannot book. Keep polling.")
        return

    # Re-check the live key just before booking so we use the latest source value.
    refresh_live_api_key(silent=False)

    # 6. Book via fetch_slots hybrid flow (gateway → Rembayung → reCAPTCHA → POST)
    from fetch_slots import attempt_auto_book

    success = attempt_auto_book(altcha_token, slot, auth_token, venue_id, chosen_pax)
    if success:
        print("\n  🎉  BOOKING SUCCESS!")
    else:
        print("\n  Booking rejected — see response above")

    print("\n" + "=" * 60)


if __name__ == "__main__":
    main()
