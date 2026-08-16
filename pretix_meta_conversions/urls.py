from django.urls import re_path

from . import views

# The plugin exposes no presale endpoint: consent travels in the checkout form
# rather than through a separate request.
urlpatterns = [
    re_path(
        r'^control/event/(?P<organizer>[^/]+)/(?P<event>[^/]+)/meta-conversions/settings$',
        views.MetaConversionsSettingsView.as_view(),
        name='settings',
    ),
]
