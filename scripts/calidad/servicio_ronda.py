"""Prepara mesas ficticias para comprobar el servicio en la ronda."""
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
from loyalty.models import Customer
from sales.models import Order
from sales.services import create_order, seed_restaurant
from tables.models import Floor, Table
from tenancy.models import Organization, Restaurant


def require_test_database():
    db = connection.settings_dict
    if (settings.IS_PRODUCTION or db['ENGINE'] != 'django.db.backends.mysql'
            or db['HOST'] != '127.0.0.1' or not db['NAME'].startswith('test_waiter_qa_')):
        raise SystemExit('Esta fixture usa exclusivamente la base MySQL de pruebas de la ronda.')


def describe(restaurant, table):
    return {'id': restaurant.pk, 'slug': restaurant.slug,
            'tableId': table.pk, 'number': table.number, 'token': table.token}


def waiter_at(restaurant, username, name):
    password = token_urlsafe(24)
    waiter = Account.objects.create(
        organization=restaurant.organization, username=username, name=name, role='waiter', activated=True,
        password=make_password(password),
    )
    waiter.restaurants.add(restaurant)
    return {'id': waiter.pk, 'login': username, 'password': password}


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
    return {'site': describe(poblado, table), 'neighbor': describe(poblado, neighbor),
            'other': describe(laureles, other), 'products': products,
            'waiter': waiter_at(poblado, f'mesero.wt115.{suffix}', 'Mesero WT115')}


@transaction.atomic
def seed_wt121():
    data = seed()
    site = Restaurant.objects.get(pk=data['site']['id'])
    suffix = uuid4().hex[:8]
    other_org = Organization.objects.create(slug=f'wt121-b-{suffix}', name='Organización B WT-121', status='active')
    query = f'Cliente WT-121 {suffix}'
    own = Customer.objects.create(organization=site.organization, name=f'{query} A')
    foreign = Customer.objects.create(organization=other_org, name=f'{query} B')
    return {
        **data, 'query': query,
        'ownCustomer': {'id': own.pk, 'name': own.name},
        'foreignCustomer': {'id': foreign.pk, 'name': foreign.name},
    }


@transaction.atomic
def seed_layout():
    org = Organization.objects.get(slug='qa-x0')
    suffix = uuid4().hex[:8]
    venue = Restaurant.objects.create(organization=org, slug=f'wt119-poblado-{suffix}', name='Poblado WT-119')
    seed_restaurant(venue)
    first = venue.floors.get()
    first.name = 'Poblado · Piso 1'
    first.save(update_fields=['name'])
    second = Floor.objects.create(restaurant=venue, name='Poblado · Piso 2', sequence=2)

    def mesa(floor, number, x):
        table = Table.objects.create(floor=floor, number=number, x=x, y=40, width=100, height=100, seats=4)
        return describe(venue, table)

    category = Category.objects.create(organization=org, name=f'Servicio móvil {suffix}')

    def product(name, price):
        row = Product.objects.create(organization=org, name=f'{name} {suffix}', kind='dish', price=price)
        row.categories.add(category)
        return {'id': row.pk, 'name': row.name}

    return {
        'floors': [{'id': f.pk, 'name': f.name} for f in (first, second)],
        'free': mesa(first, 1, 40), 'occupied': mesa(first, 2, 220),
        'plated': mesa(second, 3, 40), 'billing': mesa(second, 4, 220),
        'arepa': product('Arepa de prueba M-02', 16000), 'bowl': product('Bowl de prueba M-02', 19000),
        'waiter': waiter_at(venue, f'sofia.wt119.{suffix}', 'Sofía WT-119'),
    }


def draft_layout(venue_id, waiter_id, table_id, product_id):
    waiter = Account.objects.get(pk=waiter_id, username__startswith='sofia.wt119.')
    venue = waiter.restaurants.get(pk=venue_id, slug__startswith='wt119-poblado-')
    order, _ = create_order(waiter, {
        'restaurant_id': venue.pk, 'uuid': str(uuid4()), 'service': 'dine_in',
        'table_id': table_id, 'fire': False, 'note': 'Pedido propio WT-119',
        'lines': [{'uuid': str(uuid4()), 'product_id': product_id, 'qty': 1}],
    })
    return {'id': order.pk, 'lineIds': list(order.lines.values_list('id', flat=True))}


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
    elif arguments == ['seed-wt121']:
        result = seed_wt121()
    elif arguments == ['seed-layout']:
        result = seed_layout()
    elif len(arguments) == 5 and arguments[0] == 'draft-layout':
        result = draft_layout(*map(int, arguments[1:]))
    elif len(arguments) == 2 and arguments[0] == 'receipt':
        result = receipt(arguments[1])
    else:
        raise SystemExit('Usa seed, seed-wt121, seed-layout, draft-layout o receipt.')
    print(json.dumps(result))
