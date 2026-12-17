"""Regresión WT-003-C01 del cierre de sesión con la caja cerrada."""
from datetime import UTC, datetime

import pytest

from accounts.models import Attendance, Session
from sales.models import CashShift, Order, Payment
from tenancy.tests.helpers import account, organization, pos_client, restaurant

BASE = '/api/pos/v1'


@pytest.mark.django_db
def test_h01_logout_waiter_with_closed_cash_only_closes_own_session_and_attendance():
    """A1 conserva la asistencia hasta salir y el cierre se limita a esa identidad."""
    org = organization()
    a1, a2, b = restaurant(org, 'a1'), restaurant(org, 'a2'), restaurant(organization('otro-cliente'), 'b')
    waiter = account(org, 'waiter', 'mesera.a1', [a1])
    control_a2 = account(org, 'waiter', 'mesera.a2', [a2])
    control_b = account(b.organization, 'waiter', 'mesera.b', [b])
    closed_at = datetime(2026, 10, 1, 16, tzinfo=UTC)
    CashShift.objects.create(restaurant=a1, state='closed', opened_by=waiter, closed_by=waiter, closed_at=closed_at)
    client = pos_client(waiter)
    other_clients = [pos_client(control_a2), pos_client(control_b)]
    control_scope = [control_a2, control_b]
    other_sessions = list(Session.objects.filter(account__in=control_scope).order_by('pk').values_list('pk', flat=True))
    other_attendances = list(Attendance.objects.filter(account__in=control_scope).order_by('pk')
                             .values_list('pk', 'check_in', 'check_out'))
    attendance = Attendance.objects.get(account=waiter)
    original_token = client.cookies['waiter_sid'].value
    before = client.get(BASE+'/auth/me')

    assert before.status_code == 200
    assert before.data['attendance_id'] == attendance.pk
    assert before.data['restaurants'] == [{'id': a1.pk, 'name': 'A1', 'cash_open': False}]
    assert attendance.check_out is None
    response = client.post(BASE+'/auth/logout')

    assert response.status_code == 200
    assert response.data['ok'] is True
    assert str(response.cookies['waiter_sid']['max-age']) == '0'
    attendance_after = Attendance.objects.get(account=waiter)
    assert (attendance_after.pk, attendance_after.check_in) == (attendance.pk, attendance.check_in)
    assert attendance_after.check_out >= attendance.check_in
    assert not Session.objects.filter(account=waiter).exists()
    client.cookies['waiter_sid'] = original_token
    assert client.get(BASE+'/auth/me').status_code == 401
    assert [other.get(BASE+'/auth/me').status_code for other in other_clients] == [200, 200]
    assert list(Session.objects.filter(account__in=control_scope).order_by('pk')
                .values_list('pk', flat=True)) == other_sessions
    assert list(Attendance.objects.filter(account__in=control_scope).order_by('pk')
                .values_list('pk', 'check_in', 'check_out')) == other_attendances
    assert list(CashShift.objects.values_list('restaurant_id', 'state', 'closed_at')) == [(a1.pk, 'closed', closed_at)]
    assert (Order.objects.count(), Payment.objects.count()) == (0, 0)
