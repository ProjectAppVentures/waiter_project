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
from django.utils import timezone

from accounts.models import Account
from catalog.models import Category, Product
from experience_app.models import Order as DinerOrder
from loyalty.models import Customer
from sales.models import CashMove, CashShift, Course, Order, OrderLine, Payment
from sales.policy import default_role_policy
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
def seed_wt130():
    suffix = uuid4().hex[:8]
    policy = default_role_policy()
    policy['waiter']['views'].append('orders')
    org = Organization.objects.create(
        slug=f'wt130-{suffix}', name='Caja de prueba WT-130', status='active', role_policy=policy,
    )
    venue = Restaurant.objects.create(organization=org, slug='a1', name='Caja A1 WT-130')
    seed_restaurant(venue)
    venue.settings.kitchen_prepay_roles = ['waiter']
    venue.settings.save(update_fields=['kitchen_prepay_roles'])
    floor = venue.floors.get()
    now = timezone.now()

    def account(role):
        login = f'{role}.wt130.{suffix}'
        password = token_urlsafe(24)
        person = Account.objects.create(organization=org, username=login, name=role, role=role,
                                        activated=True, password=make_password(password))
        person.restaurants.add(venue)
        return person, {'id': person.pk, 'login': login, 'password': password}

    cashier, cashier_access = account('cashier')
    waiter, reader = account('waiter')
    shift = CashShift.objects.create(restaurant=venue, opened_by=cashier)
    prices = {'Arepa servida': 16000, 'Sopa lista': 12000, 'Postre en cocina': 8000}
    products = {name: Product.objects.create(organization=org, name=name, kind='dish', price=price)
                for name, price in prices.items()}

    def order(number, customer, items, *, service='dine_in', billing=False, owner=cashier):
        prefix = 'TA' if service == 'takeout' else 'DI'
        table = None
        if service == 'dine_in':
            table = Table.objects.create(floor=floor, number=number,
                                         call='bill' if billing else 'none', call_at=now if billing else None)
        total = sum(prices[name] for name, _, _ in items)
        purchase = Order.objects.create(
            organization=org, restaurant=venue, shift=shift, uuid=uuid4(), service=service,
            prefix=prefix, tracking=number, number=f'{prefix}-{number:03d}', table=table, customer_name=customer,
            subtotal=total, total=total, created_by=owner, billing=billing,
        )
        courses = {index: Course.objects.create(order=purchase, index=index, preparation_at=now)
                   for index in sorted({index for _, index, _ in items if index is not None})}
        OrderLine.objects.bulk_create([
            OrderLine(order=purchase, uuid=uuid4(), product=products[name], name=name, qty=1, unit_price=prices[name],
                      subtotal=prices[name], total=prices[name], course=courses.get(index),
                      ready_at=now if state in ('ready', 'served') else None,
                      served_at=now if state == 'served' else None)
            for name, index, state in items
        ])
        return {'id': purchase.pk, 'number': purchase.number}

    mixed = order(3, 'Consumo mixto', (
        ('Arepa servida', 1, 'served'), ('Sopa lista', 1, 'ready'), ('Postre en cocina', 2, 'in_progress'),
    ))
    served = order(5, 'Testigo servido', (('Arepa servida', 1, 'served'),), billing=True)
    prepay = order(6, 'Prepago de mesa', (('Sopa lista', None, 'waiting'),), owner=waiter)
    partial = order(7, 'Mesa con envío parcial', (
        ('Arepa servida', 1, 'served'), ('Sopa lista', None, 'waiting'),
    ), billing=True)
    takeout = order(1, 'Para llevar sin envío', (('Postre en cocina', None, 'waiting'),), service='takeout')

    return {'organization': org.slug, 'restaurant': venue.pk, 'cashier': cashier_access, 'reader': reader,
            'mixed': mixed, 'served': served, 'prepay': prepay, 'partial': partial, 'takeout': takeout}


def receipt_wt130(venue_id):
    venue = Restaurant.objects.get(pk=venue_id, organization__slug__startswith='wt130-')
    return {'payments': Payment.objects.filter(order__restaurant=venue).count(),
            'cash_moves': CashMove.objects.filter(shift__restaurant=venue).count()}


@transaction.atomic
def seed_layout():
    from kitchen.services import transition

    suffix = uuid4().hex[:8]
    org = Organization.objects.create(slug=f'wt119-{suffix}', name='Salón de prueba WT-119', status='active')
    owner = Account.objects.create(organization=org, username='dueno', name='Dueño QA WT-119', role='owner', activated=True)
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

    free, occupied = mesa(first, 1, 40), mesa(first, 2, 220)
    plated, billing = mesa(second, 3, 40), mesa(second, 4, 220)
    arepa = product('Arepa de prueba M-02', 16000)
    bowl = product('Bowl de prueba M-02', 19000)
    waiter = waiter_at(venue, f'sofia.wt119.{suffix}', 'Sofía WT-119')
    shift = CashShift.objects.create(restaurant=venue, opened_by=owner, opening_cash=50_000, opening_notes='QA WT-119')
    draft = draft_layout(venue.pk, waiter['id'], occupied['tableId'], arepa['id'])
    cooked, _ = create_order(owner, {
        'restaurant_id': venue.pk, 'uuid': str(uuid4()), 'service': 'dine_in',
        'table_id': plated['tableId'], 'fire': True,
        'lines': [{'uuid': str(uuid4()), 'product_id': bowl['id'], 'qty': 1, 'note': 'Listo en el otro piso'}],
    })
    transition(list(cooked.lines.select_related('order').all()), 'ready')
    Table.objects.filter(pk=billing['tableId']).update(call='bill', call_at=timezone.now())
    return {
        'organization': org.slug, 'shift': shift.pk, 'draft': draft,
        'ready': {'id': cooked.pk, 'course': cooked.courses.get().pk},
        'floors': [{'id': f.pk, 'name': f.name} for f in (first, second)],
        'free': free, 'occupied': occupied, 'plated': plated, 'billing': billing,
        'arepa': arepa, 'bowl': bowl, 'waiter': waiter,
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
    elif arguments == ['seed-wt130']:
        result = seed_wt130()
    elif len(arguments) == 2 and arguments[0] == 'receipt-wt130':
        result = receipt_wt130(int(arguments[1]))
    elif len(arguments) == 5 and arguments[0] == 'draft-layout':
        result = draft_layout(*map(int, arguments[1:]))
    elif len(arguments) == 2 and arguments[0] == 'receipt':
        result = receipt(arguments[1])
    else:
        raise SystemExit('Usa seed, seed-wt121, seed-wt130, seed-layout, draft-layout, receipt o receipt-wt130.')
    print(json.dumps(result))
