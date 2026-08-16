import json
import logging

import requests
from django.db import transaction
from django.utils.timezone import now
from pretix.base.services.tasks import TransactionAwareProfiledEventTask
from pretix.celery_app import app
from pretix.multidomain.urlreverse import eventreverse_absolute

from . import __version__
from .capi import (
    DEFAULT_API_VERSION, META_INFO_KEY, build_event, build_payload, graph_url,
)

logger = logging.getLogger(__name__)

# Keys of the captured context that identify the visitor. Everything here is
# discarded the moment it has served its purpose; only the consent marker is
# kept, as evidence that the transmission was lawful.
IDENTIFYING_KEYS = ('ip', 'ua', 'fbp', 'fbc')


def _shop_url(event):
    """The event's public shop URL, used as `event_source_url`.

    Deliberately not the page the visitor was on: that would differ per order
    for no benefit, and the confirmation page URL carries the order secret.
    """
    try:
        return eventreverse_absolute(event, 'presale:event.index')
    except Exception:  # unusual domain setups should not cost us the event
        logger.warning('meta-conversions: could not build shop URL for %s', event.slug)
        return None

TIMEOUT = 10

# Meta answers with 200 + an error body for some failures, and with 4xx for
# others. Only these are worth retrying; a bad token or dataset ID will fail
# identically forever and would just burn worker capacity.
RETRY_STATUS = (429, 500, 502, 503, 504)


class MetaConversionsError(Exception):
    pass


def forget_browser_context(order):
    """Drop the visitor's identifiers from an order, keeping the consent marker.

    The captured context exists for exactly one purpose — reporting the
    conversion — so it is removed as soon as that purpose is served or has
    become impossible. Row-locked because this is a read-modify-write of a JSON
    blob that other parts of pretix also touch.
    """
    with transaction.atomic():
        locked = type(order).objects.select_for_update().get(pk=order.pk)
        data = locked.meta_info_data or {}
        ctx = data.get(META_INFO_KEY)
        if not ctx or not any(k in ctx for k in IDENTIFYING_KEYS):
            return False
        remainder = {k: v for k, v in ctx.items() if k not in IDENTIFYING_KEYS}
        if remainder:
            data[META_INFO_KEY] = remainder
        else:
            # Nothing worth keeping — do not leave an empty husk behind.
            del data[META_INFO_KEY]
        locked.meta_info = json.dumps(data)
        locked.save(update_fields=['meta_info'])
    order.meta_info = locked.meta_info
    order.__dict__.pop('meta_info_data', None)
    return True


def deliver(url, payload):
    """POST one payload to the Conversions API.

    Returns the decoded response body on success. Raises MetaConversionsError
    for permanent failures and requests.RequestException for transient ones so
    the caller can decide whether to retry.
    """
    response = requests.post(
        url,
        json=payload,
        timeout=TIMEOUT,
        headers={
            'Content-Type': 'application/json',
            'User-Agent': f'pretix-meta-conversions/{__version__}',
        },
    )
    if response.status_code in RETRY_STATUS:
        # Surfaced as a transient error -> retried by the task.
        raise requests.HTTPError(
            f'Meta returned {response.status_code}', response=response,
        )
    if response.status_code >= 400:
        raise MetaConversionsError(
            f'Meta rejected the event with HTTP {response.status_code}: {response.text[:500]}'
        )
    try:
        return response.json()
    except ValueError:
        return {}


@app.task(
    base=TransactionAwareProfiledEventTask, bind=True,
    max_retries=5, default_retry_delay=60, acks_late=True, ignore_result=True,
)
def send_conversion_event(self, event, order_code: str, event_name: str):
    """Send one conversion event for an order to the Conversions API.

    Runs after the surrounding database transaction commits (the task base
    class defers it), so the order is guaranteed to be readable here.
    """
    s = event.settings
    if not s.get('meta_conversions_enabled', as_type=bool):
        return
    dataset_id = (s.get('meta_conversions_dataset_id') or '').strip()
    access_token = (s.get('meta_conversions_access_token') or '').strip()
    if not dataset_id or not access_token:
        return

    order = event.orders.filter(code=order_code).first()
    if order is None:  # deleted between enqueueing and running
        return

    if order.testmode and not (s.get('meta_conversions_test_event_code') or '').strip():
        # Test-mode orders are not real conversions. They are only forwarded
        # when a test event code is configured, i.e. when the operator is
        # explicitly wiring things up in Meta's Test Events tool.
        return

    ctx = (order.meta_info_data or {}).get(META_INFO_KEY) or {}
    if not (ctx.get('ip') and ctx.get('ua')):
        # One gate covering three cases, all of which mean "do not send":
        # no marketing consent was recorded, the order did not come from the web
        # shop, or the conversion was already reported and the identifiers have
        # since been forgotten. Meta also requires both fields for a website
        # event, which is the only kind this plugin sends.
        return

    capi_event = build_event(
        order, event_name, ctx,
        # pretix already records when the order happened, and the shop URL is
        # the same for every order of an event — neither needs capturing.
        event_time=(order.datetime or now()).timestamp(),
        event_source_url=_shop_url(event),
        match_email=s.get('meta_conversions_match_email', as_type=bool, default=True),
        match_extended=s.get('meta_conversions_match_extended', as_type=bool),
        include_contents=s.get('meta_conversions_send_contents', as_type=bool),
    )
    payload = build_payload(
        [capi_event],
        access_token=access_token,
        test_event_code=(s.get('meta_conversions_test_event_code') or '').strip() or None,
    )
    url = graph_url(
        dataset_id,
        (s.get('meta_conversions_api_version') or '').strip() or DEFAULT_API_VERSION,
    )

    try:
        result = deliver(url, payload)
    except MetaConversionsError as exc:
        logger.error('meta-conversions: %s (order %s)', exc, order_code)
        order.log_action('pretix_meta_conversions.failed', data={
            'event_name': event_name,
            'error': str(exc)[:500],
        })
        # Permanent failure: this will never be retried, so the context has no
        # remaining purpose either.
        forget_browser_context(order)
        return
    except requests.RequestException as exc:
        logger.warning(
            'meta-conversions: transient failure for order %s: %s', order_code, exc,
        )
        raise self.retry(exc=exc)

    # Deliberately logs no hashed identifiers — just enough to reconcile with
    # Meta Events Manager.
    order.log_action('pretix_meta_conversions.sent', data={
        'event_name': event_name,
        'event_id': capi_event['event_id'],
        'action_source': capi_event['action_source'],
        'events_received': result.get('events_received'),
        'fbtrace_id': result.get('fbtrace_id'),
    })

    # Reported — the visitor's identifiers are not needed again.
    forget_browser_context(order)
