"""Payload construction for the Meta Conversions API.

Everything in this module is pure: it turns a pretix order plus the browser
context captured at checkout into the JSON body Meta expects. No network, no
settings lookups, no Django request — which keeps the normalisation rules (the
part that is easy to get subtly wrong) directly testable.

Reference: https://developers.facebook.com/docs/marketing-api/conversions-api/
"""
import hashlib
import re
import time
from decimal import Decimal

# Graph API version used to build the endpoint URL. Meta retires versions on a
# rolling ~2 year schedule, so this is exposed as a per-event setting; this is
# only the default. v25.0 was released 2026-02-18.
DEFAULT_API_VERSION = 'v25.0'

GRAPH_HOST = 'https://graph.facebook.com'

# Meta rejects events whose event_time is more than 7 days in the past.
MAX_EVENT_AGE = 7 * 24 * 3600

# Key under which the captured browser context is stored in Order.meta_info.
META_INFO_KEY = 'meta_conversions'

# Fields Meta expects as raw values — hashing them would break matching.
UNHASHED_USER_DATA = ('client_ip_address', 'client_user_agent', 'fbp', 'fbc')

_PUNCT = re.compile(r'[^\w\s]', re.UNICODE)
_WS = re.compile(r'\s+', re.UNICODE)


# --- Normalisation -----------------------------------------------------------
#
# Meta hashes are only useful if both sides normalise identically, so these
# follow Meta's "Customer Information Parameters" rules exactly. Each returns
# the normalised *plaintext* (or None); hashing happens in _put().

def sha256(value):
    """SHA-256 hex digest of a non-empty string, else None."""
    if value is None:
        return None
    value = str(value)
    if not value:
        return None
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def norm_email(value):
    return (value or '').strip().lower() or None


def norm_phone(value):
    """Digits only, without country-code prefix symbols or leading zeroes."""
    digits = re.sub(r'\D', '', str(value or ''))
    return digits.lstrip('0') or None


def norm_name(value):
    """Lowercase, punctuation removed. Internal spaces are kept (Meta keeps
    multi-word names such as "van der berg" intact)."""
    value = _PUNCT.sub('', (value or '').lower())
    return _WS.sub(' ', value).strip() or None


def norm_city(value):
    """Lowercase, all punctuation *and* spaces removed."""
    value = _PUNCT.sub('', (value or '').lower())
    return _WS.sub('', value) or None


def norm_zip(value):
    """Lowercase, spaces removed; only the part before a dash (US ZIP+4)."""
    value = _WS.sub('', (value or '').lower())
    return value.split('-')[0] or None


def norm_country(value):
    """Two-letter ISO 3166-1 alpha-2 code, lowercase."""
    value = re.sub(r'[^a-z]', '', str(value or '').lower())
    return value[:2] or None


def norm_state(value):
    """Lowercase, punctuation and spaces removed."""
    value = _PUNCT.sub('', (value or '').lower())
    return _WS.sub('', value) or None


# --- Order helpers -----------------------------------------------------------

def _invoice_address(order):
    """The order's invoice address, or None.

    Django raises RelatedObjectDoesNotExist (a subclass of AttributeError) when
    the one-to-one is absent, so getattr with a default covers both cases.
    """
    return getattr(order, 'invoice_address', None)


def _name_parts(order):
    """(first name, last name) from the invoice address, best effort."""
    ia = _invoice_address(order)
    if not ia:
        return None, None
    parts = ia.name_parts or {}
    given = parts.get('given_name')
    family = parts.get('family_name')
    if given or family:
        return given, family
    # Legacy / free-form schemes only store a single string. Split on the last
    # space: wrong for some naming conventions, but it is what Meta expects and
    # a wrong hash simply fails to match rather than mis-attributing anyone.
    full = parts.get('full_name') or parts.get('_legacy') or ia.name_cached or ''
    full = full.strip()
    if not full or ' ' not in full:
        return (full or None), None
    given, _, family = full.rpartition(' ')
    return given, family


