"""
Test: Direct API booking via browser fetch
==========================================
Opens the Rembayung widget page (reusing just_bypass.py logic),
then fires the booking POST from INSIDE the browser context so all
session cookies, CSRF tokens, and Origin headers are automatically correct.

Usage:
    python test_booking.py
"""

import json
import time
from just_bypass import RembayungBot
import config

# ── Booking parameters ────────────────────────────────────────
TEST_DATE     = config.TARGET_DATES[0] if config.TARGET_DATES else "2026-05-18"
TEST_TIME     = "19:00"   # 24h HH:MM as the API expects
TEST_PAX      = config.PAX_PREFERENCES[0] if config.PAX_PREFERENCES else 4


class BookingTester(RembayungBot):

    # ── Step 1: Solve ALTCHA inside the browser ───────────────

    def solve_altcha_in_browser(self):
        """Run the full ALTCHA challenge→solve→verify flow via browser fetch."""
        self.log("Solving ALTCHA inside browser...", "INFO")
        result = self.driver.execute_async_script("""
            var done = arguments[arguments.length - 1];
            var API_KEY = arguments[0];
            var BASE    = 'https://letsumai.com/widget/api';
            (async () => {
                try {
                    // 1. Get challenge
                    var cr = await fetch(BASE + '/v2/altcha/challenge', {
                        headers: { 'widget-api-key': API_KEY }
                    });
                    var ch = await cr.json();
                    console.log('ALTCHA challenge:', ch);

                    // 2. Solve SHA-256 PoW
                    var enc = new TextEncoder();
                    var solved = null;
                    for (var i = 0; i < 2000000; i++) {
                        var buf = await crypto.subtle.digest('SHA-256', enc.encode(ch.salt + i));
                        var hex = Array.from(new Uint8Array(buf))
                                       .map(b => b.toString(16).padStart(2,'0')).join('');
                        if (hex === ch.challenge) { solved = i; break; }
                    }
                    if (solved === null) { done({ error: 'PoW unsolved after 2M iters' }); return; }
                    console.log('ALTCHA solved at iteration:', solved);

                    // 3. Verify → get token
                    var sol = { algorithm: ch.algorithm, salt: ch.salt, number: solved,
                                challenge: ch.challenge, signature: ch.signature };
                    var vr = await fetch(BASE + '/v2/altcha/verify', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json', 'widget-api-key': API_KEY },
                        body: JSON.stringify({ solution: btoa(JSON.stringify(sol)) })
                    });
                    var vd = await vr.json();
                    console.log('ALTCHA verify response:', vd);
                    done({ token: vd.token, expires_in: vd.expires_in });
                } catch(e) {
                    done({ error: e.toString() });
                }
            })();
        """, config.UMAI_API_KEY)
        return result

    # ── Step 2: Fetch venue auth_token ────────────────────────

    def get_venue_auth_token(self):
        """Grab auth_token from /venues/info endpoint."""
        self.log("Fetching venue info...", "INFO")
        result = self.driver.execute_async_script("""
            var done = arguments[arguments.length - 1];
            fetch('https://letsumai.com/widget/api/venues/info', {
                headers: { 'widget-api-key': arguments[0] }
            })
            .then(r => r.json())
            .then(d => done({ auth_token: d.venue && d.venue.auth_token,
                              venue_id:   d.venue && d.venue.id }))
            .catch(e => done({ error: e.toString() }));
        """, config.UMAI_API_KEY)
        return result

    # ── Step 3: Attempt booking from browser context ──────────

    def attempt_booking(self, altcha_token, auth_token, date, time_slot, pax):
        """POST /v2/reservations from inside the browser (cookies + origin correct)."""
        u = self.user
        phone = u.get("phone_country_code", "+60").lstrip("+") + u["phone_number"]
        payload = {
            "token":            altcha_token,
            "auth_token":       auth_token,
            "date":             date,
            "time":             time_slot,
            "pax":              pax,
            "guest": {
                "first_name":   u["first_name"],
                "last_name":    u["last_name"],
                "email":        u["email"],
                "phone":        phone,
            },
            "special_requests": "",
            "deposit":          {},
        }
        self.log(f"Booking payload: {json.dumps(payload, indent=2)}", "INFO")

        result = self.driver.execute_async_script("""
            var done    = arguments[arguments.length - 1];
            var API_KEY = arguments[0];
            var TOKEN   = arguments[1];
            var PAYLOAD = arguments[2];
            fetch('https://letsumai.com/widget/api/v2/reservations', {
                method: 'POST',
                headers: {
                    'Content-Type':    'application/json',
                    'widget-api-key':  API_KEY,
                    'x-altcha-token':  TOKEN
                },
                body: JSON.stringify(PAYLOAD)
            })
            .then(async r => {
                var text = await r.text();
                var data;
                try { data = JSON.parse(text); } catch { data = text; }
                done({ status: r.status, ok: r.ok, data: data });
            })
            .catch(e => done({ error: e.toString() }));
        """, config.UMAI_API_KEY, altcha_token, payload)
        return result

    # ── Main test flow ────────────────────────────────────────

    def run_test(self):
        self.log("=" * 55, "INFO")
        self.log("BOOKING API TEST", "INFO")
        self.log(f"  Date: {TEST_DATE}  Time: {TEST_TIME}  Pax: {TEST_PAX}", "INFO")
        self.log("=" * 55, "INFO")

        try:
            self.setup_browser()
            self.navigate()
            self.wait_through_cloudflare_queue()

            # Open Rembayung widget
            if not self.swap_api_key():
                self.log("API key swap failed", "ERR")
                return
            self.click_make_reservation()
            if not self.wait_for_rembayung_page(timeout=20):
                self.log("Rembayung page did not open", "ERR")
                return

            self.log("Rembayung page open ✅", "OK")
            time.sleep(1)

            # Step 1: venue auth_token
            venue = self.get_venue_auth_token()
            self.log(f"Venue: {venue}", "INFO")
            auth_token = venue.get("auth_token") if venue else None
            if not auth_token:
                self.log("No auth_token from venue info", "ERR")
                return

            # Step 2: ALTCHA token
            altcha = self.solve_altcha_in_browser()
            self.log(f"ALTCHA: {altcha}", "INFO")
            altcha_token = altcha.get("token") if altcha else None
            if not altcha_token:
                self.log(f"ALTCHA failed: {altcha}", "ERR")
                return
            self.log(f"ALTCHA token: {altcha_token[:40]}...", "OK")

            # Step 3: booking
            self.log("-" * 55, "INFO")
            result = self.attempt_booking(altcha_token, auth_token,
                                          TEST_DATE, TEST_TIME, TEST_PAX)
            self.log("-" * 55, "INFO")
            self.log(f"HTTP status : {result.get('status')}", "INFO")
            self.log(f"Response    : {json.dumps(result.get('data'), indent=2)}", "INFO")

            if result.get("ok"):
                self.log("🎉 BOOKING SUCCESS!", "OK")
            else:
                self.log("Booking rejected — see response above", "WARN")

            self.log("Browser open for inspection. Ctrl+C to quit.", "INFO")
            while True:
                time.sleep(10)

        except KeyboardInterrupt:
            self.log("Stopped by user.", "INFO")
        except Exception as e:
            import traceback
            self.log(f"Error: {e}", "ERR")
            traceback.print_exc()
        finally:
            if self.driver:
                try:
                    self.driver.quit()
                except Exception:
                    pass


if __name__ == "__main__":
    tester = BookingTester(config.USERS[0])
    tester.run_test()
