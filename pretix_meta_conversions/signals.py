import json
import re
from datetime import timedelta

from django.dispatch import receiver
from django.templatetags.static import static
from django.urls import resolve, reverse
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scopes_disabled
from pretix.base.models import Order
from pretix.base.signals import (
    order_paid, order_placed, periodic_task, register_data_shredders,
)
from pretix.control.signals import nav_event_settings
from pretix.helpers.http import get_client_ip
from pretix.helpers.periodic import minimum_interval
from pretix.presale.cookies import CookieProvider, UsageClass
from pretix.presale.signals import (
    checkout_confirm_page_content, global_html_head, order_meta_from_request,
    register_cookie_providers,
)

from .capi import MAX_EVENT_AGE, META_INFO_KEY
from .tasks import send_conversion_event

# Identifier of this plugin's entry in pretix's cookie-consent framework. Also
# the key consent.js looks for in `window.pretix.cookie_consent`.
CONSENT_IDENTIFIER = 'meta_conversions'

# Hidden fields rendered into the checkout form and filled in by consent.js.
CONSENT_FIELD = 'pretix_meta_conversions_consent'
FBC_FIELD = 'pretix_meta_conversions_fbc'

# Meta's browser/click identifier format: fb.<subdomain index>.<created ms>.<id>
FBC_RE = re.compile(r'^fb\.\d\.\d{1,20}\.[A-Za-z0-9_.\-]{1,400}$')

PURCHASE = 'Purchase'


def _cfg(event):
    """The event's settings store iff the plugin is enabled and configured."""
    if event is None or not hasattr(event, 'settings'):
        return None
    s = event.settings
    if not s.get('meta_conversions_enabled', as_type=bool):
        return None
    if not (s.get('meta_conversions_dataset_id') or '').strip():
        return None
    if not (s.get('meta_conversions_access_token') or '').strip():
        return None
    return s


def _event_from(request, sender):
    event = getattr(request, 'event', None)
    if event is None:
        event = sender
    if event is None or not hasattr(event, 'settings'):
        return None
    return event


# --- Consent bridge ----------------------------------------------------------

@receiver(register_cookie_providers, dispatch_uid='pretix_meta_conversions_cookies')
def register_cookies(sender, request=None, **kwargs):
    """Appear in the cookie banner as a marketing provider.

    Server-side tracking is still tracking: the Conversions API transmits the
    visitor's IP address and hashed contact details to Meta, so it needs the
    same opt-in as the browser pixel.
    """
    event = _event_from(request, sender)
    if not _cfg(event):
        return []
    return [
        CookieProvider(
            identifier=CONSENT_IDENTIFIER,
            provider_name='Meta Conversions API (Facebook)',
            usage_classes=[UsageClass.MARKETING],
            privacy_url='https://www.facebook.com/policy.php',
        )
    ]


@receiver(global_html_head, dispatch_uid='pretix_meta_conversions_head')
def inject_head(sender, request=None, **kwargs):
    """Inject the consent reader.

    This is the only thing this plugin puts in the browser: no third-party
    script, no third-party request, no cookie and no storage of its own beyond
    a single sessionStorage entry for the ad click ID.
    """
    event = _event_from(request, sender)
    if not _cfg(event) or request is None:
        return ''
    config = {'consent_identifier': CONSENT_IDENTIFIER}
    consent_js = static('pretix_meta_conversions/consent.js')
    return mark_safe(
        '<script type="application/json" id="pretix-meta-conversions-config">'
        f'{escape(json.dumps(config))}'
        '</script>'
        f'<script defer src="{escape(consent_js)}"></script>'
    )


@receiver(checkout_confirm_page_content, dispatch_uid='pretix_meta_conversions_confirm')
def inject_confirm_fields(sender, request, **kwargs):
    """Carry the consent choice into the request that creates the order.

    pretix keeps cookie consent in the browser's localStorage, which the server
    cannot read. Rather than mirroring that state into a cookie or the session
    — machinery for transporting a value across time — these hidden fields ride
    along with the very POST that creates the order, which is the single moment
    the answer is actually needed. This signal renders inside the checkout
    form, so consent.js only has to fill the fields in.
    """
    if not _cfg(sender):
        return ''
    return mark_safe(
        f'<input type="hidden" name="{CONSENT_FIELD}" value="" '
        'id="pretix-meta-conversions-consent">'
        f'<input type="hidden" name="{FBC_FIELD}" value="" '
        'id="pretix-meta-conversions-fbc">'
    )


# --- Capture at checkout -----------------------------------------------------

