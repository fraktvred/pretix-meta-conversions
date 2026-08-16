"""Payload construction and Meta's normalisation rules.

These are the parts that silently degrade match quality when they are wrong —
a badly normalised value still produces a valid-looking hash that simply never
matches anyone — so they are pinned down here against Meta's documented rules.
"""
import hashlib

import pytest

from pretix_meta_conversions import capi


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


# --- Normalisation -----------------------------------------------------------

@pytest.mark.parametrize('raw,expected', [
    ('  Test@Example.COM ', 'test@example.com'),
    ('', None),
    (None, None),
])
def test_norm_email(raw, expected):
    assert capi.norm_email(raw) == expected


@pytest.mark.parametrize('raw,expected', [
    ('+49 151 12345678', '4915112345678'),
    ('0049-151-12345678', '4915112345678'),
    ('(030) 12345', '3012345'),
    ('', None),
])
def test_norm_phone_strips_symbols_and_leading_zeroes(raw, expected):
    assert capi.norm_phone(raw) == expected


@pytest.mark.parametrize('raw,expected', [
    ("O'Brien", 'obrien'),
    ('  Müller  ', 'müller'),
    ('van der Berg', 'van der berg'),
    ('', None),
])
def test_norm_name_keeps_internal_spaces(raw, expected):
    assert capi.norm_name(raw) == expected


@pytest.mark.parametrize('raw,expected', [
    ('Frankfurt am Main', 'frankfurtammain'),
    ("St. Pölten", 'stpölten'),
])
def test_norm_city_removes_spaces_and_punctuation(raw, expected):
    assert capi.norm_city(raw) == expected


@pytest.mark.parametrize('raw,expected', [
    ('60313', '60313'),
    ('12345-6789', '12345'),
    (' SW1A 1AA ', 'sw1a1aa'),
])
def test_norm_zip(raw, expected):
    assert capi.norm_zip(raw) == expected


@pytest.mark.parametrize('raw,expected', [
    ('DE', 'de'),
    ('de', 'de'),
    ('', None),
])
def test_norm_country(raw, expected):
    assert capi.norm_country(raw) == expected


def test_sha256_of_empty_is_none():
    assert capi.sha256('') is None
    assert capi.sha256(None) is None
    assert capi.sha256('abc') == sha('abc')


# --- user_data ---------------------------------------------------------------

@pytest.mark.django_db
def test_user_data_hashes_email_and_passes_browser_signals_raw(order):
    ctx = {
        'ip': '198.51.100.7',
        'ua': 'Mozilla/5.0',
        'fbp': 'fb.1.123.456',
        'fbc': 'fb.1.123.abc',
    }
    ud = capi.build_user_data(order, ctx)

    # Hashed identifiers are arrays of hex digests, normalised first.
    assert ud['em'] == [sha('test@example.com')]
    # Browser signals must not be hashed or Meta cannot use them.
    assert ud['client_ip_address'] == '198.51.100.7'
    assert ud['client_user_agent'] == 'Mozilla/5.0'
    assert ud['fbp'] == 'fb.1.123.456'
    assert ud['fbc'] == 'fb.1.123.abc'


@pytest.mark.django_db
def test_user_data_omits_email_when_disabled(order):
    assert 'em' not in capi.build_user_data(order, {}, match_email=False)


@pytest.mark.django_db
def test_user_data_extended_matching(order):
    from pretix.base.models import InvoiceAddress
    InvoiceAddress.objects.create(
        order=order,
        name_parts={'_scheme': 'given_family', 'given_name': 'Erika',
                    'family_name': 'Mustermann'},
        city='Frankfurt am Main',
        zipcode='60313',
        country='DE',
    )
    order.phone = '+4915112345678'
    order.save()

    ud = capi.build_user_data(order, {}, match_extended=True)
    assert ud['fn'] == [sha('erika')]
    assert ud['ln'] == [sha('mustermann')]
    assert ud['ct'] == [sha('frankfurtammain')]
    assert ud['zp'] == [sha('60313')]
    assert ud['country'] == [sha('de')]
    assert ud['ph'] == [sha('4915112345678')]


@pytest.mark.django_db
def test_extended_matching_is_opt_in(order):
    from pretix.base.models import InvoiceAddress
    InvoiceAddress.objects.create(
        order=order, name_parts={'_scheme': 'full', 'full_name': 'Erika Mustermann'},
        city='Frankfurt', country='DE',
    )
    ud = capi.build_user_data(order, {})
    for key in ('fn', 'ln', 'ct', 'zp', 'country', 'ph'):
        assert key not in ud


