"""Consent gating, browser-context capture and the conversion triggers."""
import json
from unittest import mock

import pytest
from django.test import RequestFactory

from pretix_meta_conversions import signals
from pretix_meta_conversions.capi import META_INFO_KEY


def _request(configured_event, *, consent=True, cookies=None, post=None):
    """A checkout-confirm POST, the request that creates an order."""
    data = {}
    if consent:
        data[signals.CONSENT_FIELD] = '1'
    data.update(post or {})

    rf = RequestFactory()
    request = rf.post('/testorg/testevent/checkout/confirm/', data)
    request.event = configured_event
    request.organizer = configured_event.organizer
    request.COOKIES.update(cookies or {})
    request.META['REMOTE_ADDR'] = '198.51.100.7'
    request.META['HTTP_USER_AGENT'] = 'Mozilla/5.0'
    return request


# --- Capture -----------------------------------------------------------------

@pytest.mark.django_db
def test_capture_stores_browser_context_with_consent(configured_event):
    request = _request(configured_event, cookies={
        '_fbp': 'fb.1.1700000000000.p1', '_fbc': 'fb.1.1700000000000.c1',
    })
    result = signals.capture_browser_context(sender=configured_event, request=request)

    ctx = result[META_INFO_KEY]
    assert ctx['fbp'] == 'fb.1.1700000000000.p1'
    assert ctx['fbc'] == 'fb.1.1700000000000.c1'
    assert ctx['ip'] == '198.51.100.7'
    assert ctx['ua'] == 'Mozilla/5.0'
    # The order itself records that consent was given.
    assert ctx['consent'] is True


@pytest.mark.django_db
def test_capture_fails_closed_without_consent(configured_event):
    request = _request(configured_event, consent=False, cookies={
        '_fbp': 'fb.1.1700000000000.p1',
    })
    assert signals.capture_browser_context(sender=configured_event, request=request) == {}


@pytest.mark.django_db
def test_capture_fails_closed_on_a_forged_consent_value(configured_event):
    request = _request(configured_event, consent=False, post={
        signals.CONSENT_FIELD: 'yes please',
    })
    assert signals.capture_browser_context(sender=configured_event, request=request) == {}


@pytest.mark.django_db
def test_capture_does_nothing_when_plugin_disabled(event):
    # Enabled flag off: _cfg() refuses even though a request would qualify.
    request = _request(event)
    assert signals.capture_browser_context(sender=event, request=request) == {}


@pytest.mark.django_db
def test_capture_does_nothing_without_credentials(event):
    event.settings.set('meta_conversions_enabled', True)
    request = _request(event)
    assert signals.capture_browser_context(sender=event, request=request) == {}


@pytest.mark.django_db
def test_capture_falls_back_to_the_submitted_click_id(configured_event):
    request = _request(
        configured_event, post={signals.FBC_FIELD: 'fb.1.1700000000000.clickid'},
    )
    ctx = signals.capture_browser_context(
        sender=configured_event, request=request,
    )[META_INFO_KEY]
    assert ctx['fbc'] == 'fb.1.1700000000000.clickid'


@pytest.mark.django_db
def test_pixel_cookie_wins_over_the_submitted_click_id(configured_event):
    request = _request(
        configured_event,
        cookies={'_fbc': 'fb.1.1700000000000.fromcookie'},
        post={signals.FBC_FIELD: 'fb.1.1700000000000.fromform'},
    )
    ctx = signals.capture_browser_context(
        sender=configured_event, request=request,
    )[META_INFO_KEY]
    assert ctx['fbc'] == 'fb.1.1700000000000.fromcookie'


@pytest.mark.django_db
@pytest.mark.parametrize('bogus', [
    'not-an-id',
    '<script>alert(1)</script>',
    'fb.1.abc.xyz',
    'fb.1.1700000000000.' + 'x' * 500,   # unbounded length
    '',
])
def test_malformed_click_ids_are_rejected(configured_event, bogus):
    # These values now arrive as form input, so they are validated before being
    # stored on the order and forwarded to Meta.
    request = _request(configured_event, post={signals.FBC_FIELD: bogus})
    ctx = signals.capture_browser_context(
        sender=configured_event, request=request,
    )[META_INFO_KEY]
    assert 'fbc' not in ctx


@pytest.mark.django_db
def test_malformed_pixel_cookie_is_rejected(configured_event):
    request = _request(configured_event, cookies={'_fbp': 'garbage'})
    ctx = signals.capture_browser_context(
        sender=configured_event, request=request,
    )[META_INFO_KEY]
    assert 'fbp' not in ctx