def _valid_meta_id(value):
    """Meta's `fb.<subdomain>.<created ms>.<id>` identifiers, or None.

    These now arrive from the browser as form input, so they are validated
    before they are stored on the order and forwarded to Meta.
    """
    value = (value or '').strip()
    return value if FBC_RE.match(value) else None


@receiver(order_meta_from_request, dispatch_uid='pretix_meta_conversions_capture')
def capture_browser_context(sender, request, **kwargs):
    """Persist the browser context onto the order being created.

    Captured here because these four facts exist *only* in the visitor's
    request and can never be reconstructed afterwards, while the conversion is
    reported later — possibly days later, when the payment confirmation arrives
    from a bank and there is no browser in sight.

    Nothing else is captured. The order's timestamp and the shop URL are also
    part of the event Meta receives, but pretix already knows both, so storing
    them here would be duplication rather than capture.

    Fails closed: no consent field, no capture — and with nothing captured the
    delivery task will not send.
    """
    s = _cfg(sender)
    if not s:
        return {}
    if request.POST.get(CONSENT_FIELD) != '1':
        return {}

    ctx = {
        # Recorded explicitly so the order itself carries the evidence that
        # consent was given, rather than a session flag that is gone afterwards.
        'consent': True,
        # Required by Meta for `action_source: website`, and a primary matching
        # signal. Nothing but the request itself can supply them.
        'ip': get_client_ip(request),
        'ua': request.headers.get('User-Agent'),
        # Set by the Meta pixel if one runs in the shop; absent otherwise.
        'fbp': _valid_meta_id(request.COOKIES.get('_fbp')),
        # The link between an ad click and this order: the pixel's click cookie,
        # else the one consent.js derived from an `fbclid` after consent.
        'fbc': (
            _valid_meta_id(request.COOKIES.get('_fbc'))
            or _valid_meta_id(request.POST.get(FBC_FIELD))
        ),
    }
    return {META_INFO_KEY: {k: v for k, v in ctx.items() if v}}


# --- Conversion triggers -----------------------------------------------------

def _trigger(order, expected):
    s = _cfg(order.event)
    if not s:
        return
    if (s.get('meta_conversions_trigger') or 'paid') != expected:
        return
    send_conversion_event.apply_async(args=[order.event.pk, order.code, PURCHASE])


@receiver(order_placed, dispatch_uid='pretix_meta_conversions_placed')
def on_order_placed(sender, order, **kwargs):
    _trigger(order, 'placed')


@receiver(order_paid, dispatch_uid='pretix_meta_conversions_paid')
def on_order_paid(sender, order, **kwargs):
    _trigger(order, 'paid')


# --- Data protection ---------------------------------------------------------

@receiver(register_data_shredders, dispatch_uid='pretix_meta_conversions_shredder')
def register_shredder(sender, **kwargs):
    from .shredders import MetaConversionsShredder
    return MetaConversionsShredder


# Orders older than this can no longer be reported: Meta rejects events whose
# event_time is more than 7 days old, so the captured context is provably
# useless past that point regardless of what happened to the order.
FORGET_AFTER = timedelta(seconds=MAX_EVENT_AGE)

# Bounded so a large backlog cannot turn one cron run into a long scan. The
# sweep is idempotent and runs at least daily, so it converges.
FORGET_BATCH_SIZE = 500


@receiver(periodic_task, dispatch_uid='pretix_meta_conversions_forget')
@scopes_disabled()
@minimum_interval(minutes_after_success=60)
def forget_stale_context(sender, **kwargs):
    """Drop captured context from orders that were never reported.

    Successful and permanently failed deliveries clean up after themselves, so
    this only catches the tail: orders that were placed, never paid, and never
    reported. Without it those would keep the visitor's IP address forever.
    """
    from .tasks import forget_browser_context

    stale = Order.objects.filter(
        datetime__lt=now() - FORGET_AFTER,
        meta_info__contains=f'"{META_INFO_KEY}"',
    ).order_by('datetime')[:FORGET_BATCH_SIZE]

    for order in stale:
        forget_browser_context(order)


# --- Control panel nav -------------------------------------------------------

@receiver(nav_event_settings, dispatch_uid='pretix_meta_conversions_nav')
def navbar_settings(sender, request, **kwargs):
    url = resolve(request.path_info)
    if not request.user.has_event_permission(
        request.organizer, request.event, 'event.settings.general:write', request=request
    ):
        return []
    return [{
        'label': _('Meta Conversions API'),
        'url': reverse('plugins:pretix_meta_conversions:settings', kwargs={
            'organizer': request.organizer.slug,
            'event': request.event.slug,
        }),
        'active': url.namespace == 'plugins:pretix_meta_conversions',
    }]
