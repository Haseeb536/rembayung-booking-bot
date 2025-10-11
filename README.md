# Rembayung Booking Bot

Hey! 👋 This is a small Python project that helps you **watch for open tables** at [Rembayung](https://reservation.umai.io/) and **book automatically** when a slot you like shows up.

It talks to the UMAI reservation widget API — the same system the restaurant uses on their website — and uses a browser only for the security steps (ALTCHA proof-of-work and reCAPTCHA) that plain HTTP requests can't pass on their own.

> **Heads up:** This is a personal automation tool, not an official product. Use it responsibly, respect the restaurant's booking rules, and don't hammer their servers with aggressive polling.

---

## What it does

- **Monitors** your target dates and preferred dinner times
- **Finds real bookable slots** (with actual table IDs — not just “pacing” hints)
- **Books automatically** when a match appears, or **alerts you** if you only want to watch
- **Rotates party sizes** (e.g. try 8 → 6 → 4) to improve your chances
- **Bootstraps a live API key** from the venue page when the configured key goes stale

---

## How it works (short version)

```
1. Solve ALTCHA  →  get a session token
2. Poll calendar + slots API  →  find an open time you want
3. Open Chrome via a gateway widget  →  swap to Rembayung's API key
4. Solve reCAPTCHA in the browser  →  register guest + create reservation
```

The trickiest part is that UMAI splits “read” calls (slots, calendar) from “write” calls (guest + booking). This bot uses **curl_cffi** for reads and **Selenium** for writes — same pattern as clicking through the real widget.

---

## Quick start

### 1. Clone the repo

```bash
git clone https://github.com/Haseeb536/rembayung-booking-bot.git
cd rembayung-booking-bot
```

### 2. Set up Python

You'll need **Python 3.10+** and **Google Chrome** installed.

```bash
python -m venv venv

# Windows
venv\Scripts\activate

# macOS / Linux
source venv/bin/activate

pip install -r requirements.txt
```

### 3. Configure

```bash
cd Rembayung_bot
copy config.example.py config.py    # Windows
# cp config.example.py config.py  # macOS / Linux
```

Open `config.py` and set:

| Setting | What to put |
|--------|-------------|
| `UMAI_API_KEY` | The venue's widget API key |
| `USERS` | Your name, email, phone |
| `TARGET_DATES` | Dates you want, e.g. `["2026-06-21"]` |
| `PREFERRED_TIMES` | Times you care about, e.g. `["8:00 PM", "8:30 PM"]` |
| `PAX_PREFERENCES` | Party sizes to try, in order |
| `MONITOR_ONLY` | `True` = alert only, `False` = auto-book |

**Never commit `config.py`** — it's gitignored on purpose.

### 4. Run

**Full monitor + auto-book:**

```bash
python rembayung.py
```

**Just scan what's open right now:**

```bash
python fetch_slots.py
python fetch_slots.py --pax 6
python fetch_slots.py --monitor --interval 5
```

**Monitor without booking:**

Set `MONITOR_ONLY = True` in `config.py`, then run `rembayung.py`.

---

## Project layout

```
Rembayung_bot/
├── rembayung.py       # Main bot — poll, match, book
├── fetch_slots.py     # Slot scanner + optional auto-book CLI
├── config.example.py  # Template (copy → config.py)
├── bot.py             # Earlier / alternate entry points
├── just_bypass.py     # Gateway bypass experiments
└── ...
```

---

## Useful flags (`fetch_slots.py`)

| Flag | Description |
|------|-------------|
| `--pax 6` | Scan for a specific party size |
| `--monitor` | Keep polling until slots appear |
| `--interval 5` | Seconds between polls (default: 5) |
| `--json` | Dump raw API response |
| `--auto-book` | Book the best slot when found |

---

## Troubleshooting

| Problem | Things to try |
|---------|----------------|
| `Not a valid widget api key` | Update `UMAI_API_KEY` in `config.py` — the bot also tries to fetch a fresh key automatically |
| `Security check failed` on guest POST | Make sure Chrome stays visible (`HEADLESS = False`) and lands on the Rembayung widget, not the gateway page |
| Slots show in monitor but won't book | Only **table-backed** slots can be booked. Pacing-only times look open but have no tables yet — the bot will keep waiting |
| `422` booking rejected | Slot may have been taken between detection and booking. Run again and consider shorter poll intervals |

---

## Requirements

- Python 3.10+
- Google Chrome + matching ChromeDriver (Selenium 4 usually manages this)
- A stable internet connection
- Your own UMAI guest details in `config.py`

---

## Author

Built by **[Haseeb](https://github.com/Haseeb536)** — feel free to open an issue or star the repo if you find it useful.

---

## Disclaimer

This project is for **educational and personal use**. It is not affiliated with Rembayung, UMAI, or any restaurant. Automated booking may violate a venue's terms of service — check before you run it in production. The authors are not responsible for missed reservations, duplicate bookings, or account issues.
