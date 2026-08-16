/*
 * Hands the visitor's marketing consent choice to the checkout form.
 *
 * pretix stores cookie consent in the browser's localStorage, which the server
 * cannot read, and the Conversions API runs entirely on the server. Rather than
 * mirroring that state into a cookie or a session, this fills two hidden fields
 * that the checkout form already carries — so the answer arrives with the very
 * request that creates the order, which is the only moment it is needed.
 *
 * This talks to nobody: no request of its own, no cookie, and the single
 * sessionStorage entry below is written only after consent was granted.
 */
(function () {
    "use strict";

    var configEl = document.getElementById("pretix-meta-conversions-config");
    if (!configEl) return;

    var config;
    try {
        config = JSON.parse(configEl.textContent);
    } catch (e) {
        return;
    }

    // Holds the ad click ID between the landing page and the checkout. The
    // click arrives on a page the checkout never sees, so it has to survive
    // the journey somewhere — and this is the smallest possible somewhere.
    var FBC_KEY = "pretix_meta_conversions_fbc";

    function isGranted(consent) {
        return !!(consent && consent[config.consent_identifier]);
    }

    function readStore(key) {
        try {
            return window.sessionStorage.getItem(key);
        } catch (e) {
            return null;
        }
    }

    function writeStore(key, value) {
        try {
            window.sessionStorage.setItem(key, value);
        } catch (e) { /* private mode: the click ID is simply lost */ }
    }

    function clearStore(key) {
        try {
            window.sessionStorage.removeItem(key);
        } catch (e) { /* nothing to do */ }
    }

    function rememberClickId() {
        var match = /[?&]fbclid=([^&]+)/.exec(window.location.search);
        if (!match) return;
        var id;
        try {
            id = decodeURIComponent(match[1]);
        } catch (e) {
            id = match[1];
        }
        if (!id) return;
        // Meta's own pixel lets a newer click win, so this does too.
        writeStore(FBC_KEY, "fb.1." + Date.now() + "." + id);
    }

    function fill(consent) {
        var granted = isGranted(consent);

        if (granted) {
            rememberClickId();
        } else {
            // Withdrawal drops the click ID as well, not just the flag.
            clearStore(FBC_KEY);
        }

        var consentEl = document.getElementById("pretix-meta-conversions-consent");
        var fbcEl = document.getElementById("pretix-meta-conversions-fbc");
        if (consentEl) consentEl.value = granted ? "1" : "";
        if (fbcEl) fbcEl.value = granted ? (readStore(FBC_KEY) || "") : "";
    }

    function currentConsent() {
        return window.pretix ? window.pretix.cookie_consent : null;
    }

    document.addEventListener("pretix:cookie-consent:change", function (e) {
        fill(e.detail);
    });

    // Deferred scripts run before DOMContentLoaded, so the listener above is in
    // place before pretix announces the consent state. This covers the case
    // where it already ran.
    if (window.pretix && typeof window.pretix.cookie_consent !== "undefined") {
        fill(currentConsent());
    } else {
        fill(null);
    }

    // Final refresh as the order is submitted, in the capture phase so it runs
    // before pretix's own submit handling serialises the form.
    var field = document.getElementById("pretix-meta-conversions-consent");
    if (field && field.form) {
        field.form.addEventListener("submit", function () {
            fill(currentConsent());
        }, true);
    }
})();
