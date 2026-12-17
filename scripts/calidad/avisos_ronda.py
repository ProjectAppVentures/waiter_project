"""Prepara los avisos y las cuentas ficticias de WT-045-C01."""
import json
import os
import re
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

from accounts.models import Account
from notifications.models import Notification, NotificationRead
from sales.models import CashMove, CashShift, Order, Payment
from tenancy.models import Organization, Restaurant


def require_fixture_database():
    db = connection.settings_dict
    if (settings.DJANGO_ENV != 'development' or db['ENGINE'] != 'django.db.backends.mysql'
            or db['HOST'] != '127.0.0.1' or db['NAME'] != 'test_waiter_qa_ui'
            or db['TEST'].get('NAME') != db['NAME']):
        raise SystemExit('La fixture de avisos exige la base MySQL local de navegador de la ronda.')


def manager(org, venue, cohort, label):
    username = f'{cohort}.{label}'
    email = f'{username}@example.test'
    password = token_urlsafe(24)
    account = Account.objects.create(
        organization=org, username=username, name=f'Encargada {label} WT-135',
        email=email, role='admin', activated=True, password=make_password(password),
    )
    account.restaurants.add(venue)
    return account, {'id': account.pk, 'email': email, 'password': password}


@transaction.atomic
def seed():
    cohort = 'wt135-' + uuid4().hex[:8]
    org = Organization.objects.get(slug='qa-x0')
    a1 = Restaurant.objects.create(organization=org, slug=cohort + '-a1', name='A1 avisos QA')
    a2 = Restaurant.objects.create(organization=org, slug=cohort + '-a2', name='A2 avisos QA')
    owner, actor = manager(org, a1, cohort, 'titular')
    _, witness = manager(org, a1, cohort, 'testigo')
    visitor, other = manager(org, a2, cohort, 'a2')
    CashShift.objects.create(restaurant=a1, opened_by=owner, opening_cash=0)
    CashShift.objects.create(restaurant=a2, opened_by=visitor, opening_cash=0)

    notices = [
        Notification.objects.create(organization=org, restaurant=a1, recipient=owner, kind='system',
                                    title='Aviso directo WT-135'),
        Notification.objects.create(organization=org, restaurant=a1, kind='system', title='Aviso general A1 WT-135'),
        Notification.objects.create(organization=org, restaurant=a2, kind='system', title='Aviso propio A2 WT-135'),
    ]
    return {'cohort': cohort, 'org': org.slug, 'venues': [a1.pk, a2.pk],
            'actor': actor, 'witness': witness, 'other': other,
            'notices': [dict(id=notice.pk, title=notice.title) for notice in notices]}


def state(cohort):
    if not re.fullmatch(r'wt135-[0-9a-f]{8}', cohort):
        raise SystemExit('La referencia no pertenece a una fixture de avisos.')
    org = Organization.objects.get(slug='qa-x0')
    venues = Restaurant.objects.filter(organization=org, slug__in=[cohort + '-a1', cohort + '-a2'])
    accounts = Account.objects.filter(organization=org, username__startswith=cohort + '.')
    notices = Notification.objects.filter(organization=org, restaurant__in=venues)
    return {
        'reads': list(NotificationRead.objects.filter(account__in=accounts, notification__in=notices)
                      .order_by('account_id', 'notification_id').values_list('account_id', 'notification_id')),
        'legacy': list(notices.order_by('id').values_list('id', 'read')),
        'sessions': sum(account.sessions.count() for account in accounts),
        'attendances_open': sum(account.attendances.filter(check_out__isnull=True).count() for account in accounts),
        'balance': {
            'orders': Order.objects.filter(restaurant__in=venues).count(),
            'payments': Payment.objects.filter(order__restaurant__in=venues).count(),
            'cash_moves': CashMove.objects.filter(shift__restaurant__in=venues).count(),
        },
    }


if __name__ == '__main__':
    require_fixture_database()
    args = sys.argv[1:]
    if args == ['seed']:
        result = seed()
    elif len(args) == 2 and args[0] == 'state':
        result = state(args[1])
    else:
        raise SystemExit('Usa seed para preparar o state con la referencia de la fixture.')
    print(json.dumps(result, cls=DjangoJSONEncoder))