@pytest.mark.django_db
def test_capture_stores_nothing_derivable(configured_event):
    """Only facts that exist solely in the request are stored.

    The order's timestamp and the shop URL end up in the event Meta receives,
    but pretix already knows both, so capturing them would be duplication —
    and the request URL can carry query parameters we have no business keeping.
    """
    rf = RequestFactory()
    request = rf.post(
        '/testorg/testevent/checkout/confirm/?token=secret',
        {signals.CONSENT_FIELD: '1'},
    )
    request.event = configured_event
    request.META['REMOTE_ADDR'] = '198.51.100.7'
    request.META['HTTP_USER_AGENT'] = 'Mozilla/5.0'

    ctx = signals.capture_browser_context(
        sender=configured_event, request=request,
    )[META_INFO_KEY]

    assert set(ctx) <= {'consent', 'ip', 'ua', 'fbp', 'fbc'}
    assert 'url' not in ctx
    assert 'ts' not in ctx
    assert 'secret' not in json.dumps(ctx)


@pytest.mark.django_db
def test_capture_omits_empty_values(configured_event):
    request = _request(configured_event)  # no _fbp / _fbc anywhere
    ctx = signals.capture_browser_context(
        sender=configured_event, request=request,
    )[META_INFO_KEY]
    assert 'fbp' not in ctx
    assert 'fbc' not in ctx


# --- Triggers ----------------------------------------------------------------

@pytest.mark.django_db
def test_paid_trigger_sends_on_payment_only(order):
    order.event.settings.set('meta_conversions_trigger', 'paid')
    with mock.patch.object(signals.send_conversion_event, 'apply_async') as send:
        signals.on_order_placed(sender=order.event, order=order)
        assert not send.called
        signals.on_order_paid(sender=order.event, order=order)
        send.assert_called_once_with(args=[order.event.pk, 'ABC12', 'Purchase'])


@pytest.mark.django_db
def test_placed_trigger_sends_on_placement_only(order):
    order.event.settings.set('meta_conversions_trigger', 'placed')
    with mock.patch.object(signals.send_conversion_event, 'apply_async') as send:
        signals.on_order_paid(sender=order.event, order=order)
        assert not send.called
        signals.on_order_placed(sender=order.event, order=order)
        send.assert_called_once_with(args=[order.event.pk, 'ABC12', 'Purchase'])


@pytest.mark.django_db
def test_trigger_defaults_to_paid(order):
    with mock.patch.object(signals.send_conversion_event, 'apply_async') as send:
        signals.on_order_paid(sender=order.event, order=order)
        assert send.called


@pytest.mark.django_db
def test_no_trigger_when_disabled(order):
    order.event.settings.set('meta_conversions_enabled', False)
    with mock.patch.object(signals.send_conversion_event, 'apply_async') as send:
        signals.on_order_paid(sender=order.event, order=order)
        assert not send.called


# --- Consent registration & injection ----------------------------------------

@pytest.mark.django_db
def test_registers_a_marketing_cookie_provider(configured_event):
    request = _request(configured_event)
    providers = signals.register_cookies(sender=configured_event, request=request)
    assert len(providers) == 1
    provider = providers[0]
    assert provider.identifier == signals.CONSENT_IDENTIFIER
    from pretix.presale.cookies import UsageClass
    assert UsageClass.MARKETING in provider.usage_classes


@pytest.mark.django_db
def test_no_cookie_provider_when_unconfigured(event):
    assert signals.register_cookies(sender=event, request=_request(event)) == []


@pytest.mark.django_db
def test_head_injects_only_inert_json_and_a_static_script(configured_event):
    request = _request(configured_event, consent=False)
    html = signals.inject_head(sender=configured_event, request=request)

    assert 'application/json' in html
    assert 'consent.js' in html
    # No inline executable JS, so a strict CSP without unsafe-inline still works.
    assert '<script>' not in html
    # Nothing third-party is contacted from the browser at all.
    assert 'facebook' not in html


@pytest.mark.django_db
def test_head_empty_when_unconfigured(event):
    assert signals.inject_head(sender=event, request=_request(event)) == ''


# --- Checkout form fields ----------------------------------------------------

@pytest.mark.django_db
def test_confirm_page_renders_the_hidden_fields(configured_event):
    request = _request(configured_event)
    html = signals.inject_confirm_fields(sender=configured_event, request=request)

    assert f'name="{signals.CONSENT_FIELD}"' in html
    assert f'name="{signals.FBC_FIELD}"' in html
    # Empty until consent.js fills them, so no-JS visitors are never captured.
    assert 'value=""' in html
    assert 'type="hidden"' in html


@pytest.mark.django_db
def test_no_confirm_fields_when_unconfigured(event):
    assert signals.inject_confirm_fields(sender=event, request=_request(event)) == ''
