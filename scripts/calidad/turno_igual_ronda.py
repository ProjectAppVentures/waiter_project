"""Fixture de acceso con reloj fijo para el Mateo ficticio de WT-118."""
import json
import os
import sys
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'experience'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'experience_project.settings')

import django

django.setup()

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.utils import timezone

from accounts import services
from accounts.models import Account
from notifications.models import Notification
from tenancy.models import Organization, Restaurant

ORG = 'qa-x0'
MATEO_PREFIX = 'wt118.mateo.'
LAURELES_PREFIX = 'wt118-laureles-'
BOGOTA = ZoneInfo('America/Bogota')


def require_test_database():
    db = connection.settings_dict
    if (settings.IS_PRODUCTION or db['ENGINE'] != 'django.db.backends.mysql'
            or db['HOST'] != '127.0.0.1' or not db['NAME'].startswith('test_waiter_qa_')):
        raise SystemExit('Esta fixture usa exclusivamente la base MySQL de pruebas de la ronda.')


def install_actor_clock():
    require_test_database()
    access_window = services.access_window

    def at_fixture_time(account, restaurant=None, now=None):
        if (account.organization.slug == ORG and account.username.startswith(MATEO_PREFIX)
                and account.role == 'waiter' and restaurant
                and restaurant.slug == LAURELES_PREFIX + account.username.removeprefix(MATEO_PREFIX)):
            local = (now or timezone.now()).astimezone(BOGOTA)
            now = local.replace(hour=13, minute=19, second=0, microsecond=0)
        return access_window(account, restaurant, now)

    services.access_window = at_fixture_time


@transaction.atomic
def seed():
    suffix = uuid4().hex[:8]
    org = Organization.objects.get(slug=ORG)
    laureles = Restaurant.objects.create(
        organization=org, slug=LAURELES_PREFIX + suffix, name='Laureles WT-118', access_margin_minutes=30,
    )

    def actor(username, name, role, **hours):
        password = token_urlsafe(24)
        account = Account.objects.create(
            organization=org, username=username, name=name, role=role, activated=True,
            email=f'{username}@example.test', password=make_password(password), **hours,
        )
        account.restaurants.add(laureles)
        return {'id': account.pk, 'login': username, 'password': password}

    mateo = actor(MATEO_PREFIX + suffix, 'Mateo WT-118', 'waiter', shift_start=6, shift_end=8)
    admin = actor('wt118.admin.' + suffix, 'Encargada WT-118', 'admin')
    owner = Account.objects.get(organization=org, username='operador.qa')
    return {'org': org.slug, 'ownerId': owner.pk, 'venueId': laureles.pk, 'mateo': mateo, 'admin': admin}


def state(account_id):
    mateo = Account.objects.get(pk=account_id, organization__slug=ORG, username__startswith=MATEO_PREFIX)
    notices = Notification.objects.filter(
        organization_id=mateo.organization_id, kind='access', res_model='accounts.Account', res_id=mateo.pk,
    )
    return {
        'shift': [mateo.shift_start, mateo.shift_end],
        'restaurants': list(mateo.restaurants.order_by('id').values_list('id', flat=True)),
        'sessions': list(mateo.sessions.order_by('id').values_list('restaurant_id', flat=True)),
        'attendance': list(mateo.attendances.order_by('id').values('id', 'check_out')),
        'recipients': list(notices.order_by('recipient_id').values_list('recipient_id', flat=True)),
    }


if __name__ == '__main__':
    require_test_database()
    args = sys.argv[1:]
    if args == ['seed']:
        result = seed()
    elif len(args) == 2 and args[0] == 'state':
        result = state(int(args[1]))
    else:
        raise SystemExit('Usa seed o state con el ID del mesero ficticio.')
    print(json.dumps(result, cls=DjangoJSONEncoder))
