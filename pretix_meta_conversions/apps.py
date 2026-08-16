from django.utils.translation import gettext_lazy as _
from pretix.base.plugins import PluginConfig

from . import __version__


class PluginApp(PluginConfig):
    default = True
    name = "pretix_meta_conversions"
    verbose_name = _("Meta Conversions API")

    class PretixPluginMeta:
        name = _("Meta Conversions API")
        author = "fraktvred"
        description = _(
            "Report ticket-shop purchases to Meta (Facebook) server-side through the "
            "Conversions API. Runs from your server instead of the visitor's browser, so "
            "it is unaffected by ad blockers and browser tracking prevention. Only sends "
            "data for visitors who granted marketing cookie consent."
        )
        visible = True
        version = __version__
        category = "CUSTOMIZATION"
        compatibility = "pretix>=2024.1.0"
        settings_links = [
            (
                (_("Settings"), _("Meta Conversions API")),
                "plugins:pretix_meta_conversions:settings",
                {},
            ),
        ]

    def ready(self):
        from . import logentrytypes, signals  # NOQA
