"""Prepara y coteja las cuentas ficticias de caja y selector de la ronda de acceso."""
import json
import os
import sys
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'experience'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'experience_project.settings')

import django

django.setup()

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.utils import timezone

from accounts.models import Account
from sales.models import CashMove, CashShift, Order, Payment
from tenancy.models import Organization, Restaurant

ORG = 'qa-x0'
ACTOR_PREFIX = 'mesera.h01.'
SELECTOR_PREFIX = 'encargada.a07.'


@transaction.atomic
def seed():
    suffix = uuid4().hex[:8]
    org = Organization.objects.get(slug=ORG)
    venue = Restaurant.objects.create(organization=org, slug='h01-' + suffix, name='A1 caja cerrada')
    email = f'mesera.h01.{suffix}@example.test'
    password = token_urlsafe(24)
    waiter = Account.objects.create(
        organization=org, username=ACTOR_PREFIX + suffix, name='Mesera A1 QA',
        email=email, role='waiter', activated=True, password=make_password(password),
    )
    waiter.restaurants.add(venue)
    CashShift.objects.create(
        restaurant=venue, state='closed', opened_by=waiter, closed_by=waiter, closed_at=timezone.now(),
    )
    return {'org': org.slug, 'venueId': venue.pk, 'accountId': waiter.pk, 'email': email, 'password': password}


def state(account_id):
    waiter = Account.objects.get(pk=account_id, organization__slug=ORG, username__startswith=ACTOR_PREFIX)
    venue = waiter.restaurants.get()
    return {
        'sessions': list(waiter.sessions.order_by('id').values_list('id', flat=True)),
        'attendance': list(waiter.attendances.order_by('id').values('id', 'check_in', 'check_out')),
        'shifts': list(CashShift.objects.filter(restaurant=venue).order_by('id').values('id', 'state')),
        'orders': Order.objects.filter(restaurant=venue).count(),
        'payments': Payment.objects.filter(order__restaurant=venue).count(),
    }


@transaction.atomic
def seed_selector():
    suffix = uuid4().hex[:8]
    org = Organization.objects.get(slug=ORG)
    other = Organization.objects.create(slug='a07-b-' + suffix, name='Organización B de QA')
    a1 = Restaurant.objects.create(organization=org, slug='a07-a1-' + suffix, name='A1 selector QA')
    a2 = Restaurant.objects.create(organization=org, slug='a07-a2-' + suffix, name='A2 selector QA')
    b1 = Restaurant.objects.create(organization=other, slug='sede-b1', name='B1 selector QA')
    username = SELECTOR_PREFIX + suffix
    email = f'{username}@example.test'
    password = token_urlsafe(24)
    manager = Account.objects.create(
        organization=org, username=username, name='Encargada A-07 QA', email=email, role='admin',
        activated=True, password=make_password(password),
    )
    manager.restaurants.add(a1, a2)
    shift = CashShift.objects.create(restaurant=a2, opened_by=manager)
    return {'org': org.slug, 'a1': a1.pk, 'a2': a2.pk, 'b1': b1.pk, 'shiftId': shift.pk,
            'accountId': manager.pk, 'email': email, 'password': password}


def selector_state(account_id):
    manager = Account.objects.get(pk=account_id, organization__slug=ORG, username__startswith=SELECTOR_PREFIX)
    suffix = manager.username.removeprefix(SELECTOR_PREFIX)
    b1 = Restaurant.objects.get(organization__slug='a07-b-' + suffix, slug='sede-b1')
    venues = [*manager.restaurants.values_list('id', flat=True), b1.pk]
    shifts = CashShift.objects.filter(restaurant_id__in=venues).order_by('id')
    return {
        'sessions': list(manager.sessions.order_by('id').values_list('id', flat=True)),
        'attendance': list(manager.attendances.order_by('id').values('id', 'check_in', 'check_out')),
        'cash': {
            'shifts': list(shifts.values('id', 'restaurant_id', 'state', 'opening_cash')),
            'orders': Order.objects.filter(restaurant_id__in=venues).count(),
            'payments': Payment.objects.filter(order__restaurant_id__in=venues).count(),
            'moves': CashMove.objects.filter(shift__in=shifts).count(),
        },
    }


if __name__ == '__main__':
    db = connection.settings_dict
    if (settings.IS_PRODUCTION or db['ENGINE'] != 'django.db.backends.mysql'
            or db['HOST'] != '127.0.0.1' or not db['NAME'].startswith('test_waiter_qa_')):
        raise SystemExit('Esta fixture usa exclusivamente la base MySQL de pruebas de la ronda.')
    args = sys.argv[1:]
    if args == ['seed']:
        result = seed()
    elif args == ['seed-selector']:
        result = seed_selector()
    elif len(args) == 2 and args[0] == 'state':
        result = state(int(args[1]))
    elif len(args) == 2 and args[0] == 'state-selector':
        result = selector_state(int(args[1]))
    else:
        raise SystemExit('Usa seed o seed-selector para preparar el caso y state o state-selector con su ID.')
    print(json.dumps(result, cls=DjangoJSONEncoder))