@pytest.mark.django_db
def test_user_data_survives_missing_invoice_address(order):
    # No InvoiceAddress row at all — must not raise.
    ud = capi.build_user_data(order, {}, match_extended=True)
    assert 'ct' not in ud


@pytest.mark.django_db
def test_full_name_is_split_on_the_last_space(order):
    from pretix.base.models import InvoiceAddress
    InvoiceAddress.objects.create(
        order=order,
        name_parts={'_scheme': 'full', 'full_name': 'Erika von Mustermann'},
        country='DE',
    )
    ud = capi.build_user_data(order, {}, match_extended=True)
    assert ud['fn'] == [sha('erika von')]
    assert ud['ln'] == [sha('mustermann')]


# --- custom_data -------------------------------------------------------------

@pytest.mark.django_db
def test_custom_data_carries_value_and_currency(order):
    data = capi.build_custom_data(order)
    assert data['value'] == 42.0
    assert data['currency'] == 'eur'   # Meta expects lowercase ISO
    assert data['order_id'] == 'ABC12'
    assert 'contents' not in data      # product details are opt-in


@pytest.mark.django_db
def test_custom_data_contents_aggregates_identical_products(order):
    from pretix.base.models import Item, OrderPosition
    item = Item.objects.create(event=order.event, name='Ticket', default_price=21)
    for _ in range(2):
        OrderPosition.objects.create(order=order, item=item, price=21)

    data = capi.build_custom_data(order, include_contents=True)
    assert data['num_items'] == 2
    assert data['content_type'] == 'product'
    assert data['contents'] == [
        {'id': str(item.pk), 'quantity': 2, 'item_price': 21.0},
    ]


# --- event assembly ----------------------------------------------------------

@pytest.mark.django_db
def test_event_id_is_deterministic_and_scoped_to_the_event(order):
    first = capi.event_id_for(order, 'Purchase')
    assert first == capi.event_id_for(order, 'Purchase')
    assert first == 'testevent.ABC12.purchase'


def test_clamp_event_time():
    now = 1_000_000_000
    # Recent timestamps pass through untouched.
    assert capi.clamp_event_time(now - 60, now=now) == now - 60
    # Anything older than Meta's 7 day window is pulled into it rather than dropped.
    clamped = capi.clamp_event_time(now - 30 * 24 * 3600, now=now)
    assert now - capi.MAX_EVENT_AGE < clamped < now
    # Clock skew into the future is clamped too.
    assert capi.clamp_event_time(now + 500, now=now) == now


@pytest.mark.django_db
def test_build_event_uses_website_action_source_with_browser_context(order):
    ctx = {'ip': '198.51.100.7', 'ua': 'Mozilla/5.0'}
    ev = capi.build_event(
        order, 'Purchase', ctx, event_time=1_000_000_000, now=1_000_000_050,
        event_source_url='https://shop.example/testorg/testevent/',
    )
    assert ev['action_source'] == 'website'
    assert ev['event_source_url'] == 'https://shop.example/testorg/testevent/'
    assert ev['event_name'] == 'Purchase'
    assert ev['event_id'] == 'testevent.ABC12.purchase'


@pytest.mark.django_db
def test_source_url_is_omitted_when_it_could_not_be_built(order):
    ev = capi.build_event(
        order, 'Purchase', {'ip': '198.51.100.7', 'ua': 'Mozilla/5.0'},
        event_time=1_000_000_000, now=1_000_000_050, event_source_url=None,
    )
    assert 'event_source_url' not in ev


@pytest.mark.django_db
def test_build_event_is_always_a_website_event(order):
    # The plugin reports exactly one thing: a consented purchase made in the web
    # shop. The task refuses to send anything that could not be one.
    ev = capi.build_event(
        order, 'Purchase', {'ip': '198.51.100.7', 'ua': 'Mozilla/5.0'},
        event_time=1_000_000_000, now=1_000_000_050,
    )
    assert ev['action_source'] == 'website'


def test_build_payload_keeps_token_out_of_the_url():
    payload = capi.build_payload([{'event_name': 'Purchase'}], access_token='SECRET')
    assert payload['access_token'] == 'SECRET'
    assert payload['data'] == [{'event_name': 'Purchase'}]
    assert 'test_event_code' not in payload

    assert 'SECRET' not in capi.graph_url('123', 'v25.0')
    assert capi.graph_url('123', 'v25.0') == 'https://graph.facebook.com/v25.0/123/events'


def test_build_payload_with_test_event_code():
    payload = capi.build_payload([], access_token='x', test_event_code='TEST123')
    assert payload['test_event_code'] == 'TEST123'
