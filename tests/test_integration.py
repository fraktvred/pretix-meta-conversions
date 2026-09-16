"""End-to-end checks through real pretix request handling.

These catch the wiring mistakes that direct function calls cannot: a mistyped
URL name, a signal that is never dispatched, a template that does not render.
"""
import json
import re

import pytest
from django.test import Client

SHOP_URL = '/testorg/testevent/'


@pytest.mark.django_db
def test_shop_page_carries_the_consent_reader(configured_event):
    resp = Client().get(SHOP_URL)
    assert resp.status_code == 200
    html = resp.content.decode()

    assert 'pretix-meta-conversions-config' in html
    assert 'consent.js' in html


@pytest.mark.django_db
def test_config_script_content_is_parseable_json(configured_event):
    """The config block has to survive the browser's HTML parser.

    `<script>` is a raw-text element: character references inside it are *not*
    decoded, so HTML-escaping the JSON leaves a literal `&quot;` in
    `textContent` and `JSON.parse` throws. consent.js gives up at its first
    line when that happens and never fills the hidden fields — the shop keeps
    working and every conversion is silently dropped, which is exactly the kind
    of failure asserting on the element id alone cannot see.
    """
    html = Client().get(SHOP_URL).content.decode()

    block = re.search(
        r'<script[^>]*id="pretix-meta-conversions-config"[^>]*>(.*?)</script>',
        html, re.DOTALL,
    )
    assert block, 'the config script element is missing'
    assert json.loads(block.group(1)) == {'consent_identifier': 'meta_conversions'}


@pytest.mark.django_db
def test_plugin_exposes_no_presale_endpoint(configured_event):
    # Consent rides along with the checkout form, so there is nothing to POST to.
    assert Client().post(
        '/testorg/testevent/meta-conversions/consent', {'consent': '1'},
    ).status_code == 404


@pytest.mark.django_db
def test_shop_page_makes_no_third_party_requests(configured_event):
    html = Client().get(SHOP_URL).content.decode()
    # Server-side tracking means the browser never talks to Meta at all.
    assert 'facebook.net' not in html
    assert 'facebook.com/tr' not in html


@pytest.mark.django_db
def test_nothing_injected_when_plugin_is_off(event):
    html = Client().get(SHOP_URL).content.decode()
    assert 'pretix-meta-conversions-config' not in html


@pytest.mark.django_db
def test_consent_provider_appears_in_the_cookie_banner(configured_event):
    configured_event.settings.set('cookie_consent', True)
    html = Client().get(SHOP_URL).content.decode()
    assert 'Meta Conversions API (Facebook)' in html


@pytest.mark.django_db
def test_banner_checkbox_name_matches_the_key_consent_js_reads(configured_event):
    """The two halves of the bridge have to agree on one string.

    pretix names the banner checkbox after the provider identifier and keys
    `window.pretix.cookie_consent` by that name; consent.js looks the answer up
    under the identifier the config block gives it. If those ever drift apart,
    consent is granted and read as refused.
    """
    configured_event.settings.set('cookie_consent', True)
    html = Client().get(SHOP_URL).content.decode()

    config = json.loads(re.search(
        r'<script[^>]*id="pretix-meta-conversions-config"[^>]*>(.*?)</script>',
        html, re.DOTALL,
    ).group(1))
    assert f'name="{config["consent_identifier"]}"' in html


@pytest.mark.django_db
def test_hidden_fields_render_inside_the_checkout_form(configured_event):
    """The whole design rests on the fields being submitted with the order.

    If pretix ever moved `checkout_confirm_page_content` outside the form, the
    fields would silently stop arriving and capture would quietly stop — so the
    assumption is pinned down against a real rendered confirm page.
    """
    from pretix.base.models import Item, Quota

    item = Item.objects.create(
        event=configured_event, name='Free Ticket', default_price=0, admission=True,
    )
    quota = Quota.objects.create(event=configured_event, name='Tickets', size=10)
    quota.items.add(item)

    c = Client()
    resp = c.post(f'{SHOP_URL}cart/add', {f'item_{item.pk}': '1'}, follow=True)
    assert resp.status_code == 200

    c.post(f'{SHOP_URL}checkout/questions/', {
        'email': 'buyer@example.org',
        'street': '', 'zipcode': '', 'city': '',
    }, follow=True)

    html = c.get(f'{SHOP_URL}checkout/confirm/', follow=True).content.decode()
    assert 'pretix-meta-conversions-consent' in html, 'confirm page did not render'

    # Walk back to the nearest preceding <form> — the page has several, so the
    # first one is not ours — and prove no </form> closes before the field.
    field_pos = html.index('pretix-meta-conversions-consent')
    form_start = html.rindex('<form', 0, field_pos)
    assert '</form>' not in html[form_start:field_pos], 'field is outside any form'

    # And that enclosing form is the one that submits the order.
    form_tag = html[form_start:html.index('>', form_start)]
    assert 'data-asynctask' in form_tag
    assert 'method="post"' in form_tag
