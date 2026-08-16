import json
from typing import List, Tuple

from django.utils.translation import gettext_lazy as _
from pretix.base.shredder import BaseDataShredder

from .capi import META_INFO_KEY


class MetaConversionsShredder(BaseDataShredder):
    """Removes the browser context this plugin stores on orders.

    The captured IP address, user agent and Meta identifiers are personal data
    that stays on the order after the conversion has been reported, so it has
    to be shreddable like every other personal field in pretix.
    """

    verbose_name = _('Meta Conversions API tracking data')
    identifier = 'meta_conversions'
    description = _(
        'This will remove the browser context stored on orders for the Meta Conversions '
        'API: IP address, user agent and the Meta browser and click identifiers.'
    )

    def generate_files(self) -> List[Tuple[str, str, str]]:
        data = {}
        for order in self.event.orders.all():
            ctx = (order.meta_info_data or {}).get(META_INFO_KEY)
            if ctx:
                data[order.code] = ctx
        yield (
            'meta-conversions-by-order.json',
            'application/json',
            json.dumps(data, indent=4),
        )

    def shred_data(self, progress_callback=None):
        qs = self.event.orders.all()
        total = qs.count()
        for i, order in enumerate(qs):
            data = order.meta_info_data
            if data and META_INFO_KEY in data:
                del data[META_INFO_KEY]
                order.meta_info = json.dumps(data)
                order.save(update_fields=['meta_info'])
            if progress_callback and total:
                progress_callback(i * 100 / total)
