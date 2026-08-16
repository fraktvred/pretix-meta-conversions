from django.urls import reverse
from pretix.base.models import Event
from pretix.control.views.event import (
    EventSettingsFormView, EventSettingsViewMixin,
)

from .forms import MetaConversionsSettingsForm


class MetaConversionsSettingsView(EventSettingsViewMixin, EventSettingsFormView):
    model = Event
    form_class = MetaConversionsSettingsForm
    template_name = 'pretix_meta_conversions/settings.html'
    permission = 'event.settings.general:write'

    def get_success_url(self) -> str:
        return reverse('plugins:pretix_meta_conversions:settings', kwargs={
            'organizer': self.request.event.organizer.slug,
            'event': self.request.event.slug,
        })

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Without a consent banner there is no way for a visitor to grant
        # marketing consent, and this plugin fails closed — so it would sit
        # there configured but permanently silent. Say so instead.
        ctx['cookie_consent_enabled'] = bool(
            self.request.event.settings.get('cookie_consent', as_type=bool, default=False)
        )
        return ctx
