"""Contrato E-09 del margen de acceso en Configuración del POS."""

from datetime import timedelta
from secrets import token_hex

import pytest
from django.utils import timezone

from tenancy.tests.helpers import account, organization, pos_client, restaurant

pytestmark = pytest.mark.django_db
POS = '/api/pos/v1'


@pytest.fixture
def margin_scope():
    """Separa A1 y A2 y limita la encargada a A1."""
    org = organization()
    a1 = restaurant(org, 'a1', phone='3000000401')
    a2 = restaurant(org, 'a2', phone='3000000402')
    manager = pos_client(account(org, 'admin', 'encargada', [a1]))
    workers = [account(org, role, role, [a1]) for role in ('waiter', 'cashier')]
    witness = account(org, 'waiter', 'testigo-a2', [a2])
    return a1, a2, manager, workers, witness


def enter_with_pass(person):
    """Abre el acceso normal y deja un pase pendiente para cotejarlo."""
    client = pos_client(person)
    person.login_passes.create(token_hash=token_hex(32), expires=timezone.now() + timedelta(minutes=2))
    return client


def access_rows(person):
    """Identifica sesiones, pases y asistencias para detectar cambios."""
    return (
        list(person.sessions.values_list('pk', flat=True)),
        list(person.login_passes.values_list('pk', flat=True)),
        list(person.attendances.order_by('pk').values_list('pk', 'restaurant_id', 'check_out')),
    )


def settings_rows(restaurant):
    """Lee de nuevo los dos campos cubiertos por el guardado mixto."""
    restaurant.refresh_from_db()
    return restaurant.access_margin_minutes, restaurant.phone


def test_wt136_rechaza_guardado_mixto_y_conserva_acceso(margin_scope):
    """Falla si el PATCH mixto admite 241, modifica el teléfono o revoca acceso ante el rechazo."""
    a1, a2, manager, workers, witness = margin_scope
    a1.access_margin_minutes = 240
    a1.save(update_fields=['access_margin_minutes'])
    people = [*workers, witness]
    clients = [enter_with_pass(person) for person in people]
    before = [access_rows(person) for person in people]
    expected_a1, expected_a2 = settings_rows(a1), settings_rows(a2)

    response = manager.patch(f'{POS}/restaurants/{a1.pk}', {
        'access_margin_minutes': 241,
        'phone': '3000000499',
    }, format='json')

    assert (response.status_code, settings_rows(a1)) == (400, expected_a1)
    assert response.data['error'] == 'invalid_data'
    assert settings_rows(a2) == expected_a2
    [visible] = manager.get(f'{POS}/restaurants').data['restaurants']
    assert (visible['access_margin_minutes'], visible['phone']) == expected_a1
    assert [access_rows(person) for person in people] == before
    assert [client.get(f'{POS}/auth/me').status_code for client in clients] == [200, 200, 200]


@pytest.mark.parametrize('invalid', [-1, 0.5, '240', True, None, 10**400])
def test_wt136_rechaza_margen_fuera_de_rango_o_tipo(margin_scope, invalid):
    """Falla si un valor fuera de rango o de otro tipo se guarda o provoca un error de servidor."""
    a1, _, manager, _, _ = margin_scope

    response = manager.patch(f'{POS}/restaurants/{a1.pk}', {'access_margin_minutes': invalid}, format='json')

    assert response.status_code == 400
    assert response.data['error'] == 'invalid_data'
    assert settings_rows(a1)[0] == 30


def test_wt136_limites_y_reenvio_explicito_revocan_solo_en_a1(margin_scope):
    """Falla si 0, 240 o el reenvío explícito de 240 omiten el cierre de A1 o revocan A2."""
    a1, a2, manager, workers, witness = margin_scope
    witness_client = enter_with_pass(witness)
    witness_before = access_rows(witness)
    expected_a2 = settings_rows(a2)

    for margin in (0, 240, 240):
        clients = [enter_with_pass(person) for person in workers]
        latest = [person.attendances.get(check_out=None, restaurant=a1) for person in workers]
        response = manager.patch(f'{POS}/restaurants/{a1.pk}', {'access_margin_minutes': margin}, format='json')

        assert response.status_code == 200
        assert response.data['restaurant']['access_margin_minutes'] == settings_rows(a1)[0] == margin
        for person, client, attendance in zip(workers, clients, latest, strict=True):
            attendance.refresh_from_db()
            assert attendance.check_out is not None
            assert not person.sessions.exists()
            assert not person.login_passes.exists()
            assert client.get(f'{POS}/auth/me').status_code == 401
        assert manager.get(f'{POS}/auth/me').status_code == 200
        assert witness_client.get(f'{POS}/auth/me').status_code == 200
        assert access_rows(witness) == witness_before
        assert settings_rows(a2) == expected_a2

    for person in workers:
        assert pos_client(person).get(f'{POS}/auth/me').status_code == 200

    response = manager.patch(f'{POS}/restaurants/{a2.pk}', {'access_margin_minutes': 0}, format='json')
    assert response.status_code == 404
    assert settings_rows(a2) == expected_a2


def test_wt136_lee_legado_guarda_contacto_y_permite_corregir(margin_scope):
    """Falla si un margen legado impide guardar contacto, cambia de oficio o no se puede corregir."""
    a1, a2, manager, workers, witness = margin_scope
    a1.access_margin_minutes = 241
    a1.save(update_fields=['access_margin_minutes'])
    people = [*workers, witness]
    clients = [enter_with_pass(person) for person in people]
    before = [access_rows(person) for person in people]
    [visible] = manager.get(f'{POS}/restaurants').data['restaurants']
    assert visible['access_margin_minutes'] == 241

    response = manager.patch(f'{POS}/restaurants/{a1.pk}', {'phone': '3000000499'}, format='json')
    assert response.status_code == 200
    assert response.data['restaurant']['access_margin_minutes'] == 241
    assert settings_rows(a1) == (241, '3000000499')
    assert [access_rows(person) for person in people] == before

    response = manager.patch(f'{POS}/restaurants/{a1.pk}', {'access_margin_minutes': 240}, format='json')
    assert response.status_code == 200
    assert settings_rows(a1) == (240, '3000000499')
    assert settings_rows(a2)[0] == 30
    assert [client.get(f'{POS}/auth/me').status_code for client in clients] == [401, 401, 200]
