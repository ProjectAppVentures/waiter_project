"""Estado efectivo de caja en la identidad del selector WT-132."""

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from sales.models import CashShift
from tenancy.tests.helpers import PASSWORD, account, organization, pos_client, restaurant

pytestmark = pytest.mark.django_db
POS = '/api/pos/v1/'


@pytest.fixture
def selector_scope():
    """Crea A1 cerrada, A2 abierta y B1 en otra organización."""
    org, other = organization(), organization('otra')
    a1, a2, b1 = restaurant(org, 'a1'), restaurant(org, 'a2'), restaurant(other, 'b1')
    person = account(org, 'admin', 'encargada', [a1, a2])
    witness = account(other, 'admin', 'encargada-b', [b1])
    CashShift.objects.create(restaurant=a1, state='closed', opened_by=person, closed_by=person, closed_at=timezone.now())
    shift = CashShift.objects.create(restaurant=a2, opened_by=person)
    CashShift.objects.create(restaurant=b1, opened_by=witness)
    return person, a1, a2, b1, shift


@pytest.mark.parametrize('via', ['login', 'pase'])
def test_identidad_publica_la_caja_de_las_sedes_asignadas(via, selector_scope):
    """Falla si el ingreso o la sesión confunden la caja efectiva o muestran una sede ajena."""
    person, a1, a2, _, _ = selector_scope
    client = APIClient()
    client.credentials(HTTP_X_WAITER_ORG=person.organization.slug)
    credentials = {'login': person.username, 'password': PASSWORD}
    if via == 'pase':
        access = APIClient().post('/api/access/v1/login', credentials, format='json')
        [destination] = access.data['destinations']
        entry = client.post(POS + 'auth/pass', {'pass': destination['pass']}, format='json')
    else:
        entry = client.post(POS + 'auth/login', credentials, format='json')

    expected = [{'id': a1.pk, 'name': a1.name, 'cash_open': False}, {'id': a2.pk, 'name': a2.name, 'cash_open': True}]
    assert entry.status_code == 200
    assert entry.data['account']['id'] == person.pk
    assert entry.data['restaurants'] == expected
    current = client.get(POS + 'auth/me')
    assert current.status_code == 200
    assert current.data['restaurants'] == expected
    assert current.data['attendance_id'] == entry.data['attendance_id']


def test_la_lectura_de_caja_respeta_los_turnos_y_el_ambito(selector_scope, django_assert_num_queries):
    """Falla si la consulta de caja cambia los turnos o expone el de otra organización."""
    person, a1, a2, b1, shift = selector_scope
    client = pos_client(person)
    shifts = CashShift.objects.values('id', 'restaurant_id', 'state', 'opening_cash').order_by('id')
    before = list(shifts)

    assert client.get(POS + 'auth/me').status_code == 200
    assert client.get(POS + 'shifts/open', {'restaurant_id': a1.pk}).data['shift'] is None
    assert client.get(POS + 'shifts/open', {'restaurant_id': a2.pk}).data['shift']['id'] == shift.pk
    assert client.get(POS + 'shifts/open', {'restaurant_id': b1.pk}).status_code == 404
    with django_assert_num_queries(1):
        after = list(shifts.all())
    assert after == before
    assert person.sessions.count() == 1
    assert person.attendances.count() == 1


def test_la_sesion_solo_devuelve_la_sede_que_conserva_su_asignacion(selector_scope):
    """Falla si la identidad devuelve una sede revocada a una encargada con sesión vigente."""
    person, a1, a2, _, shift = selector_scope
    client = pos_client(person)
    person.restaurants.remove(a2)

    response = client.get(POS + 'auth/me')
    assert response.status_code == 200
    assert response.data['restaurants'] == [{'id': a1.pk, 'name': a1.name, 'cash_open': False}]
    assert client.get(POS + 'shifts/open', {'restaurant_id': a2.pk}).status_code == 404
    shift.refresh_from_db()
    assert shift.state == 'open'