def build_user_data(order, ctx, *, match_email=True, match_extended=False):
    """The `user_data` block: hashed identifiers plus raw browser signals.

    `ctx` is the browser context captured at checkout (see signals.capture).
    Only fields we actually have are included — Meta ignores absent keys but
    rejects empty strings.
    """
    ud = {}

    def _put(key, value):
        digest = sha256(value)
        if digest:
            # Hashed parameters are arrays in current API versions.
            ud[key] = [digest]

    if match_email:
        _put('em', norm_email(order.email))

    if match_extended:
        _put('ph', norm_phone(order.phone))
        first, last = _name_parts(order)
        _put('fn', norm_name(first))
        _put('ln', norm_name(last))
        ia = _invoice_address(order)
        if ia:
            _put('ct', norm_city(ia.city))
            _put('zp', norm_zip(ia.zipcode))
            _put('st', norm_state(ia.state))
            _put('country', norm_country(str(ia.country) if ia.country else None))
        customer = getattr(order, 'customer', None)
        if customer is not None:
            # A stable pseudonymous ID improves match quality across orders.
            _put('external_id', customer.identifier)

    ctx = ctx or {}
    for src, key in (
        ('ip', 'client_ip_address'),
        ('ua', 'client_user_agent'),
        ('fbp', 'fbp'),
        ('fbc', 'fbc'),
    ):
        if ctx.get(src):
            ud[key] = ctx[src]

    return ud


def build_custom_data(order, *, include_contents=False):
    """The `custom_data` block: the conversion value and, optionally, products."""
    total = order.total
    if isinstance(total, Decimal):
        total = float(total)
    data = {
        'currency': (order.event.currency or '').lower(),
        'value': total,
        'order_id': order.code,
    }

    if include_contents:
        contents = {}
        count = 0
        for pos in order.positions.all():
            count += 1
            key = str(pos.item_id)
            if pos.variation_id:
                key = f'{pos.item_id}-{pos.variation_id}'
            price = pos.price
            if isinstance(price, Decimal):
                price = float(price)
            if key in contents:
                contents[key]['quantity'] += 1
            else:
                contents[key] = {'id': key, 'quantity': 1, 'item_price': price}
        if contents:
            data['contents'] = list(contents.values())
            data['content_type'] = 'product'
            data['num_items'] = count

    return data


def event_id_for(order, event_name):
    """Deterministic ID used by Meta to deduplicate against the browser pixel.

    Stable across retries and recomputable by any browser-side integration, so
    a pixel firing the same conversion can pass the identical `eventID` and
    have Meta collapse the two into one conversion. The event slug is included
    because order codes are only unique within an event, while a Meta dataset
    commonly spans several.
    """
    return f'{order.event.slug}.{order.code}.{event_name.lower()}'


def clamp_event_time(event_time, now=None):
    """Meta rejects events older than 7 days; clamp instead of dropping them."""
    now = int(now if now is not None else time.time())
    event_time = int(event_time)
    oldest = now - MAX_EVENT_AGE + 3600  # an hour of headroom for queue delays
    if event_time < oldest:
        return oldest
    if event_time > now:
        return now
    return event_time


def build_event(order, event_name, ctx, *, event_time, event_source_url=None,
                match_email=True, match_extended=False, include_contents=False,
                now=None):
    """A single entry of the Conversions API `data` array.

    `event_time` and `event_source_url` are passed in rather than captured from
    the browser: the first is the order's own timestamp, the second is the same
    shop URL for every order of an event. Neither is worth storing per order.

    Always a `website` event. This plugin only ever reports one thing — a
    consented purchase made in the web shop — and the caller guarantees the
    `client_ip_address` and `client_user_agent` that Meta requires for it.
    """
    ctx = ctx or {}
    event = {
        'event_name': event_name,
        'event_time': clamp_event_time(event_time, now=now),
        'event_id': event_id_for(order, event_name),
        'action_source': 'website',
        'user_data': build_user_data(
            order, ctx, match_email=match_email, match_extended=match_extended,
        ),
        'custom_data': build_custom_data(order, include_contents=include_contents),
    }
    if event_source_url:
        event['event_source_url'] = event_source_url
    return event


def build_payload(events, *, access_token, test_event_code=None):
    """The full request body.

    The access token travels in the body rather than the query string so it
    does not end up in proxy or web-server access logs.
    """
    payload = {'data': events, 'access_token': access_token}
    if test_event_code:
        payload['test_event_code'] = test_event_code
    return payload


def graph_url(dataset_id, api_version=DEFAULT_API_VERSION):
    return f'{GRAPH_HOST}/{api_version}/{dataset_id}/events'
