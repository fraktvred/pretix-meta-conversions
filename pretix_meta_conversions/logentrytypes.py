from django.utils.translation import gettext_lazy as _
from pretix.base.logentrytype_registry import log_entry_types
from pretix.base.logentrytypes import OrderLogEntryType


@log_entry_types.new()
class ConversionEventSent(OrderLogEntryType):
    action_type = 'pretix_meta_conversions.sent'
    plain = _('Conversion event "{event_name}" was sent to the Meta Conversions API.')


@log_entry_types.new()
class ConversionEventFailed(OrderLogEntryType):
    action_type = 'pretix_meta_conversions.failed'
    plain = _('Conversion event "{event_name}" was rejected by Meta: {error}')
