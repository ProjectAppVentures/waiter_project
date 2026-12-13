"""Prepara y coteja una mesera ficticia con caja cerrada para WT-003-C01."""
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
from sales.models import CashShift, Order, Payment
from tenancy.models import Organization, Restaurant

ORG = 'qa-x0'
ACTOR_PREFIX = 'mesera.h01.'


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


if __name__ == '__main__':
    db = connection.settings_dict
    if (settings.IS_PRODUCTION or db['ENGINE'] != 'django.db.backends.mysql'
            or db['HOST'] != '127.0.0.1' or not db['NAME'].startswith('test_waiter_qa_')):
        raise SystemExit('Esta fixture usa exclusivamente la base MySQL de pruebas de la ronda.')
    args = sys.argv[1:]
    if args == ['seed']:
        result = seed()
    elif len(args) == 2 and args[0] == 'state':
        result = state(int(args[1]))
    else:
        raise SystemExit('Usa seed o state con el ID de la mesera ficticia.')
    print(json.dumps(result, cls=DjangoJSONEncoder))
