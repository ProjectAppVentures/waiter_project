"""Fixture MySQL de la cuenta, el pago simulado y los testigos de WT-123."""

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

from accounts.models import Account
from billing.models import SalesDocument
from catalog.models import Product, Tax
from inventory.models import StockMove
from sales.models import CashMove, CashShift, Order, OrderLine, Payment, PaymentMethod, Refund
from sales.policy import default_role_policy
from sales.reading import order_dict, orders
from sales.services import add_payment, create_order, pay, recalculate, seed_restaurant
from tables.models import Table
from tenancy.models import Organization, Restaurant

PREFIX = 'qa-wt123-'
REFERENCE = 'QA-WT022-C07-0001'
C07_TOTALS = {'subtotal': 20000, 'tax': 2280, 'tip': 2000, 'total': 24280}


def require_test_database():
    db = connection.settings_dict
    if (settings.IS_PRODUCTION or settings.IS_STAGING or db['ENGINE'] != 'django.db.backends.mysql'
            or db['HOST'] != '127.0.0.1' or not db['NAME'].startswith('test_waiter_qa_')):
        raise SystemExit('WT-123 requiere el MySQL local y aislado de la ronda.')


def actor(org, role, name, venue):
    login = f'{role}.{org.slug}'
    password = token_urlsafe(24)
    account = Account.objects.create(
        organization=org, username=login, name=name, role=role, active=True, activated=True,
        email=f'{login}@example.test', password=make_password(password),
    )
    account.restaurants.set([venue])
    return account, {'id': account.pk, 'login': login, 'password': password}


def venue(org, slug, name):
    restaurant = Restaurant.objects.create(organization=org, slug=slug, name=name)
    seed_restaurant(restaurant)
    return restaurant


def order_at(restaurant, account, dishes, service, number, table=None):
    payload = {
        'uuid': str(uuid4()),
        'restaurant_id': restaurant.pk,
        'service': service,
        'customer_name': f'Cliente Historial {number}',
        'fire': False,
        'lines': [{'uuid': str(uuid4()), 'product_id': dish.pk, 'qty': 1} for dish in dishes],
    }
    if table is not None:
        payload.update(table_id=table.pk, guests=1)
    if service == 'delivery':
        payload['delivery_address'] = 'Dirección ficticia de A1'
    order, _ = create_order(account, payload)
    order.number = number
    order.save(update_fields=['number'])
    return order


def paid_c07(restaurant, cashier, table, number, reference):
    org = restaurant.organization
    arepa = Product.objects.create(organization=org, name='Arepa Historial QA', kind='dish', price=12000)
    bowl = Product.objects.create(organization=org, name='Bowl Historial QA', kind='dish', price=8000)
    tax = Tax.objects.create(organization=org, name='IVA ficticio C-07', amount=19, included=False, active=True)
    arepa.taxes.add(tax)
    order = order_at(restaurant, cashier, [arepa, bowl], 'dine_in', number, table)
    order.tip = C07_TOTALS['tip']
    recalculate(order)
    assert all(getattr(order, column) == value for column, value in C07_TOTALS.items())
    method = PaymentMethod.objects.create(organization=org, name='Datáfono QA', type='bank', active=True)
    method.restaurants.add(restaurant)
    add_payment(order, cashier, {
        'method_id': method.pk, 'amount': order.total, 'reference': reference, 'request_key': str(uuid4()),
    })
    pay(order, cashier)
    return order, bowl


@transaction.atomic
def seed():
    slug = PREFIX + uuid4().hex[:10]
    org = Organization.objects.create(
        slug=slug, name='Historial WT-123 A', status='active', role_policy=default_role_policy(),
    )
    other_org = Organization.objects.create(slug=slug + '-b', name='Historial WT-123 B', status='active')
    a1 = venue(org, 'a1', 'Local A1 WT-123')
    a2 = venue(org, 'a2', 'Local A2 WT-123')
    b1 = venue(other_org, 'b1', 'Local B1 WT-123')
    owner, owner_login = actor(org, 'owner', 'Dueño Historial QA', a1)
    cashier, cashier_login = actor(org, 'cashier', 'Cajero Historial QA', a1)
    other_owner, _ = actor(other_org, 'owner', 'Dueño testigo QA', b1)
    for restaurant, opener in ((a1, cashier), (a2, owner), (b1, other_owner)):
        CashShift.objects.create(restaurant=restaurant, opened_by=opener)

    other_dish = Product.objects.create(organization=other_org, name='Plato testigo B1', kind='dish', price=7000)
    mesa = Table.objects.create(floor=a1.floors.get(), number=22)
    principal, bowl = paid_c07(a1, cashier, mesa, 'DI-001', REFERENCE)

    drafts = [
        order_at(a1, cashier, [bowl], 'takeout', 'TA-WT123-A1'),
        order_at(a1, cashier, [bowl], 'delivery', 'DE-WT123-A1'),
    ]
    witnesses = [
        order_at(a2, owner, [bowl], 'takeout', 'TA-WT123-A2'),
        order_at(b1, other_owner, [other_dish], 'takeout', 'TA-WT123-B1'),
    ]
    return {
        'org': slug, 'restaurant': a1.pk, 'owner': owner_login, 'cashier': cashier_login,
        'order': principal.pk, 'shift': principal.shift_id,
        'drafts': [{'id': order.pk, 'number': order.number} for order in drafts],
        'witnesses': [{'id': order.pk, 'number': order.number, 'restaurant': order.restaurant_id} for order in witnesses],
    }


def snapshot(slug, order_id):
    if not slug.startswith(PREFIX):
        raise SystemExit('WT-123 sólo lee su organización ficticia.')
    order = orders().get(pk=order_id, organization__slug=slug, number='DI-001')
    orgs = Organization.objects.filter(slug__in=[slug, slug + '-b'])
    scope = {'organization__in': orgs}
    return {
        'order': order_dict(order),
        'shift': order.shift_id,
        'restaurant': order.restaurant_id,
        'paid_by': order.paid_by_id,
        'orders': list(Order.objects.filter(**scope).order_by('pk').values('id', 'number', 'restaurant_id', 'state')),
        'effects': {
            'orders': Order.objects.filter(**scope).count(),
            'lines': OrderLine.objects.filter(order__organization__in=orgs).count(),
            'payments': Payment.objects.filter(**scope).count(),
            'refunds': Refund.objects.filter(**scope).count(),
            'documents': SalesDocument.objects.filter(**scope).count(),
            'cash_moves': CashMove.objects.filter(shift__restaurant__organization__in=orgs).count(),
            'stock_moves': StockMove.objects.filter(**scope).count(),
        },
    }


if __name__ == '__main__':
    require_test_database()
    args = sys.argv[1:]
    if args == ['seed']:
        data = seed()
    elif len(args) == 3 and args[0] == 'read':
        data = snapshot(args[1], int(args[2]))
    else:
        raise SystemExit('Usa seed o read con organización y pedido ficticios.')
    print(json.dumps(data, cls=DjangoJSONEncoder, ensure_ascii=False))
