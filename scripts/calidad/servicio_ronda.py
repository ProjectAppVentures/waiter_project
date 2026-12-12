"""Prepara mesas ficticias para comprobar la entrega del prepago en la ronda."""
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
from django.db import connection, transaction

from accounts.models import Account
from catalog.models import Category, Product
from experience_app.models import Order as DinerOrder
from sales.models import Order
from sales.services import seed_restaurant
from tables.models import Table
from tenancy.models import Organization, Restaurant


def require_test_database():
    db = connection.settings_dict
    if (settings.IS_PRODUCTION or db['ENGINE'] != 'django.db.backends.mysql'
            or db['HOST'] != '127.0.0.1' or not db['NAME'].startswith('test_waiter_qa_')):
        raise SystemExit('Esta fixture usa exclusivamente la base MySQL de pruebas de la ronda.')


def describe(restaurant, table):
    return {'id': restaurant.pk, 'slug': restaurant.slug,
            'tableId': table.pk, 'number': table.number, 'token': table.token}


@transaction.atomic
def seed():
    org = Organization.objects.get(slug='qa-x0')
    suffix = uuid4().hex[:8]
    poblado = Restaurant.objects.create(organization=org, slug=f'wt115-poblado-{suffix}', name='Poblado WT-115')
    laureles = Restaurant.objects.create(organization=org, slug=f'wt115-laureles-{suffix}', name='Laureles WT-115')
    for venue in (poblado, laureles):
        seed_restaurant(venue)
    table = Table.objects.create(floor=poblado.floors.get(), number=1)
    neighbor = Table.objects.create(floor=table.floor, number=2, x=160)
    other = Table.objects.create(floor=laureles.floors.get(), number=1)
    category = Category.objects.create(organization=org, name=f'Servicio WT115 {suffix}')
    products = []
    for index, price in enumerate((16000, 14000, 13000), start=1):
        product = Product.objects.create(
            organization=org, name=f'Plato WT115 {index} {suffix}', kind='dish', price=price,
        )
        product.categories.add(category)
        products.append({'id': product.pk, 'name': product.name})
    username = f'mesero.wt115.{suffix}'
    password = token_urlsafe(24)
    waiter = Account.objects.create(
        organization=org, username=username, name='Mesero WT115', role='waiter', activated=True,
        password=make_password(password),
    )
    waiter.restaurants.add(poblado)
    return {'site': describe(poblado, table), 'neighbor': describe(poblado, neighbor),
            'other': describe(laureles, other), 'products': products,
            'waiter': {'login': username, 'password': password}}


def receipt(uid):
    visitor = DinerOrder.objects.get(pk=uid, session__restaurant_slug='qa-x0')
    order = Order.objects.get(pk=visitor.odoo_order_id, origin='diner', channel='menu')
    return {'uid': str(visitor.pk), 'posId': order.pk,
            'orders': visitor.session.orders.count(), 'courses': order.courses.count(), 'payments': order.payments.count(),
            'served': list(order.lines.filter(served_at__isnull=False).order_by('id').values_list('id', flat=True))}


if __name__ == '__main__':
    require_test_database()
    arguments = sys.argv[1:]
    if arguments == ['seed']:
        result = seed()
    elif len(arguments) == 2 and arguments[0] == 'receipt':
        result = receipt(arguments[1])
    else:
        raise SystemExit('Usa seed o receipt con el UID del pedido.')
    print(json.dumps(result))
