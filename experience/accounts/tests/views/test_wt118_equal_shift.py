"""Regresión WT-118 del turno con horas iguales y acceso del mismo mesero."""
from datetime import UTC, datetime

import pytest
from rest_framework.test import APIClient

from accounts import services
from accounts.models import Attendance, Session
from notifications.models import Notification
from tenancy.tests.helpers import PASSWORD, account, organization, pos_client, restaurant

POS = '/api/pos/v1/'
ACCESS = '/api/access/v1/login'


@pytest.mark.django_db
def test_wt118_owner_saves_equal_shift_and_waiter_signs_in_outside_old_window(monkeypatch):
    """Guardar conserva el par y la sede, y el mismo actor entra sin generar un segundo aviso."""
    org = organization()
    poblado = restaurant(org, 'poblado')
    laureles = restaurant(org, 'laureles', access_margin_minutes=30)
    other_org = organization('otro-cliente')
    other_site = restaurant(other_org, 'otra-sede')
    owner = account(org)
    manager_a1 = account(org, 'admin', 'ana.a1', [poblado])
    manager_a2 = account(org, 'admin', 'ana.a2', [laureles])
    manager_b = account(other_org, 'admin', 'ana.b', [other_site])
    mateo = account(org, 'waiter', 'mateo', [laureles], shift_start=6, shift_end=8)
    clock = datetime(2026, 12, 12, 18, 19, tzinfo=UTC)
    access_window = services.access_window

    def access_at_actor_time(actor, venue=None, now=None):
        return access_window(actor, venue, clock if actor.pk == mateo.pk else now)

    monkeypatch.setattr(services, 'access_window', access_at_actor_time)
    login = APIClient()
    credentials = {'login': mateo.username, 'password': PASSWORD}
    blocked = login.post(ACCESS, credentials, format='json')
    assert blocked.status_code == 200
    [destination] = blocked.data['destinations']
    assert destination['error'] == {
        'code': 'outside_hours',
        'message': 'Estás fuera de tu horario de acceso. Tu turno es 06:00–08:00.',
        'window': '06:00–08:00',
    }
    assert Session.objects.filter(account=mateo).count() == 0
    assert Attendance.objects.filter(account=mateo).count() == 0
    notices = Notification.objects.filter(kind='access', res_model='accounts.Account', res_id=mateo.pk)
    recipients = [(owner.pk, laureles.pk), (manager_a2.pk, laureles.pk)]
    assert sorted(notices.values_list('recipient_id', 'restaurant_id')) == sorted(recipients)
    assert '13:19' in notices.first().body

    path = f'{POS}team/{mateo.pk}'
    new_shift = {'shift_start': 6, 'shift_end': 6}
    assert pos_client(manager_a1).patch(path, new_shift, format='json').status_code == 403
    assert pos_client(manager_b).patch(path, new_shift, format='json').status_code == 404
    mateo.refresh_from_db()
    assert (mateo.shift_start, mateo.shift_end) == (6, 8)

    owner_client = pos_client(owner)
    saved = owner_client.patch(path, new_shift, format='json')
    assert saved.status_code == 200
    assert saved.data['person']['id'] == mateo.pk
    assert saved.data['person']['shift'] == {'from': 6, 'to': 6}
    team = owner_client.get(POS + 'team')
    [same_person] = [row for row in team.data['people'] if row['id'] == mateo.pk]
    assert same_person['shift'] == {'from': 6, 'to': 6}
    assert same_person['restaurant_ids'] == [laureles.pk]
    mateo.refresh_from_db()
    assert (mateo.shift_start, mateo.shift_end) == (6, 6)

    accepted = login.post(ACCESS, credentials, format='json')
    assert accepted.status_code == 200
    [destination] = accepted.data['destinations']
    assert destination['organization']['slug'] == org.slug
    assert destination['role'] == 'waiter'
    login.credentials(HTTP_X_WAITER_ORG=org.slug)
    opened = login.post(POS + 'auth/pass', {'pass': destination['pass']}, format='json')
    assert opened.status_code == 200
    assert opened.data['account']['id'] == mateo.pk
    assert Session.objects.get(account=mateo).restaurant_id == laureles.pk
    attendance = Attendance.objects.get(account=mateo)
    assert attendance.check_out is None
    assert opened.data['attendance_id'] == attendance.pk
    assert sorted(notices.values_list('recipient_id', 'restaurant_id')) == sorted(recipients)
