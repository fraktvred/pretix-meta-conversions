import pytest

from pretix_meta_conversions.forms import MetaConversionsSettingsForm


def _form(event, **data):
    payload = {
        'meta_conversions_trigger': 'paid',
    }
    payload.update(data)
    return MetaConversionsSettingsForm(obj=event, data=payload)


@pytest.mark.django_db
def test_dataset_id_must_be_numeric(event):
    form = _form(event, meta_conversions_dataset_id='abc123')
    assert not form.is_valid()
    assert 'meta_conversions_dataset_id' in form.errors


@pytest.mark.django_db
def test_dataset_id_is_trimmed(event):
    form = _form(event, meta_conversions_dataset_id='  123456  ')
    assert form.is_valid(), form.errors
    assert form.cleaned_data['meta_conversions_dataset_id'] == '123456'


@pytest.mark.django_db
def test_api_version_format_is_validated(event):
    assert not _form(event, meta_conversions_api_version='25').is_valid()
    assert _form(event, meta_conversions_api_version='v25.0').is_valid()
    # Empty means "use the default".
    assert _form(event, meta_conversions_api_version='').is_valid()


@pytest.mark.django_db
def test_enabling_requires_dataset_id_and_token(event):
    form = _form(event, meta_conversions_enabled='on')
    assert not form.is_valid()
    assert 'meta_conversions_dataset_id' in form.errors
    assert 'meta_conversions_access_token' in form.errors


@pytest.mark.django_db
def test_enabling_with_full_credentials_is_valid(event):
    form = _form(
        event,
        meta_conversions_enabled='on',
        meta_conversions_dataset_id='123456789012345',
        meta_conversions_access_token='TOKEN',
    )
    assert form.is_valid(), form.errors


@pytest.mark.django_db
def test_incomplete_config_is_allowed_while_disabled(event):
    # Half-filled settings may be saved as long as nothing is switched on.
    assert _form(event, meta_conversions_dataset_id='123').is_valid()
