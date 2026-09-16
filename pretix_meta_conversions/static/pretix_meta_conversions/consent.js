/*
 * Hands the visitor's marketing consent choice to the checkout form.
 *
 * pretix stores cookie consent in the browser's localStorage, which the server
 * cannot read, and the Conversions API runs entirely on the server. Rather than
 * mirroring that state into a cookie or a session, this fills two hidden fields
 * that the checkout form already carries — so the answer arrives with the very
 * request that creates the order, which is the only moment it is needed.
 *
 * This talks to nobody: no request of its own, no cookie, and the one
 * sessionStorage entry that holds data — the ad click ID — is written only
 * after consent was granted. The debug flag below is the only other thing it
 * stores, and only when an operator explicitly asks for it.
 */
(function () {
    "use strict";

    var configEl = document.getElementById("pretix-meta-conversions-config");
    if (!configEl) return;

    var config;
    try {
        config = JSON.parse(configEl.textContent);
    } catch (e) {
        // The server writes this element; if it cannot be read, the consent
        // bridge is broken for every visitor. Reported unconditionally — the
        // debug flag below is not even readable yet.
        if (window.console && window.console.error) {
            window.console.error("[meta-conversions] could not read the config element:", e);
        }
        return;
    }

    // Manual debugging: add ?meta_conversions_debug=1 to any shop URL and this
    // script narrates what it does in the browser console; ...=0 stops it
    // again. The flag is remembered for the tab, because the interesting part
    // happens several pages later, on the confirmation step.
    var DEBUG_KEY = "pretix_meta_conversions_debug";
    var debug = false;

    function log() {
        if (!debug || !window.console || !window.console.log) return;
        var args = Array.prototype.slice.call(arguments);
        args.unshift("[meta-conversions]");
        window.console.log.apply(window.console, args);
    }

    // Holds the ad click ID between the landing page and the checkout. The
    // click arrives on a page the checkout never sees, so it has to survive
    // the journey somewhere — and this is the smallest possible somewhere.
    var FBC_KEY = "pretix_meta_conversions_fbc";

    function initDebug() {
        if (/[?&]meta_conversions_debug=1(&|$)/.test(window.location.search)) {
            writeStore(DEBUG_KEY, "1");
            debug = true;
        } else if (/[?&]meta_conversions_debug=0(&|$)/.test(window.location.search)) {
            clearStore(DEBUG_KEY);
            debug = false;
        } else {
            debug = readStore(DEBUG_KEY) === "1";
        }
    }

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
        var fbc = "fb.1." + Date.now() + "." + id;
        writeStore(FBC_KEY, fbc);
        log("remembered click ID from fbclid:", fbc);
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
        if (consentEl && !fbcEl && window.console && window.console.error) {
            // One field without the other means the form was rendered
            // incompletely: the consent would arrive with no click ID ever.
            window.console.error(
                "[meta-conversions] the consent field is present but the fbc field is not"
            );
        }
        if (consentEl) consentEl.value = granted ? "1" : "";
        if (fbcEl) fbcEl.value = granted ? (readStore(FBC_KEY) || "") : "";

        // The hidden fields only exist on the confirmation step; everywhere
        // else there is simply nothing to fill, which is not a problem.
        log(
            "consent for", config.consent_identifier, "is", granted ? "granted" : "not granted",
            "| fields on this page:", consentEl ? "yes" : "no",
            "| fbc:", (fbcEl && fbcEl.value) || "(none)"
        );
    }

    function currentConsent() {
        return window.pretix ? window.pretix.cookie_consent : null;
    }

    initDebug();
    log("loaded, config:", config);

    document.addEventListener("pretix:cookie-consent:change", function (e) {
        log("cookie consent changed");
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
            log("checkout form submitted, refreshing the hidden fields");
            fill(currentConsent());
        }, true);
    }
})();
