"""Visibilidad, lectura persistida y compatibilidad de los avisos del POS."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connections
from rest_framework.test import APIClient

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
