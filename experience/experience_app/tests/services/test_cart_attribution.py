"""Pruebas de atribución, edición y continuidad del carrito de mesa."""

from dataclasses import replace

import pytest

from experience_app.models import Diner, DinerAccount, TableSession
from experience_app.services.sessions import add_line, cart_view, open_session, update_line
from experience_app.tests.conftest import ANGUS, LIMONADA, TABLE
from experience_app.utils.errors import NotOwner


@pytest.mark.django_db
# Falla si el carrito calcula mal el total con impuestos o atribuye platos e importes al comensal equivocado.
def test_cart_totals_cover_all_three_payment_modes(two_diners):
    """Atrapa un total de mesa o de "lo mío" mal atribuido: pagar lo mío y dividir salen de aquí."""
    session, ana, beto = two_diners
    add_line(session, ana, ANGUS, qty=2)
    add_line(session, beto, LIMONADA, qty=1)
    view = cart_view(session, ana)
    # Totales con impuestos (Angus 43.911 final × 2 + Limonada 9.900): lo que se paga, no la base gravable.
    assert view['total'] == 97722.0
    assert view['mio'] == 87822.0
    assert view['por_comensal'] == [{'comensal': str(ana.id), 'total': 87822.0}, {'comensal': str(beto.id), 'total': 9900.0}]
    assert [line['mio'] for line in view['lineas']] == [True, False]


@pytest.mark.django_db
# Falla si otro comensal puede modificar una línea o su dueño no puede actualizarla.
def test_only_the_owner_can_change_a_line(two_diners):
    """Atrapa que un comensal edite o borre lo que pidió otro."""
    session, ana, beto = two_diners
    line = add_line(session, ana, ANGUS, qty=1)
    with pytest.raises(NotOwner):
        update_line(line, beto, qty=5)
    assert update_line(line, ana, qty=3, note='sin cebolla').qty == 3


@pytest.mark.django_db
@pytest.mark.parametrize('control', [
    'duplicado', 'cuenta-destino', 'cuenta-origen', 'otra-organizacion', 'domicilio',
    'origen-cerrado', 'destino-cerrado',
])
# Falla si una visita no elegible o ambigua se apropia de un borrador al abrir la mesa.
def test_wt133_does_not_reassign_a_draft_without_unique_anonymous_continuity(control):
    """Conserva al dueño persistido si el linaje anónimo no permite elegir un comensal."""
    destination, owner = open_session(TABLE, None)
    expected = add_line(destination, owner, LIMONADA, qty=1)
    origin = replace(TABLE, venue_slug='laureles', table_token='LAURELES', table_number=11, table_id=11)

    if control == 'otra-organizacion':
        origin = replace(origin, restaurant_slug='otra-organizacion')
    elif control == 'domicilio':
        origin = replace(origin, table_token=None, table_number=None, table_id=None)

    origin_session, visitor = open_session(origin, owner.key)
    if control == 'duplicado':
        Diner.objects.create(session=destination, benefit_key=owner.benefit_key)
    elif control in ('cuenta-origen', 'cuenta-destino'):
        subject = visitor if control == 'cuenta-origen' else owner
        subject.account = DinerAccount.objects.create(
            organization_slug=TABLE.restaurant_slug, name='Cuenta QA', email='cuenta@example.invalid', verified=True,
        )
        subject.save(update_fields=['account'])
    elif control in ('origen-cerrado', 'destino-cerrado'):
        closed = origin_session if control == 'origen-cerrado' else destination
        closed.state = TableSession.CLOSED
        closed.save(update_fields=['state'])

    session, diner = open_session(TABLE, visitor.key)
    assert diner.pk != owner.pk
    expected.refresh_from_db()
    assert expected.diner_id == owner.pk
    assert expected.session_id == destination.pk
    assert cart_view(session, diner)['mio'] == 0
    if control == 'destino-cerrado':
        assert session.pk != destination.pk
        assert cart_view(session, diner)['lineas'] == []
    else:
        assert session.pk == destination.pk
        assert cart_view(session, diner)['lineas'][0]['mio'] is False
