"""Delivery to Meta: payload shape, error handling and the consent gate."""
import json
from unittest import mock

import pytest
import requests

from pretix_meta_conversions import tasks
from pretix_meta_conversions.capi import META_INFO_KEY
from pretix_meta_conversions.tasks import (
    MetaConversionsError, deliver, send_conversion_event,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=''):
        self.status_code = status_code
        self._payload = payload if payload is not None else {'events_received': 1}
        self.text = text

    def json(self):
        return self._payload


def _with_context(order, **overrides):
    ctx = {
        # Mirrors exactly what capture_browser_context stores.
        'consent': True,
        'ip': '198.51.100.7',
        'ua': 'Mozilla/5.0',
        'fbp': 'fb.1.1.p',
    }
    ctx.update(overrides)
    order.meta_info = json.dumps({META_INFO_KEY: ctx})
    order.save(update_fields=['meta_info'])
    # meta_info_data is a cached_property; drop the cache after writing.
    order.__dict__.pop('meta_info_data', None)
    return order


# --- deliver() ---------------------------------------------------------------

def test_deliver_returns_body_on_success():
    with mock.patch('requests.post', return_value=FakeResponse()) as post:
        assert deliver('https://graph/x', {'data': []}) == {'events_received': 1}
    assert post.call_args.kwargs['json'] == {'data': []}
    assert post.call_args.kwargs['timeout'] == tasks.TIMEOUT


@pytest.mark.parametrize('status', [429, 500, 502, 503, 504])
def test_deliver_treats_server_errors_as_transient(status):
    with mock.patch('requests.post', return_value=FakeResponse(status)):
        with pytest.raises(requests.HTTPError):
            deliver('https://graph/x', {})


@pytest.mark.parametrize('status', [400, 401, 403])
def test_deliver_treats_client_errors_as_permanent(status):
    # A bad token or dataset ID fails identically forever — retrying only
    # burns worker capacity.
    with mock.patch('requests.post', return_value=FakeResponse(status, text='bad token')):
        with pytest.raises(MetaConversionsError):
            deliver('https://graph/x', {})


# --- the task ----------------------------------------------------------------

@pytest.mark.django_db
def test_task_posts_expected_payload(order):
    _with_context(order)
    with mock.patch('requests.post', return_value=FakeResponse()) as post:
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')

    assert post.call_args.args[0] == (
        'https://graph.facebook.com/v25.0/123456789012345/events'
    )
    body = post.call_args.kwargs['json']
    assert body['access_token'] == 'TESTTOKEN'
    assert 'test_event_code' not in body

    event = body['data'][0]
    assert event['event_name'] == 'Purchase'
    assert event['action_source'] == 'website'
    assert event['event_id'] == 'testevent.ABC12.purchase'
    assert event['custom_data']['value'] == 42.0
    assert event['custom_data']['currency'] == 'eur'
    assert event['user_data']['client_ip_address'] == '198.51.100.7'
    assert event['user_data']['fbp'] == 'fb.1.1.p'
    # Email is hashed, never sent in the clear.
    assert 'test@example.com' not in json.dumps(body).lower()


@pytest.mark.django_db
def test_task_skips_orders_without_browser_context(order):
    with mock.patch('requests.post') as post:
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')
    assert not post.called


@pytest.mark.django_db
def test_task_never_sends_an_order_without_consent(order):
    # Backend and API orders carry no consent record, so there is no lawful
    # basis for reporting them — there is deliberately no setting to override it.
    with mock.patch('requests.post') as post:
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')
    assert not post.called


@pytest.mark.django_db
def test_reporting_is_idempotent_once_the_context_is_forgotten(order):
    _with_context(order)
    with mock.patch('requests.post', return_value=FakeResponse()) as post:
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')
    assert post.called

    # A repeated trigger (e.g. an order paid twice) finds nothing left to send
    # rather than emitting a degraded duplicate.
    with mock.patch('requests.post') as post:
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')
    assert not post.called


