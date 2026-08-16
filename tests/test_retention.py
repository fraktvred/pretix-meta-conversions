"""The captured context must not outlive its purpose.

It exists only to report one conversion. Once that has happened — or has become
impossible — the visitor's identifiers are dropped, leaving just the marker that
consent was given.
"""
import datetime
import json
from unittest import mock

import pytest
import requests
from django.utils.timezone import now

from pretix_meta_conversions import signals
from pretix_meta_conversions.capi import META_INFO_KEY
from pretix_meta_conversions.tasks import (
    forget_browser_context, send_conversion_event,
)
from tests.test_tasks import FakeResponse, _with_context


def _ctx(order):
    order.refresh_from_db()
    order.__dict__.pop('meta_info_data', None)
    return (order.meta_info_data or {}).get(META_INFO_KEY, {})


# --- forget_browser_context --------------------------------------------------

@pytest.mark.django_db
def test_forget_drops_identifiers_but_keeps_the_consent_marker(order):
    _with_context(order)
    assert forget_browser_context(order) is True

    ctx = _ctx(order)
    for key in ('ip', 'ua', 'fbp', 'fbc'):
        assert key not in ctx
    # Evidence that the transmission was lawful survives; it is not personal data.
    assert ctx == {'consent': True}


@pytest.mark.django_db
def test_forget_leaves_unrelated_order_metadata_alone(order):
    order.meta_info = json.dumps({
        'contact_form_data': {'email': 'buyer@example.org'},
        META_INFO_KEY: {'consent': True, 'ip': '198.51.100.7'},
    })
    order.save(update_fields=['meta_info'])
    order.__dict__.pop('meta_info_data', None)

    forget_browser_context(order)

    order.refresh_from_db()
    data = json.loads(order.meta_info)
    assert data['contact_form_data'] == {'email': 'buyer@example.org'}


@pytest.mark.django_db
def test_forget_is_idempotent(order):
    _with_context(order)
    assert forget_browser_context(order) is True
    # Nothing left to do, and no pointless write.
    assert forget_browser_context(order) is False


@pytest.mark.django_db
def test_forget_handles_orders_that_were_never_captured(order):
    assert forget_browser_context(order) is False


# --- Cleanup on delivery -----------------------------------------------------

@pytest.mark.django_db
def test_context_is_forgotten_once_reported(order):
    _with_context(order)
    with mock.patch('requests.post', return_value=FakeResponse()):
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')

    assert 'ip' not in _ctx(order)


@pytest.mark.django_db
def test_context_is_forgotten_after_a_permanent_failure(order):
    _with_context(order)
    with mock.patch('requests.post', return_value=FakeResponse(400, text='bad token')):
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')

    # It will never be retried, so it has no remaining purpose either.
    assert 'ip' not in _ctx(order)


@pytest.mark.django_db
def test_context_survives_a_transient_failure(order):
    _with_context(order)
    with mock.patch('requests.post', side_effect=requests.ConnectionError('boom')):
        with pytest.raises(Exception):
            send_conversion_event(order.event.pk, 'ABC12', 'Purchase')

    # The retry still needs it.
    assert _ctx(order)['ip'] == '198.51.100.7'


# --- Periodic backstop -------------------------------------------------------

@pytest.mark.django_db
def test_sweep_clears_orders_that_were_never_reported(order):
    _with_context(order)
    order.datetime = now() - datetime.timedelta(days=30)
    order.save(update_fields=['datetime'])

    signals.forget_stale_context(sender=None)

    assert 'ip' not in _ctx(order)
    assert _ctx(order) == {'consent': True}


@pytest.mark.django_db
def test_sweep_leaves_orders_inside_the_reporting_window(order):
    _with_context(order)
    order.datetime = now() - datetime.timedelta(days=2)
    order.save(update_fields=['datetime'])

    signals.forget_stale_context(sender=None)

    # Still reportable — payment may yet arrive.
    assert _ctx(order)['ip'] == '198.51.100.7'


@pytest.mark.django_db
def test_sweep_is_bounded_per_run(order):
    # A backlog must not turn one cron run into an unbounded scan.
    assert signals.FORGET_BATCH_SIZE > 0
    assert signals.FORGET_AFTER.total_seconds() <= 7 * 24 * 3600
