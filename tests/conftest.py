import datetime

import pytest
from django.test import Client
from django.utils.timezone import now
from django_scopes import scopes_disabled

PLUGIN = 'pretix_meta_conversions'


@pytest.fixture(autouse=True)
def _scope_disabled():
    """Run tests with django-scopes' organizer scope guard disabled — fixtures
    construct Organizer/Event/Order objects directly which would otherwise trip the
    guard. Production code runs inside an organizer-scoped request or task."""
    with scopes_disabled():
        yield


@pytest.fixture
def organizer(db):
    from pretix.base.models import Organizer
    return Organizer.objects.create(name='Test Org', slug='testorg')


@pytest.fixture
def event(organizer):
    from pretix.base.models import Event
    return Event.objects.create(
        organizer=organizer,
        name='Test Event',
        slug='testevent',
        date_from=now() + datetime.timedelta(days=10),
        currency='EUR',
        plugins=PLUGIN,
        live=True,
    )


@pytest.fixture
def configured_event(event):
    event.settings.set('meta_conversions_enabled', True)
    event.settings.set('meta_conversions_dataset_id', '123456789012345')
    event.settings.set('meta_conversions_access_token', 'TESTTOKEN')
    return event


@pytest.fixture
def order(configured_event):
    from pretix.base.models import Order
    return Order.objects.create(
        event=configured_event,
        status='n',
        email='Test@Example.COM ',
        datetime=now(),
        expires=now() + datetime.timedelta(days=10),
        total=42,
        code='ABC12',
        sales_channel=configured_event.organizer.sales_channels.get(identifier='web'),
    )


@pytest.fixture
def admin_user(db):
    from pretix.base.models import User
    return User.objects.create_superuser('admin@example.com', 'adminpassword')


@pytest.fixture
def event_admin_client(event, admin_user):
    from pretix.base.models import Team
    team = Team.objects.create(
        organizer=event.organizer, name='Admins',
        all_events=True, all_event_permissions=True, all_organizer_permissions=True,
    )
    team.members.add(admin_user)
    c = Client()
    c.login(email='admin@example.com', password='adminpassword')
    return c
