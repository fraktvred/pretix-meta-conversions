import os


def _consent_js() -> str:
    here = os.path.dirname(__file__)
    path = os.path.join(
        here, '..', 'pretix_meta_conversions', 'static',
        'pretix_meta_conversions', 'consent.js',
    )
    with open(path) as f:
        return f.read()


def test_consent_js_watches_the_pretix_consent_state():
    src = _consent_js()
    assert 'pretix:cookie-consent:change' in src
    assert 'cookie_consent' in src


def test_consent_js_makes_no_requests_and_sets_no_cookie():
    src = _consent_js()
    # The point of the hidden-field design: no endpoint, no cookie, no session.
    assert 'fetch(' not in src
    assert 'XMLHttpRequest' not in src
    assert 'document.cookie' not in src
    assert 'window.localStorage' not in src
    assert 'facebook' not in src.lower()


def test_consent_js_fills_both_hidden_fields():
    src = _consent_js()
    assert 'pretix-meta-conversions-consent' in src
    assert 'pretix-meta-conversions-fbc' in src
    assert 'granted ? "1" : ""' in src


def test_consent_js_clears_the_fields_on_withdrawal():
    src = _consent_js()
    # Both branches must be assigned, or a withdrawn consent would leave a
    # stale "1" in the form.
    assert 'clearStore(FBC_KEY)' in src
    assert 'granted ? (readStore(FBC_KEY) || "") : ""' in src


def test_consent_js_reads_click_id_only_after_consent():
    src = _consent_js()
    body = src.split('function fill(')[1]
    before, _, after = body.partition('if (granted)')
    assert 'rememberClickId()' in after
    assert 'rememberClickId()' not in before


def test_consent_js_refreshes_on_submit_before_pretix_serialises():
    src = _consent_js()
    assert '"submit"' in src
    # Capture phase, so it runs before pretix's own bubbling submit handler.
    assert '}, true)' in src
