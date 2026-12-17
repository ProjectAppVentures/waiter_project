"""Regresiones del contrato del carrito a través de la API del comensal."""

import pytest
from django.urls import reverse

from experience_app.models import CartLine
from experience_app.models import Order as DinerOrder
from experience_app.models.payment import PaymentAttempt
from sales.models import CashMove, Order, Payment
from tables.models import Floor, Table
from tenancy.models import Restaurant

PAYLOAD = {'restaurante': 'burger-house', 'sede': 'poblado', 'token': '8H2KQ7'}


@pytest.mark.django_db
# Falla si la API del carrito no refleja el alta, la cantidad actualizada o la eliminación de una línea propia.
def test_add_patch_and_delete_a_line_through_the_api(api_client, table_tenant, catalog_stub):
    """Atrapa un carrito que no refleja alta, cambio y baja de una línea del propio comensal."""
    sid = api_client.post(reverse('open-session'), PAYLOAD, format='json').json()['sesion']['id']
    added = api_client.post(reverse('add-line', args=[sid]), {'producto_id': 3, 'cantidad': 2, 'nota': 'término medio'}, format='json').json()
    assert added['total'] == 87822.0  # 2 × 43.911: precio final con impuestos
    patched = api_client.patch(reverse('line', args=[sid, added['linea']]), {'cantidad': 1}, format='json').json()
    assert patched['lineas'][0]['cantidad'] == 1
    assert api_client.delete(reverse('line', args=[sid, added['linea']])).json()['lineas'] == []


@pytest.mark.django_db
# Falla si la cookie de otro comensal permite borrar una línea ajena sin devolver 403.
def test_another_diner_cannot_touch_my_line(api_client, table_tenant, catalog_stub):
    """Atrapa que la cookie de otro comensal edite mis platos."""
    sid = api_client.post(reverse('open-session'), PAYLOAD, format='json').json()['sesion']['id']
    line = api_client.post(reverse('add-line', args=[sid]), {'producto_id': 7}, format='json').json()['linea']
    other = api_client.__class__()
    other.post(reverse('open-session'), PAYLOAD, format='json')
    response = other.delete(reverse('line', args=[sid, line]))
    assert response.status_code == 403
    assert response.json()['detail'] == 'Solo quien agregó el plato puede cambiarlo'


def _enter_table(client, payload):
    response = client.post(reverse('open-session'), payload, format='json')
    assert response.status_code == 201
    return response.json()


@pytest.mark.django_db
# Falla si volver a A1 conserva la mesa y el plato, pero pierde el dueño, el subtotal o la retirada.
def test_wt133_returns_to_same_diner_and_removes_its_draft(api_client, catalog_stub):
    """Retoma el borrador del mismo comensal y lo retira desde la mesa original."""
    a2 = Restaurant.objects.get(organization__slug='burger-house', slug='laureles')
    other_site = Table.objects.create(floor=Floor.objects.create(restaurant=a2, name='Salón A2'),
                                      number=11, token='QA133A2')
    original_table = Table.objects.get(token=PAYLOAD['token'])
    control = Table.objects.create(floor=original_table.floor, number=9, token='QA133A1')
    counters = (DinerOrder, Order, Payment, PaymentAttempt, CashMove)
    before = [model.objects.count() for model in counters]

    original = _enter_table(api_client, PAYLOAD)
    session_id, diner_id = original['sesion']['id'], original['comensal']['id']
    added = api_client.post(reverse('add-line', args=[session_id]), {'producto_id': 3, 'cantidad': 1}, format='json')
    assert added.status_code == 201
    draft = added.json()
    line_id = draft['linea']
    assert draft['mio'] == 43911
    assert draft['lineas'][0]['mio'] is True

    away_payload = {**PAYLOAD, 'sede': 'laureles', 'token': other_site.token}
    away = _enter_table(api_client, away_payload)
    assert away['sesion']['id'] != session_id
    assert away['comensal']['id'] != diner_id
    assert api_client.get(reverse('cart', args=[away['sesion']['id']])).json()['lineas'] == []
    witness = api_client.__class__()
    witness_visit = _enter_table(witness, {**PAYLOAD, 'token': control.token})
    assert witness_visit['sesion']['id'] not in (session_id, away['sesion']['id'])
    assert witness.get(reverse('cart', args=[witness_visit['sesion']['id']])).json()['lineas'] == []

    returned = _enter_table(api_client, PAYLOAD)
    assert returned == original
    cart = api_client.get(reverse('cart', args=[session_id])).json()
    assert (cart['total'], cart['mio']) == (43911, 43911)
    assert cart['lineas'] == draft['lineas']
    saved = CartLine.objects.get(pk=line_id)
    assert (str(saved.session_id), str(saved.diner_id), saved.qty) == (session_id, diner_id, 1)

    removed = api_client.delete(reverse('line', args=[session_id, line_id]))
    assert removed.status_code == 200
    assert removed.json()['lineas'] == []
    assert removed.json()['mio'] == 0
    assert not CartLine.objects.filter(pk=line_id).exists()
    assert _enter_table(api_client, away_payload) == away
    assert api_client.get(reverse('cart', args=[away['sesion']['id']])).json()['lineas'] == []
    assert witness.get(reverse('cart', args=[witness_visit['sesion']['id']])).json()['lineas'] == []
    assert [model.objects.count() for model in counters] == before
