// ============================================================
// UMAI BOOKING CAPTURER - Console Script
// ============================================================
// INSTRUCTIONS:
// 1. Open https://reservation.umai.io/en/widget/rembayung
// 2. Press F12 → Console tab
// 3. Copy & paste THIS ENTIRE SCRIPT below
// 4. Press Enter
// 5. Try to make a booking
// 6. Script will automatically capture everything
// 7. Check console for instructions on what to copy
// ============================================================

(function() {
    'use strict';
    
    console.clear();
    console.log('%c🚀 UMAI BOOKING CAPTURER ACTIVE', 'color: lime; font-size: 16px; font-weight: bold;');
    console.log('%cYour friend can now attempt to book. Everything will be captured automatically!', 'color: yellow; font-weight: bold;');
    
    window.capturedData = {
        bookingRequests: [],
        allRequests: [],
        capturedAt: null
    };

    // ===========================
    // INTERCEPT FETCH
    // ===========================
    const originalFetch = window.fetch;
    window.fetch = function(...args) {
        const [url, options = {}] = args;
        
        // Log all letsumai requests
        if (url.includes('letsumai.com') || url.includes('reservation')) {
            const reqData = {
                timestamp: new Date().toISOString(),
                type: 'FETCH',
                url: url,
                method: options.method || 'GET',
                headers: { ...options.headers },
                body: options.body ? (typeof options.body === 'string' ? JSON.parse(options.body) : options.body) : null,
                response: null
            };
            
            window.capturedData.allRequests.push(reqData);
            
            // Special focus on booking/reservation endpoints
            if (url.includes('reservation') || url.includes('booking')) {
                console.log('%c📍 BOOKING REQUEST DETECTED!', 'color: red; font-weight: bold;');
                console.log('URL:', url);
                console.log('Headers:', options.headers);
                console.log('Body:', options.body);
                
                window.capturedData.bookingRequests.push(reqData);
            }
        }
        
        // Continue fetch and capture response
        return originalFetch.apply(this, args).then(response => {
            const responseClone = response.clone();
            const index = window.capturedData.allRequests.length - 1;
            
            responseClone.text().then(body => {
                if (index >= 0) {
                    window.capturedData.allRequests[index].response = {
                        status: response.status,
                        statusText: response.statusText,
                        body: body.length < 3000 ? body : body.substring(0, 3000)
                    };
                    
                    if (url.includes('reservation') || url.includes('booking')) {
                        console.log('%c📥 BOOKING RESPONSE:', 'color: red; font-weight: bold;');
                        console.log('Status:', response.status);
                        console.log('Body:', body.substring(0, 500));
                    }
                }
            });
            
            return response;
        }).catch(err => {
            console.error('Fetch error:', err);
            return originalFetch.apply(this, args);
        });
    };

    // ===========================
    // HELPER COMMANDS
    // ===========================
    window.showCapture = function() {
        console.log('%c📋 FULL CAPTURED DATA:', 'color: cyan; font-weight: bold;');
        console.table(window.capturedData.bookingRequests);
    };

    window.exportCapture = function() {
        const data = JSON.stringify(window.capturedData, null, 2);
        console.log('%c📤 EXPORT CAPTURE:', 'color: cyan; font-weight: bold;');
        console.log(data);
        
        // Copy to clipboard
        navigator.clipboard.writeText(data).then(() => {
            console.log('%c✅ Full capture copied to clipboard!', 'color: green;');
        });
    };

    window.getBookingDetails = function() {
        if (window.capturedData.bookingRequests.length === 0) {
            console.log('%c❌ No booking requests captured yet', 'color: red;');
            return;
        }
        
        const booking = window.capturedData.bookingRequests[0];
        
        console.log('%c=== BOOKING REQUEST DETAILS ===', 'color: green; font-size: 14px; font-weight: bold;');
        console.log('📍 Endpoint:', booking.url);
        console.log('📤 Method:', booking.method);
        console.log('%cHeaders:', 'color: blue; font-weight: bold;');
        console.table(booking.headers);
        console.log('%cPayload:', 'color: blue; font-weight: bold;');
        console.log(booking.body);
        console.log('%cResponse:', 'color: blue; font-weight: bold;');
        console.log('Status:', booking.response?.status);
        console.log('Body:', booking.response?.body);
    };

    window.getCurl = function() {
        if (window.capturedData.bookingRequests.length === 0) {
            console.log('❌ No booking requests captured');
            return;
        }
        
        const booking = window.capturedData.bookingRequests[0];
        let curl = `curl -X ${booking.method} '${booking.url}'`;
        
        for (const [key, value] of Object.entries(booking.headers || {})) {
            curl += ` \\\n  -H '${key}: ${value}'`;
        }
        
        if (booking.body) {
            curl += ` \\\n  -d '${JSON.stringify(booking.body)}'`;
        }
        
        console.log('%c=== cURL COMMAND ===', 'color: green; font-size: 14px; font-weight: bold;');
        console.log(curl);
        
        navigator.clipboard.writeText(curl).then(() => {
            console.log('%c✅ cURL copied to clipboard!', 'color: green; font-weight: bold;');
        });
    };

    window.getTokens = function() {
        if (window.capturedData.bookingRequests.length === 0) {
            console.log('❌ No booking requests captured');
            return;
        }
        
        const booking = window.capturedData.bookingRequests[0];
        const headers = booking.headers || {};
        
        console.log('%c=== SECURITY TOKENS ===', 'color: orange; font-size: 14px; font-weight: bold;');
        console.log('x-altcha-token:', headers['x-altcha-token'] || 'NOT FOUND');
        console.log('Authorization:', headers['Authorization'] || 'NOT FOUND');
        console.log('X-CSRF-Token:', headers['X-CSRF-Token'] || 'NOT FOUND');
        console.log('Cookie:', document.cookie);
    };

    // ===========================
    // QUICK INFO
    // ===========================
    console.log('%c\n📝 AVAILABLE COMMANDS:\n', 'color: yellow; font-weight: bold;');
    console.log('showCapture()      → Display all captured booking requests');
    console.log('getBookingDetails()→ Show complete booking request details');
    console.log('getTokens()        → Show all security tokens & headers');
    console.log('getCurl()          → Get cURL command (auto-copied)');
    console.log('exportCapture()    → Export all data as JSON (auto-copied)');
    console.log('\n🎯 Just attempt a booking now and one of the above will show you everything!\n');

})();
