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
        # Swallowed on purpose — the event is still worth sending without an
        # event_source_url — but it is a broken domain configuration, so it is
        # reported as the error it is, with the traceback.
        logger.exception(
            'meta-conversions: could not build the shop URL for %s, sending the event '
            'without event_source_url', event.slug,
        )
        return None

TIMEOUT = 10

# Meta answers with 200 + an error body for some failures, and with 4xx for
# others. Only these are worth retrying; a bad token or dataset ID will fail
# identically forever and would just burn worker capacity.
RETRY_STATUS = (429, 500, 502, 503, 504)


class MetaConversionsError(Exception):
    pass


def describe_event(capi_event, *, url, test_event_code=None):
    """One-line summary of an outgoing event for the debug log.

    Names the `user_data` keys instead of their values: those are the visitor's
    IP address, user agent and hashed contact details, and a log file is not a
    place for them. Which keys are present is what actually answers the
    question people ask here — "why is my match quality low".
    """
    custom = capi_event.get('custom_data') or {}
    user_data = capi_event.get('user_data') or {}
    return (
        'event_name={} event_id={} event_time={} value={} {} contents={} '
        'user_data=[{}] source_url={} url={} test_event_code={}'.format(
            capi_event.get('event_name'),
            capi_event.get('event_id'),
            capi_event.get('event_time'),
            custom.get('value'),
            custom.get('currency'),
            len(custom.get('contents') or []),
            ','.join(sorted(user_data)) or '-',
            capi_event.get('event_source_url') or '-',
            url,
            test_event_code or '-',
        )
    )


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
            logger.debug(
                'meta-conversions: order %s has no identifiers left to forget', order.code,
            )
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
    logger.debug(
        'meta-conversions: forgot [%s] for order %s, kept [%s]',
        ','.join(k for k in IDENTIFYING_KEYS if k in ctx) or '-',
        order.code,
        ','.join(sorted(k for k in ctx if k not in IDENTIFYING_KEYS)) or '-',
    )
    return True


def deliver(url, payload):
    """POST one payload to the Conversions API.

    Returns the decoded response body on success. Raises MetaConversionsError
    for permanent failures and requests.RequestException for transient ones so
    the caller can decide whether to retry.
    """
    logger.debug(
        'meta-conversions: POST %s with %d event(s)', url, len(payload.get('data') or []),
    )
    response = requests.post(
        url,
        json=payload,
        timeout=TIMEOUT,
        headers={
            'Content-Type': 'application/json',
            'User-Agent': f'pretix-meta-conversions/{__version__}',
        },
    )
    # The response body holds no personal data — it is Meta's own receipt
    # (events_received, fbtrace_id) or its complaint — and it is the only place
    # that says *why* an event was rejected, so it is logged in full.
    logger.debug(
        'meta-conversions: Meta answered HTTP %s: %s',
        response.status_code, response.text[:1000],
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
        body = response.json()
    except ValueError:
        return {}
    if isinstance(body, dict) and body.get('error'):
        # Meta answers HTTP 200 with an error body for some failures. The event
        # counts as delivered everywhere else, so this is the only place that
        # ever mentions it.
        logger.error(
            'meta-conversions: Meta accepted the request but reported an error: %s',
            body['error'],
        )
    return body


@app.task(
    base=TransactionAwareProfiledEventTask, bind=True,
    max_retries=5, default_retry_delay=60, acks_late=True, ignore_result=True,
)
def send_conversion_event(self, event, order_code: str, event_name: str):
    """Send one conversion event for an order to the Conversions API.

    Runs after the surrounding database transaction commits (the task base
    class defers it), so the order is guaranteed to be readable here.
    """
    # Every `return` below is a silent decision not to send. Each one says why,
    # because "nothing happened and nothing was logged" is the hardest thing to
    # debug about this plugin.
    logger.debug(
        'meta-conversions: task started for order %s of %s (%s)',
        order_code, event.slug, event_name,
    )

    s = event.settings
    if not s.get('meta_conversions_enabled', as_type=bool):
        logger.debug(
            'meta-conversions: order %s not sent, plugin disabled for %s',
            order_code, event.slug,
        )
        return
    dataset_id = (s.get('meta_conversions_dataset_id') or '').strip()
    access_token = (s.get('meta_conversions_access_token') or '').strip()
    if not dataset_id or not access_token:
        logger.error(
            'meta-conversions: order %s not sent, the plugin is enabled for %s but its '
            'credentials are incomplete (dataset id: %s, access token: %s)',
            order_code, event.slug,
            'set' if dataset_id else 'missing',
            'set' if access_token else 'missing',
        )
        return

    order = event.orders.filter(code=order_code).first()
    if order is None:  # deleted between enqueueing and running
        logger.debug(
            'meta-conversions: order %s of %s no longer exists', order_code, event.slug,
        )
        return

    if order.testmode and not (s.get('meta_conversions_test_event_code') or '').strip():
        # Test-mode orders are not real conversions. They are only forwarded
        # when a test event code is configured, i.e. when the operator is
        # explicitly wiring things up in Meta's Test Events tool.
        logger.debug(
            'meta-conversions: order %s not sent, it is a test-mode order and no test '
            'event code is configured', order_code,
        )
        return

    ctx = (order.meta_info_data or {}).get(META_INFO_KEY) or {}
    if not (ctx.get('ip') and ctx.get('ua')):
        # One gate covering three cases, all of which mean "do not send":
        # no marketing consent was recorded, the order did not come from the web
        # shop, or the conversion was already reported and the identifiers have
        # since been forgotten. Meta also requires both fields for a website
        # event, which is the only kind this plugin sends.
        logger.debug(
            'meta-conversions: order %s not sent, no usable browser context '
            '(consent recorded: %s, stored keys: [%s])',
            order_code, bool(ctx.get('consent')), ','.join(sorted(ctx)) or '-',
        )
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

    logger.debug(
        'meta-conversions: sending order %s: %s',
        order_code,
        describe_event(
            capi_event, url=url, test_event_code=payload.get('test_event_code'),
        ),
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
        attempt = (self.request.retries or 0) + 1
        if attempt > self.max_retries:
            # self.retry() gives up below and the conversion is lost for good,
            # which no other line would ever mention.
            logger.error(
                'meta-conversions: giving up on order %s after %s attempts, the '
                'conversion will not be reported: %s',
                order_code, attempt, exc,
            )
        else:
            logger.warning(
                'meta-conversions: transient failure for order %s, retrying '
                '(attempt %s of %s): %s',
                order_code, attempt, self.max_retries + 1, exc,
            )
        raise self.retry(exc=exc)

    logger.info(
        'meta-conversions: reported %s for order %s (event_id=%s, events_received=%s, '
        'fbtrace_id=%s)',
        event_name, order_code, capi_event['event_id'],
        result.get('events_received'), result.get('fbtrace_id'),
    )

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
