"""
Configuration template for the Rembayung Reservation Bot
========================================================
Copy this file to config.py and fill in your own values:

    cp config.example.py config.py

Never commit config.py — it stays local and is listed in .gitignore.
"""

# ─── UMAI Widget Bypass ──────────────────────────────────────
# Venue widget API key (find it on the restaurant's UMAI booking page source)
UMAI_API_KEY = "your-venue-api-key-here"

# Gateway URL — a restaurant widget that always shows "Make a reservation"
GATEWAY_URL = "https://reservation.umai.io/en/widget/kantan-damas"

# ─── User Profiles ───────────────────────────────────────────
USERS = [
    {
        "name": "YourName",
        "first_name": "First",
        "last_name": "Last",
        "phone_country_code": "+60",
        "phone_number": "123456789",
        "email": "you@example.com",
        "birthday": "",
    },
]

# ─── Booking preferences ───────────────────────────────────────
PAX_PREFERENCES = [4, 6, 8]

TARGET_DATES = [
    "2026-06-21",
]

PREFERRED_TIMES = [
    "8:00 PM",
    "8:30 PM",
    "9:00 PM",
]

PAYMENT_METHOD = "Card"
PREFERRED_LOCATION = ""

# ─── Browser ───────────────────────────────────────────────────
HEADLESS = False

# ─── Monitoring / alerts ─────────────────────────────────────
MONITOR_ONLY = False
ALERT_ON_MATCH = True
SLOT_ALERT_WEBHOOK_URL = ""
TELEGRAM_BOT_TOKEN = ""
TELEGRAM_CHAT_ID = ""
TELEGRAM_NOTIFY_ON_SLOT_CHANGE = False
ALERT_COOLDOWN_SECONDS = 900
ALERT_REPEAT_COUNT = 5
ALERT_REPEAT_INTERVAL = 2
