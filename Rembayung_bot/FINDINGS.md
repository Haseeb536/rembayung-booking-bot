# UMAI Booking System - API Findings

## Summary
Successfully identified and fixed ALTCHA solving in test2.py. Found correct booking endpoint and made progress on API integration.

## Key Findings from test3_output.json

### Working Endpoints ✅
1. `/venues/info` (GET) - Gets venue configuration
   - Status: 200
   - Returns: Complete venue info with pax limits, hours, auth_token, etc.

2. `/v2/altcha/challenge` (GET) - Gets ALTCHA proof-of-work challenge
   - Status: 200
   - Returns: algorithm, salt, challenge, signature

3. `/v2/altcha/verify` (POST) - Verifies ALTCHA solution
   - Status: 200
   - Input: base64-encoded solution JSON
   - Returns: success, token, expires_in

4. `/v2/slots` (GET) - Gets available time slots for a date
   - Status: 200
   - Params: party_size, date
   - Response size: ~473KB (large payload)

5. `/v2/slots/calendar` (GET) - Gets 14-day calendar view
   - Status: 200
   - Params: party_size, start_date, end_date
   - Returns: daily availability status (is_open, fully_reserved, no_availability)

### Booking Endpoint Found! 🎯
- **`/v2/reservations` (POST)** - Make a booking
  - Current Status: 403 Forbidden with "Security check failed"
  - Requires: x-altcha-token header
  - Expected Payload Fields: token, auth_token, date, time, pax, guest{}, special_requests, deposit{}

### Current Issues
1. **403 Forbidden** - "Security check failed. Please refresh the page and try again."
   - Token is being sent correctly in headers
   - Suggests: Additional security validation might be needed (CSRF token, timestamp, signature, etc.)
   - Possible fix: May need to include timestamp, IP validation, or additional request metadata

### Venue Info (Rembayung)
- **ID**: 3183
- **Auth Token**: bqxFCWP3hG9oaYz8zbQytwEz (from venue info response)
- **Hours**: 
  - Mon-Thu, Sat-Sun: 11:00 - 23:00
  - Fri: 15:00 - 23:00
- **Pax Range**: 3-8 people
- **Slot System**: new_system_by_time
- **Deposit Required**: RM10 per person
- **Booking Rules**:
  - Advance booking: 15 days
  - Dining time: 1 hour 45 minutes per booking
  - Table hold: 15 minutes (auto-cancel if late)
  - Payment: Cashless only (card/QR)

### Calendar Status (2026-04-19)
- **2026-04-19**: is_open=true, fully_reserved=false ✅ AVAILABLE!
- **2026-04-20**: is_open=false, fully_reserved=true
- **2026-04-21**: is_open=true, fully_reserved=true
- **2026-05-02**: is_open=false, fully_reserved=true

## ALTCHA Solution Fix ✅
**Problem**: test2.py was using random demo numbers instead of solving the PoW
**Solution**: Implement proper SHA256 iteration:
```
for num in range(max_iters):
    h = SHA256(salt + num)
    if h == target_challenge:
        // Found solution
```
**Result**: Now solves in ~0.04-0.07 seconds

## Next Steps
1. Investigate what additional security headers/tokens may be required for `/v2/reservations`
2. Check if request needs timestamp, IP, or CSRF token
3. Try including additional auth headers (check browser network logs)
4. May need to examine actual browser booking request in dev tools
5. Consider if there's a pre-booking token or session establishment needed

## Files
- `test3.py` - Working monitoring bot (finds availability)
- `test2.py` - Debugging bot (attempting bookings)
- `test3_output.json` - Full API response data from test3.py
- `debug_results.json` - Debug flow from test2.py
