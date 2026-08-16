import re

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _
from pretix.base.forms import SettingsForm

from .capi import DEFAULT_API_VERSION

API_VERSION_RE = re.compile(r'^v\d+\.\d+$')


class MetaConversionsSettingsForm(SettingsForm):
    meta_conversions_enabled = forms.BooleanField(
        label=_('Enable the Meta Conversions API'),
        required=False,
        help_text=_('Master switch. When off, nothing is captured and nothing is sent.'),
    )
    meta_conversions_dataset_id = forms.CharField(
        label=_('Dataset ID'),
        required=False,
        help_text=_(
            'The numeric dataset (pixel) ID from Meta Events Manager, e.g. 123456789012345.'
        ),
    )
    meta_conversions_access_token = forms.CharField(
        label=_('Conversions API access token'),
        required=False,
        widget=forms.PasswordInput(render_value=True),
        help_text=_(
            'Generated in Meta Events Manager under Settings → Conversions API. '
            'It is stored in the pretix database and grants write access to your '
            'dataset — treat it as a password.'
        ),
    )
    meta_conversions_trigger = forms.ChoiceField(
        label=_('Report a purchase when the order is'),
        required=True,
        initial='paid',
        choices=(
            ('paid', _('paid — the actual conversion')),
            ('placed', _('placed — including orders that are never paid')),
        ),
        help_text=_(
            'Free orders count as paid immediately, so "paid" also covers them.'
        ),
    )
    meta_conversions_match_email = forms.BooleanField(
        label=_('Send hashed email address'),
        required=False,
        initial=True,
        help_text=_(
            'The buyer email is hashed with SHA-256 before it is sent and is by far the '
            'strongest matching signal. Without it, only visitors who also carry Meta '
            'browser cookies can be attributed.'
        ),
    )
    meta_conversions_match_extended = forms.BooleanField(
        label=_('Send hashed phone number, name and address'),
        required=False,
        help_text=_(
            'Also hashes and sends phone number, first and last name, city, ZIP code, '
            'state, country and the customer account ID. Improves match quality, but '
            'sends noticeably more personal data to Meta than the email alone.'
        ),
    )
    meta_conversions_send_contents = forms.BooleanField(
        label=_('Send product details'),
        required=False,
        help_text=_(
            'Include which products were bought, in what quantity and at what price. '
            'Off by default: the conversion value and currency alone are enough for '
            'campaign measurement.'
        ),
    )
    meta_conversions_test_event_code = forms.CharField(
        label=_('Test event code'),
        required=False,
        help_text=_(
            'Optional. While set, events show up under "Test Events" in Meta Events '
            'Manager. Test-mode orders are only reported while this is set. Clear it '
            'once you are done testing.'
        ),
    )
    meta_conversions_api_version = forms.CharField(
        label=_('Graph API version'),
        required=False,
        help_text=_(
            'Defaults to {default}. Meta retires old versions on a rolling schedule; '
            'change this if your dataset requires a different one.'
        ).format(default=DEFAULT_API_VERSION),
    )

    def clean_meta_conversions_dataset_id(self):
        value = (self.cleaned_data.get('meta_conversions_dataset_id') or '').strip()
        if value and not value.isdigit():
            raise ValidationError(_('The dataset ID must contain digits only.'))
        return value

    def clean_meta_conversions_api_version(self):
        value = (self.cleaned_data.get('meta_conversions_api_version') or '').strip()
        if value and not API_VERSION_RE.match(value):
            raise ValidationError(
                _('The API version must look like "v25.0".')
            )
        return value

    def clean(self):
        data = super().clean()
        if data.get('meta_conversions_enabled'):
            if not (data.get('meta_conversions_dataset_id') or '').strip():
                self.add_error(
                    'meta_conversions_dataset_id',
                    _('A dataset ID is required to enable the Conversions API.'),
                )
            if not (data.get('meta_conversions_access_token') or '').strip():
                self.add_error(
                    'meta_conversions_access_token',
                    _('An access token is required to enable the Conversions API.'),
                )
        return data
