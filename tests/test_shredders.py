"""The captured browser context must be removable like any other personal data."""
import json

import pytest
from pretix.base.signals import register_data_shredders

from pretix_meta_conversions.capi import META_INFO_KEY
from pretix_meta_conversions.shredders import MetaConversionsShredder


@pytest.fixture
def order_with_context(order):
    order.meta_info = json.dumps({
        'contact_form_data': {'email': 'test@example.com'},
        META_INFO_KEY: {'ip': '198.51.100.7', 'ua': 'Mozilla/5.0', 'fbp': 'fb.1.1.p'},
    })
    order.save(update_fields=['meta_info'])
    return order


@pytest.mark.django_db
def test_shredder_is_registered_for_the_event(configured_event):
    found = [
        response
        for _, response in register_data_shredders.send(configured_event)
    ]
    assert MetaConversionsShredder in found


@pytest.mark.django_db
def test_shred_removes_only_our_key(order_with_context):
    MetaConversionsShredder(order_with_context.event).shred_data()

    order_with_context.refresh_from_db()
    data = json.loads(order_with_context.meta_info)
    assert META_INFO_KEY not in data
    # Unrelated order metadata is left untouched.
    assert data['contact_form_data'] == {'email': 'test@example.com'}


@pytest.mark.django_db
def test_shred_exports_before_deleting(order_with_context):
    files = list(MetaConversionsShredder(order_with_context.event).generate_files())
    name, content_type, content = files[0]
    assert content_type == 'application/json'
    exported = json.loads(content)
    assert exported['ABC12']['ip'] == '198.51.100.7'


@pytest.mark.django_db
def test_shred_is_idempotent_and_safe_on_untouched_orders(order):
    shredder = MetaConversionsShredder(order.event)
    shredder.shred_data()
    shredder.shred_data()
    order.refresh_from_db()
    assert META_INFO_KEY not in (order.meta_info or '')


@pytest.mark.django_db
def test_shred_reports_progress(order_with_context):
    seen = []
    MetaConversionsShredder(order_with_context.event).shred_data(
        progress_callback=seen.append,
    )
    assert seen and all(0 <= p <= 100 for p in seen)
