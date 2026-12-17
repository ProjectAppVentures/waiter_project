"""Visibilidad, lectura persistida y compatibilidad de los avisos del POS."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from django.db import connection, connections
from rest_framework.test import APIClient

from catalog.models import Product, Supplier, Unit
from inventory.models import PurchaseRequest, Stock, StockMove
from notifications.models import Notification, NotificationRead
from tenancy.tests.helpers import account, organization, pos_client, restaurant

pytestmark = pytest.mark.django_db
BASE = '/api/pos/v1/notifications'


# Falla si se mezclan avisos privados, restaurantes ajenos o datos de otro cliente.
def test_own_general_and_cross_tenant_visibility():
    """Limita lectura individual y masiva a la bandeja permitida de la sesión."""
    org = organization()
    rest, other = restaurant(org), restaurant(org, 'norte')
    person = account(org, 'waiter', 'mesero', [rest])
    coworker = account(org, 'cashier', 'cajero', [rest])
    own = Notification.objects.create(organization=org, recipient=person, kind='system', title='Propio')
    general = Notification.objects.create(organization=org, restaurant=rest, kind='kitchen', title='General')
    hidden = [
        Notification.objects.create(organization=org, recipient=coworker, kind='system', title='Privado'),
        Notification.objects.create(organization=org, restaurant=other, kind='system', title='Otro local'),
        Notification.objects.create(organization=organization('otro-cliente'), kind='system', title='Otro cliente'),
    ]
    client = pos_client(person)
    assert {n['id'] for n in client.get(BASE).data['notifications']} == {own.id, general.id}
    assert client.post(BASE+f'/{own.id}/read').data == {'ok': True}
    assert NotificationRead.objects.filter(account=person, notification=own).exists()
    assert not Notification.objects.get(pk=own.pk).read
    for row in hidden:
        assert client.post(BASE+f'/{row.id}/read').status_code == 404
    assert client.post(BASE+'/read_all').status_code == 200
    assert set(NotificationRead.objects.filter(account=person).values_list('notification_id', flat=True)) == {
        own.pk, general.pk,
    }
    assert not Notification.objects.filter(read=True).exists()


# Falla si el dueño necesita asignaciones explícitas para ver avisos generales o el límite no se respeta.
def test_owner_sees_all_restaurant_general_notifications():
    """Conserva la visibilidad de todas las sedes del dueño y el límite de lista."""
    org = organization()
    rest, other = restaurant(org), restaurant(org, 'norte')
    for row in (rest, other):
        Notification.objects.create(organization=org, restaurant=row, kind='cash', title='Caja')
    client = pos_client(account(org))
    assert len(client.get(BASE).data['notifications']) == 2
    assert len(client.get(BASE+'?limit=1').data['notifications']) == 1
    assert client.get(BASE+'?limit=no').status_code == 400


# Falla si un aviso general cambia de estado para las dos cuentas de la misma sede.
def test_wt135_mark_all_only_updates_the_calling_account():
    """Conserva el aviso general pendiente para las demás cuentas después de leerlo."""
    org = organization()
    a1, a2 = restaurant(org), restaurant(org, 'norte')
    titular = account(org, 'admin', 'titular', [a1])
    testigo = account(org, 'admin', 'testigo', [a1])
    otro = account(org, 'admin', 'otralocal', [a2])
    general = Notification.objects.create(organization=org, restaurant=a1, kind='system', title='General A1')
    own = Notification.objects.create(organization=org, recipient=titular, kind='system', title='Aviso propio')
    a2_notice = Notification.objects.create(organization=org, restaurant=a2, kind='system', title='General A2')
    clients = [pos_client(titular), pos_client(testigo), pos_client(otro)]

    def reads(client):
        return {n['id']: n['read'] for n in client.get(BASE).data['notifications']}

    assert reads(clients[0]) == {general.id: False, own.id: False}
    assert reads(clients[1]) == {general.id: False}
    assert reads(clients[2]) == {a2_notice.id: False}
    assert clients[0].get(BASE+'?limit=1').data['notifications'][0]['id'] == own.id

    response = clients[0].post(BASE+'/read_all')
    assert response.status_code == 200
    assert response.data == {'ok': True}
    assert reads(clients[0]) == {general.id: True, own.id: True}
    assert reads(clients[1]) == {general.id: False}
    assert reads(clients[2]) == {a2_notice.id: False}
    assert clients[1].post(BASE+f'/{general.id}/read').status_code == 200
    assert reads(clients[1]) == {general.id: True}


# Falla si se pierde la presentación histórica o se inventan confirmaciones para avisos ya leídos.
def test_wt135_preserves_legacy_presentation_and_inventory_actions():
    """Reconoce la marca legada y conserva los episodios de inventario."""
    org = organization()
    local = restaurant(org)
    titular = account(org, 'admin', 'titular', [local])
    witness = account(org, 'admin', 'testigo', [local])
    own = Notification.objects.create(organization=org, recipient=titular, kind='system', title='Archivado propio', read=True)
    legacy = Notification.objects.create(organization=org, restaurant=local, kind='system', title='Archivado general', read=True)
    episode = Notification.objects.create(organization=org, restaurant=local, kind='inventory', title='Stock bajo',
                                          res_model='catalog.Product', res_id=12, low_stock_open=True,
                                          action='request_ingredient')
    client, other = pos_client(titular), pos_client(witness)

    filled = {row['id']: row['read'] for row in client.get(BASE).data['notifications']}
    assert filled == {own.pk: True, legacy.pk: True, episode.pk: False}
    assert {row['id']: row['read'] for row in other.get(BASE).data['notifications']} == {
        legacy.pk: True, episode.pk: False,
    }
    assert client.post(BASE+f'/{own.pk}/read').status_code == 200
    assert client.post(BASE+'/read_all').status_code == 200
    assert list(NotificationRead.objects.values_list('account_id', 'notification_id')) == [(titular.pk, episode.pk)]
    episode.refresh_from_db()
    assert episode.low_stock_open
    assert not episode.action_done
    assert episode.action == 'request_ingredient'
    assert episode.res_id == 12


@pytest.mark.django_db(transaction=True)
# Falla si dos lecturas solapadas duplican una confirmación o comparten la marca entre cuentas.
def test_wt135_concurrent_reads_are_idempotent_per_account():
    """Serializa las lecturas simultáneas de una cuenta y mantiene las demás independientes."""
    org = organization()
    local = restaurant(org)
    titular = account(org, 'admin', 'titular', [local])
    witness = account(org, 'admin', 'testigo', [local])
    general = Notification.objects.create(organization=org, restaurant=local, kind='system', title='General compartido')
    cookies = [pos_client(person).cookies['waiter_sid'].value for person in [titular, witness]]
    barrier = Barrier(3)

    def mark(cookie, url):
        try:
            client = APIClient(HTTP_X_WAITER_ORG=org.slug)
            client.cookies['waiter_sid'] = cookie
            barrier.wait(timeout=10)
            return client.post(url).status_code
        finally:
            connections.close_all()

    single = f'{BASE}/{general.pk}/read'
    with ThreadPoolExecutor(max_workers=3) as executor:
        requests = [executor.submit(mark, cookies[0], BASE+'/read_all'),
                    executor.submit(mark, cookies[0], single),
                    executor.submit(mark, cookies[1], single)]
        assert [request.result(timeout=20) for request in requests] == [200, 200, 200]
    assert list(NotificationRead.objects.filter(notification=general).order_by('account_id')
                .values_list('account_id', flat=True)) == [titular.pk, witness.pk]
    assert not Notification.objects.get(pk=general.pk).read


@pytest.mark.django_db(transaction=True)
def test_wt135_read_and_inventory_request_share_the_account_lock_order():
    """Cruza lectura y compra del mismo aviso sin bloquear el saldo ni duplicar efectos."""
    if connection.vendor != "mysql":
        pytest.skip("Comprueba bloqueos de claves foráneas en InnoDB.")
    org = organization()
    a1, a2 = restaurant(org), restaurant(org, "norte")
    titular = account(org, "admin", "titular", [a1])
    testigo = account(org, "admin", "testigo", [a2])
    supplier = Supplier.objects.create(organization=org, name="Proveedor")
    unit = Unit.objects.create(organization=org, name="Kilogramo", root="weight", factor=1)
    ingredient = Product.objects.create(organization=org, name="Arroz", kind="ingredient", unit=unit, supplier=supplier)
    stock = Stock.objects.create(restaurant=a1, ingredient=ingredient, qty=3, max=20)
    notice = Notification.objects.create(organization=org, restaurant=a1, kind="inventory", title="Stock bajo",
                                         res_model="catalog.Product", res_id=ingredient.pk,
                                         action="request_ingredient", low_stock_open=True)
    hidden = pos_client(testigo)
    assert hidden.post(f"{BASE}/{notice.pk}/request-ingredient").status_code == 404
    claimant = pos_client(titular)
    cookie = claimant.cookies["waiter_sid"].value
    account_from = f"FROM {connection.ops.quote_name(titular._meta.db_table)}"
    notice_from = f"FROM {connection.ops.quote_name(Notification._meta.db_table)}"
    reading_locked_account = Event()
    inventory_reached_first_lock = Event()

    def around_read(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if account_from in sql and "FOR UPDATE" in sql:
            reading_locked_account.set()
            assert inventory_reached_first_lock.wait(10)
        return result

    def around_request(execute, sql, params, many, context):
        if "FOR UPDATE" in sql and not inventory_reached_first_lock.is_set():
            if account_from in sql:
                # La solicitud espera en la cuenta antes de intentar bloquear el aviso.
                assert reading_locked_account.wait(10)
                inventory_reached_first_lock.set()
            elif notice_from in sql:
                # En el orden anterior, ya tenía el aviso cuando intentaba referenciar la cuenta.
                assert reading_locked_account.wait(10)
                result = execute(sql, params, many, context)
                inventory_reached_first_lock.set()
                return result
        return execute(sql, params, many, context)

    def perform(path, wrapper):
        client = APIClient(HTTP_X_WAITER_ORG=org.slug)
        client.cookies["waiter_sid"] = cookie
        try:
            with connection.execute_wrapper(wrapper):
                return client.post(path).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        actions = [executor.submit(perform, f"{BASE}/{notice.pk}/read", around_read),
                   executor.submit(perform, f"{BASE}/{notice.pk}/request-ingredient", around_request)]
        assert [action.result(timeout=20) for action in actions] == [200, 200]

    purchase = PurchaseRequest.objects.get()
    assert (purchase.account_id, purchase.restaurant_id, purchase.supplier_id, purchase.state) == (
        titular.pk, a1.pk, supplier.pk, "draft",
    )
    line = purchase.lines.get(ingredient=ingredient)
    assert (line.qty, Stock.objects.get(pk=stock.pk).qty, StockMove.objects.count()) == (17, 3, 0)
    assert list(NotificationRead.objects.values_list("account_id", "notification_id")) == [(titular.pk, notice.pk)]
    notice.refresh_from_db()
    assert (notice.action_done, notice.low_stock_open, notice.read) == (True, True, False)
    assert hidden.get(BASE).data["notifications"] == []
    assert claimant.post(f"{BASE}/{notice.pk}/request-ingredient").status_code == 409
