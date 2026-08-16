"""The control-panel settings view."""
import pytest
from django.test import Client

SETTINGS_URL = '/control/event/testorg/testevent/meta-conversions/settings'


# --- Settings view -----------------------------------------------------------

@pytest.mark.django_db
def test_settings_view_renders(event, event_admin_client):
    resp = event_admin_client.get(SETTINGS_URL)
    assert resp.status_code == 200
    assert b'Meta Conversions API' in resp.content


@pytest.mark.django_db
def test_settings_view_warns_when_consent_banner_is_off(event, event_admin_client):
    # pretix enables cookie consent for new organizers, so this is the case
    # where an operator turned it off — the plugin would then never send.
    event.settings.set('cookie_consent', False)
    resp = event_admin_client.get(SETTINGS_URL)
    assert resp.context['cookie_consent_enabled'] is False
    assert b'fails closed' in resp.content


@pytest.mark.django_db
def test_settings_view_does_not_warn_when_consent_banner_is_on(event, event_admin_client):
    event.settings.set('cookie_consent', True)
    resp = event_admin_client.get(SETTINGS_URL)
    assert resp.context['cookie_consent_enabled'] is True
    assert b'fails closed' not in resp.content


@pytest.mark.django_db
def test_settings_view_saves(event, event_admin_client):
    resp = event_admin_client.post(SETTINGS_URL, {
        'meta_conversions_enabled': 'on',
        'meta_conversions_dataset_id': '123456789012345',
        'meta_conversions_access_token': 'TOKEN',
        'meta_conversions_trigger': 'paid',
        'meta_conversions_match_email': 'on',
        'meta_conversions_api_version': '',
        'meta_conversions_test_event_code': '',
    }, follow=True)
    assert resp.status_code == 200

    event.settings.flush()
    assert event.settings.get('meta_conversions_enabled', as_type=bool) is True
    assert event.settings.get('meta_conversions_dataset_id') == '123456789012345'


@pytest.mark.django_db
def test_settings_view_requires_permission(event):
    assert Client().get(SETTINGS_URL).status_code in (302, 403)