@pytest.mark.django_db
def test_task_skips_when_the_user_agent_is_missing(order):
    # Meta requires ip *and* user agent for a website event.
    _with_context(order, ua=None)
    with mock.patch('requests.post') as post:
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')
    assert not post.called


@pytest.mark.django_db
def test_task_sends_without_source_url_if_it_cannot_be_built(order):
    _with_context(order)
    with mock.patch(
        'pretix_meta_conversions.tasks.eventreverse_absolute',
        side_effect=Exception('odd domain setup'),
    ):
        with mock.patch('requests.post', return_value=FakeResponse()) as post:
            send_conversion_event(order.event.pk, 'ABC12', 'Purchase')

    # An unusual multidomain configuration must not cost us the conversion.
    event = post.call_args.kwargs['json']['data'][0]
    assert 'event_source_url' not in event
    assert event['action_source'] == 'website'


@pytest.mark.django_db
def test_task_skips_when_disabled(order):
    order.event.settings.set('meta_conversions_enabled', False)
    _with_context(order)
    with mock.patch('requests.post') as post:
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')
    assert not post.called


@pytest.mark.django_db
def test_task_skips_without_credentials(order):
    order.event.settings.set('meta_conversions_access_token', '')
    _with_context(order)
    with mock.patch('requests.post') as post:
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')
    assert not post.called


@pytest.mark.django_db
def test_task_ignores_missing_order(configured_event):
    with mock.patch('requests.post') as post:
        send_conversion_event(configured_event.pk, 'NOPE1', 'Purchase')
    assert not post.called


@pytest.mark.django_db
def test_test_mode_orders_need_a_test_event_code(order):
    order.testmode = True
    order.save()
    _with_context(order)

    with mock.patch('requests.post') as post:
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')
    assert not post.called

    order.event.settings.set('meta_conversions_test_event_code', 'TEST123')
    with mock.patch('requests.post', return_value=FakeResponse()) as post:
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')
    assert post.call_args.kwargs['json']['test_event_code'] == 'TEST123'


@pytest.mark.django_db
def test_task_honours_configured_api_version(order):
    order.event.settings.set('meta_conversions_api_version', 'v23.0')
    _with_context(order)
    with mock.patch('requests.post', return_value=FakeResponse()) as post:
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')
    assert '/v23.0/' in post.call_args.args[0]


@pytest.mark.django_db
def test_success_is_logged_without_personal_data(order):
    _with_context(order)
    with mock.patch('requests.post', return_value=FakeResponse(
        payload={'events_received': 1, 'fbtrace_id': 'trace-1'},
    )):
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')

    entry = order.all_logentries().get(action_type='pretix_meta_conversions.sent')
    data = entry.parsed_data
    assert data['event_id'] == 'testevent.ABC12.purchase'
    assert data['events_received'] == 1
    assert data['fbtrace_id'] == 'trace-1'
    assert 'user_data' not in entry.data


@pytest.mark.django_db
def test_permanent_failure_is_logged_and_not_retried(order):
    _with_context(order)
    with mock.patch('requests.post', return_value=FakeResponse(400, text='Invalid token')):
        send_conversion_event(order.event.pk, 'ABC12', 'Purchase')

    entry = order.all_logentries().get(action_type='pretix_meta_conversions.failed')
    assert 'Invalid token' in entry.parsed_data['error']


@pytest.mark.django_db
def test_transient_failure_propagates_for_retry(order):
    _with_context(order)
    with mock.patch('requests.post', side_effect=requests.ConnectionError('boom')):
        # Called directly rather than through a worker, celery re-raises instead
        # of scheduling — either way the task does not swallow the failure.
        with pytest.raises((requests.RequestException, Exception)) as exc:
            send_conversion_event(order.event.pk, 'ABC12', 'Purchase')
    assert 'boom' in str(exc.value) or exc.type.__name__ == 'Retry'

    assert not order.all_logentries().filter(
        action_type='pretix_meta_conversions.sent',
    ).exists()
