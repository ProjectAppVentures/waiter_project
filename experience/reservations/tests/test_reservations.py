from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.core import mail

from reservations.models import Reservation, ReservationSchedule
from reservations.services import deposit_paid, public_deposit
from sales.models import CashShift, Order, Payment
from sales.tests.helpers import call, open_shift
from tables.models import Table
from tenancy.tests.helpers import account, pos_client

pytestmark = pytest.mark.django_db


@pytest.fixture
def s(setup, monkeypatch):
    monkeypatch.setattr("django.utils.timezone.now", lambda: datetime(2026, 10, 2, 15, tzinfo=UTC))
    from accounts.models import Session

    Session.objects.all().update(expires=datetime(2026, 10, 4, tzinfo=UTC))
    setup["table"] = Table.objects.create(floor=setup["r1"].floors.get(), number=1, seats=4)
    setup["table2"] = Table.objects.create(floor=setup["r1"].floors.get(), number=2, seats=4)
    setup["foreign_table"] = Table.objects.create(floor=setup["r2"].floors.get(), number=1, seats=4)
    return setup


def raw(s, **kwargs):
    return {
        "restaurant_id": s["r1"].pk,
        "customer_name": "Ana Pérez",
        "customer_email": "ana@ejemplo.co",
        "customer_phone": "3001234567",
        "people": 2,
        "date": "2026-10-02",
        "time_start": 15,
        "table_ids": [s["table"].pk],
        "notes": "Cumpleaños",
        **kwargs,
    }


def create(s, **kwargs):
    return call(s["client"], "post", "reservations", raw(s, **kwargs), 201)


def schedule(s, **kwargs):
    data = {
        "weekly": {str(i): [[10, 22]] for i in range(7)},
        "overrides": [],
        "rules": {"minNotice": 0, "maxDays": 0},
        **kwargs,
    }
    return call(s["client"], "put", f"reservations/schedule?restaurant_id={s['r1'].pk}", data)


@pytest.mark.parametrize(
    "fields",
    [
        {"time_start": 10.25},
        {"time_start": 9.5},
        {"time_start": 22},
        {"time_start": 23.5},
        {"time_start": True},
        {"people": 0},
        {"baby_chair": "sí"},
        {"prep_minutes": 20},
        {"date": "2026-02-30"},
        {"deposit_amount": 50000001},
        {"time_end": 14},
        {"customer_email": "correo"},
        {"people": 5},
        {"table_ids": []},
        {"customer_name": ""},
        {"time_start": -1},
    ],
)
def test_reservation_validation(s, fields):
    # Falla si se guarda una reserva con hora, capacidad, identidad o importe inválidos.
    call(s["client"], "post", "reservations", raw(s, **fields), 400)
    assert not Reservation.objects.exists()


def test_shared_table_margin_capacity_and_foreign_restaurant(s):
    # Falla si una segunda mesa compartida no bloquea el choque, se ignora el margen o se cruza de sede.
    a = create(s, table_ids=[s["table2"].pk, s["table"].pk], people=8)
    assert a["table_id"] == s["table2"].pk and a["seats"] == 8
    result = call(s["client"], "post", "reservations", raw(s, time_start=13.5), 409)
    assert result["error"] == "reservation_overlap"
    create(s, time_start=13)
    call(s["client"], "post", "reservations", raw(s, table_ids=[s["foreign_table"].pk]), 400)
    assert a["name"] == "RV001" and a["prep_minutes"] == "30"


def test_rules_apply_to_owner_and_slots(s):
    # Falla si el personal elude antelación/ventana o las franjas omiten soon y los días fuera de ventana.
    schedule(s, rules={"minNotice": 120, "maxDays": 3})
    call(s["client"], "post", "reservations", raw(s, time_start=11), 400)
    call(s["client"], "post", "reservations", raw(s, date="2026-10-06"), 400)
    create(s, time_start=12)
    slots = call(s["client"], "get", f"reservations/slots?restaurant_id={s['r1'].pk}&date=2026-10-02")
    assert slots[0] == {"time": 10, "label": "10:00", "past": False, "closed": False, "soon": True}
    assert not slots[4]["soon"]
    assert call(s["client"], "get", f"reservations/slots?restaurant_id={s['r1'].pk}&date=2026-10-06") == []


def test_owner_reservations_are_scoped_by_restaurant(s):
    # Falla si editar la franja o el anticipo en A1 mezcla mesas, agenda o importes de A2.
    day = "2026-10-02"
    owner = s["client"]
    a1, a2 = s["r1"], s["r2"]
    a1_hours = f"reservations/schedule?restaurant_id={a1.pk}"
    a2_hours = f"reservations/schedule?restaurant_id={a2.pk}"
    a1_timeline = f"reservations/timeline?restaurant_id={a1.pk}&date={day}"
    a2_timeline = f"reservations/timeline?restaurant_id={a2.pk}&date={day}"
    a1_slots = f"reservations/slots?restaurant_id={a1.pk}&date={day}"

    baseline_a1 = schedule(s, weekly={str(i): [[12, 22]] for i in range(7)})
    a1_record = ReservationSchedule.objects.get(restaurant=a1)
    call(owner, "put", a2_hours, {**baseline_a1, "weekly": {str(i): [[13, 21]] for i in range(7)}})
    witness = create(
        s,
        date=day,
        restaurant_id=a2.pk,
        table_ids=[s["foreign_table"].pk],
        deposit_amount=24000,
        customer_email="",
    )
    witness_url = f"reservations/{witness['id']}"
    a2_before = call(owner, "get", a2_hours)
    a2_grid_before = call(owner, "get", a2_timeline)
    witness_before = call(owner, "get", witness_url)
    assert (witness_before["deposit_amount"], witness_before["deposit_state"]) == (24000, "pending")
    assert 11 not in [slot["time"] for slot in call(owner, "get", a1_slots)]

    new_a1 = {**baseline_a1, "weekly": {**baseline_a1["weekly"], "4": [[11, 22]]}}
    call(owner, "put", a1_hours, new_a1)
    assert call(owner, "get", a1_hours) == new_a1
    a1_record.refresh_from_db()
    assert (a1_record.restaurant_id, a1_record.weekly) == (a1.pk, new_a1["weekly"])
    assert 11 in [slot["time"] for slot in call(owner, "get", a1_slots)]
    created = create(s, date=day, time_start=11, deposit_amount=15000, customer_email="")
    detail = call(owner, "get", f"reservations/{created['id']}")
    assert (detail["id"], detail["config_id"], detail["table_id"]) == (created["id"], a1.pk, s["table"].pk)
    assert (detail["date"], detail["time_start"], detail["deposit_amount"], detail["deposit_state"]) == (
        day, 11, 15000, "pending",
    )
    grid_a1 = call(owner, "get", a1_timeline)
    assert [(table["id"], row["id"]) for table in grid_a1["tables"] for row in table["reservations"]] == [
        (s["table"].pk, created["id"]),
    ]

    assert call(owner, "get", a2_hours) == a2_before
    grid_a2 = call(owner, "get", a2_timeline)
    assert grid_a2 == a2_grid_before
    assert [(table["id"], row["id"]) for table in grid_a2["tables"] for row in table["reservations"]] == [
        (s["foreign_table"].pk, witness["id"]),
    ]
    assert call(owner, "get", witness_url) == witness_before
    wrong_floor = call(owner, "get", f"{a2_timeline}&floor_id={s['table'].floor_id}", status=404)
    assert (wrong_floor["error"], wrong_floor["message"]) == ("not_found", "No encontramos el piso.")


@pytest.mark.parametrize(
    "bad",
    [
        {"weekly": {"0": []}},
        {"weekly": {str(i): [[12, 11]] for i in range(7)}},
        {"weekly": {str(i): [[10, 12], [11, 13]] for i in range(7)}},
        {"weekly": {str(i): [[10.25, 12]] for i in range(7)}},
        {"rules": {"minNotice": 15}},
        {"rules": {"maxDays": 731}},
        {"rules": {"minNotice": True}},
        {"overrides": [{"date": "2026-02-30"}]},
        {"overrides": [{"date": "2026-10-03", "note": "x" * 81}]},
        {"overrides": [{"date": "2026-10-03"}, {"date": "2026-10-03"}]},
    ],
)
def test_schedule_rejects_bad_shapes(s, bad):
    # Falla si el horario permite franjas superpuestas, fechas imposibles o reglas fuera de límites.
    data = {"weekly": {str(i): [[10, 22]] for i in range(7)}, **bad}
    call(s["client"], "put", f"reservations/schedule?restaurant_id={s['r1'].pk}", data, 400)


def test_override_closed_day_timeline_preserves_old_reservations(s):
    # Falla si acortar el horario invalida reservas existentes, oculta la grilla o impide cambiarles mesas.
    r = create(s, time_start=20)
    schedule(s, overrides=[{"date": "2026-10-02", "ranges": [], "note": "Evento privado"}])
    call(s["client"], "post", "reservations", raw(s), 400)
    assert call(s["client"], "get", f"reservations/slots?restaurant_id={s['r1'].pk}&date=2026-10-02") == []
    changed = call(s["client"], "put", f"reservations/{r['id']}/tables", {"table_ids": [s["table2"].pk]})
    assert changed["table_id"] == s["table2"].pk
    timeline = call(s["client"], "get", f"reservations/timeline?restaurant_id={s['r1'].pk}&date=2026-10-02")
    assert all(slot["closed"] for slot in timeline["slots"])
    assert timeline["tables"][1]["reservations"][0]["id"] == r["id"]


def test_availability_and_excluding_current(s):
    # Falla si la disponibilidad no distingue reserva/capacidad o exclude_id ocupa sus propias mesas.
    r = create(s)
    url = f"reservations/tables?restaurant_id={s['r1'].pk}&date=2026-10-02&time_start=15&people=5&include_unavailable=true"
    rows = call(s["client"], "get", url)
    assert [row["status"] for row in rows] == ["reserved", "unavailable"]
    assert rows[0]["reserved_at"] == "15:00"
    rows = call(s["client"], "get", url.replace("people=5", "people=2") + f"&exclude_id={r['id']}")
    assert all(row["available"] for row in rows)


@pytest.mark.parametrize(
    "hour,expected", [(14, False), (14.5, True), (15, True), (16.49, True), (16.5, False), (23, False)]
)
def test_floor_reserved_only_inside_window(s, monkeypatch, hour, expected):
    # Falla si una reserva inutiliza la mesa antes de preparar o después de terminar, incluso a medianoche.
    r = create(s)
    now = datetime(2026, 10, 2, 5, tzinfo=UTC) + timedelta(hours=hour)
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    floors = call(s["client"], "get", f"floors?restaurant_id={s['r1'].pk}")["floors"]
    value = floors[0]["tables"][0]["reserved_at"]
    assert bool(value) == expected
    if expected:
        assert value["id"] == r["id"] and value["label"] == "15:00"
    plan = call(s["client"], "get", f"floors/{s['table'].floor_id}/plan")
    assert bool(plan["tables"][0]["reserved_at"]) == expected


def test_preorder_price_table_and_seating(s, django_capture_on_commit_callbacks):
    # Falla si el pre-pedido no usa ventas, su principal no sigue el cambio o sentar conserva el turno cerrado.
    open_shift(s)
    with django_capture_on_commit_callbacks(execute=True):
        r = create(s, lines=[{"product_id": s["dish"].pk, "qty": 2, "note": "Sin sal"}])
    assert len(mail.outbox) == 1 and "RV001" in mail.outbox[0].body
    assert r["amount_total"] == 21600 and r["lines"][0]["price_subtotal"] == 20000
    assert Reservation.objects.get(pk=r["id"]).lines.get().price == 10800
    assert not call(s["client"], "get", f"orders?restaurant_id={s['r1'].pk}")["orders"]
    call(s["client"], "put", f"reservations/{r['id']}/tables", {"table_ids": [s["table2"].pk, s["table"].pk]})
    assert Order.objects.get(pk=r["preorder_id"]).table_id == s["table2"].pk
    current = CashShift.objects.get(restaurant=s["r1"], state="open")
    call(s["client"], "post", f"shifts/{current.pk}/close", {"counted_cash": 1000, "notes": ""})
    shift = open_shift(s)
    seated = call(s["client"], "post", f"reservations/{r['id']}/seat")
    assert seated["state"] == "seated"
    assert Order.objects.get(pk=r["preorder_id"]).shift_id == shift["id"]
    assert call(s["client"], "get", f"orders?restaurant_id={s['r1'].pk}")["orders"][0]["id"] == r["preorder_id"]
    call(s["client"], "post", f"reservations/{r['id']}/seat", status=409)
    call(s["client"], "put", f"reservations/{r['id']}/tables", {"table_ids": [s["table"].pk]}, 409)


def test_seat_without_preorder_requires_shift(s):
    # Falla si sentar sin caja deja estado parcial o no crea el pedido vacío en la mesa.
    r = create(s)
    call(s["client"], "post", f"reservations/{r['id']}/seat", status=409)
    assert Reservation.objects.get(pk=r["id"]).state == "confirmed"
    open_shift(s)
    result = call(s["client"], "post", f"reservations/{r['id']}/seat")
    o = Order.objects.get(pk=result["preorder_id"])
    assert o.state == "draft" and o.table_id == s["table"].pk and o.total == 0


@pytest.mark.parametrize("action,state", [("no-show", "no_show"), ("cancel", "cancelled")])
def test_close_cancels_draft_and_emits_event(s, action, state):
    # Falla si cerrar una reserva deja su pre-pedido vivo o no libera el salón en tiempo real.
    from realtime.models import SalesEvent

    open_shift(s)
    r = create(s, lines=[{"product_id": s["dish"].pk, "qty": 1}])
    SalesEvent.objects.all().delete()
    result = call(s["client"], "post", f"reservations/{r['id']}/{action}")
    assert result["state"] == state and result["preorder_state"] == "cancel"
    assert Order.objects.get(pk=r["preorder_id"]).lines.get().cancelled
    assert SalesEvent.objects.filter(restaurant=s["r1"], kind="tables").exists()


def test_deposit_lifecycle_public_exact_idempotent_and_private(s, settings):
    # Falla si el anticipo se modifica pagado, acepta otro monto, duplica conciliación o revela datos privados.
    settings.DINER_PUBLIC_URL = "https://menu.ejemplo.co"
    settings.EXPERIENCE_INTERNAL_KEY = "clave-interna"
    r = create(s)
    assert r["pay_url"] == f"https://menu.ejemplo.co/{s['org'].slug}/{s['r1'].slug}/reserva/{r['pay_token']}"
    url = f"reservations/{r['id']}/deposit"
    assert call(s["client"], "put", url, {"amount": 15000})["deposit_state"] == "pending"
    assert call(s["client"], "put", url, {"amount": 0})["deposit_state"] == "none"
    call(s["client"], "post", url + "/paid", {"reference": "Caja"}, 409)
    call(s["client"], "put", url, {"amount": 15000})
    public = public_deposit(s["org"], r["pay_token"])
    assert set(public) == {
        "code",
        "customer",
        "date",
        "time_label",
        "people",
        "table_number",
        "table_numbers",
        "state",
        "deposit_state",
        "amount_in_cents",
    }
    assert public["customer"] == "Ana" and public["amount_in_cents"] == 1500000
    assert deposit_paid(s["org"], r["pay_token"], "ABC", 14000) == {"paid": False, "reason": "amount_changed"}
    assert deposit_paid(s["org"], r["pay_token"], "ABC", 15000) == {"paid": True, "reason": "paid"}
    assert deposit_paid(s["org"], r["pay_token"], "ABC", 15000) == {"paid": True, "reason": "already_paid"}
    assert not deposit_paid(s["org"], r["pay_token"], "OTRO", 15000)["paid"]
    assert not deposit_paid(s["org"], r["pay_token"], "ABC", 1)["paid"]
    call(s["client"], "put", url, {"amount": 0}, 409)
    assert not Payment.objects.exists() and not Order.objects.exists()
    paid = call(s["client"], "get", f"reservations/{r['id']}")
    assert paid["deposit_paid_at"].endswith("Z")
    r2 = create(s, table_ids=[s["table2"].pk], deposit_amount=1000)
    result = call(s["client"], "post", f"reservations/{r2['id']}/deposit/paid", {"reference": "Transferencia"})
    assert result["deposit_state"] == "paid"


def test_cashier_delegated_reservations_by_date_and_restaurant(s):
    # Falla si el cajero ve reservas sin permiso, mezcla fechas o sedes, o recibe anticipos incorrectos.
    day = "2026-10-02"
    with_deposit = create(s, date=day, deposit_amount=20000)
    without_deposit = create(s, date=day, table_ids=[s["table2"].pk])
    create(s, date="2026-10-03")
    other_restaurant = create(s, date=day, restaurant_id=s["r2"].pk, table_ids=[s["foreign_table"].pk])

    org = s["org"]
    client = pos_client(account(org, "cashier", "cajero", [s["r1"]]))
    agenda_path = f"reservations/timeline?restaurant_id={s['r1'].pk}&date={day}"
    detail_path = f"reservations/{with_deposit['id']}"
    call(client, "get", agenda_path, status=403)
    call(client, "get", detail_path, status=403)

    org.role_policy["cashier"]["views"].append("reservations")
    org.save(update_fields=["role_policy"])

    agenda = call(client, "get", agenda_path)
    visible_ids = sorted(item["id"] for table in agenda["tables"] for item in table["reservations"])
    assert agenda["date"] == day
    assert visible_ids == sorted([with_deposit["id"], without_deposit["id"]])

    detail = call(client, "get", detail_path)
    assert (detail["id"], detail["deposit_amount"], detail["deposit_state"]) == (with_deposit["id"], 20000, "pending")
    detail = call(client, "get", f"reservations/{without_deposit['id']}")
    assert (detail["id"], detail["deposit_amount"], detail["deposit_state"]) == (without_deposit["id"], 0, "none")

    call(client, "get", f"reservations/timeline?restaurant_id={s['r2'].pk}&date={day}", status=404)
    call(client, "get", f"reservations/{other_restaurant['id']}", status=404)


def test_plan_cannot_remove_future_reserved_table(s):
    # Falla si quitar una mesa o archivar su piso destruye una reserva confirmada futura.
    create(s, date="2026-10-03")
    plan = call(s["client"], "get", f"floors/{s['table'].floor_id}/plan")
    plan["tables"] = []
    plan.pop("background_size", None)
    plan.pop("background", None)
    failure = call(s["client"], "put", f"floors/{s['table'].floor_id}/plan", plan, 409)
    assert failure["error"] == "table_reserved"
    assert Table.objects.filter(pk=s["table"].pk).exists()


@pytest.fixture
def admin_a1(s):
    return pos_client(account(s["org"], "admin", "encargado", [s["r1"]]))


def test_admin_reservation_lifecycle_a1(s, admin_a1, monkeypatch, settings):
    # Falla si el encargado pierde la reserva, el anticipo o el pre-pedido entre el alta y la llegada.
    now = datetime(2026, 10, 2, 14, 29, tzinfo=ZoneInfo(s["org"].timezone))
    monkeypatch.setattr("django.utils.timezone.now", lambda: now.astimezone(UTC))
    settings.DINER_PUBLIC_URL = "https://menu.ejemplo.co"
    day = now.date().isoformat()
    shift = open_shift(s)
    created = call(
        admin_a1,
        "post",
        "reservations",
        raw(
            s,
            date=day,
            prep_minutes=30,
            customer_email="",
            deposit_amount=15000,
            lines=[{"product_id": s["dish"].pk, "qty": 1}],
        ),
        201,
    )
    url = f"reservations/{created['id']}"
    assert (created["people"], created["table_id"], created["prep_minutes"]) == (2, s["table"].pk, "30")
    assert (created["deposit_amount"], created["deposit_state"]) == (15000, "pending")
    assert created["pay_url"] == f"https://menu.ejemplo.co/{s['org'].slug}/{s['r1'].slug}/reserva/{created['pay_token']}"
    preorder = Order.objects.get(pk=created["preorder_id"], restaurant=s["r1"])
    line = preorder.lines.get(product_id=s["dish"].pk)
    assert line.qty == 1
    orders_url = f"orders?restaurant_id={s['r1'].pk}"
    assert not call(admin_a1, "get", orders_url)["orders"]

    timeline = call(admin_a1, "get", f"reservations/timeline?restaurant_id={s['r1'].pk}&date={day}")
    row = next(table for table in timeline["tables"] if table["id"] == s["table"].pk)
    assert [(card["id"], card["hold_label"]) for card in row["reservations"]] == [(created["id"], "14:30")]
    plan_url = f"floors/{s['table'].floor_id}/plan"
    before = call(admin_a1, "get", plan_url)
    assert next(table for table in before["tables"] if table["id"] == s["table"].pk)["reserved_at"] is None
    now += timedelta(minutes=1)
    after = call(admin_a1, "get", plan_url)
    reserved = next(table for table in after["tables"] if table["id"] == s["table"].pk)["reserved_at"]
    assert reserved["id"] == created["id"]

    reference = "Transferencia simulada"
    call(admin_a1, "post", f"{url}/deposit/paid", {"reference": reference})
    paid = call(admin_a1, "get", url)
    assert (paid["id"], paid["deposit_amount"], paid["deposit_state"]) == (created["id"], 15000, "paid")
    assert paid["deposit_reference"] == reference

    call(admin_a1, "put", f"{url}/tables", {"table_ids": [s["table2"].pk]})
    moved = call(admin_a1, "get", url)
    assert (moved["id"], moved["table_id"], moved["preorder_id"]) == (created["id"], s["table2"].pk, preorder.pk)
    preorder.refresh_from_db()
    assert preorder.table_id == s["table2"].pk

    call(admin_a1, "post", f"{url}/seat")
    seated = call(admin_a1, "get", url)
    assert (seated["id"], seated["state"], seated["preorder_id"]) == (created["id"], "seated", preorder.pk)
    preorder.refresh_from_db()
    assert (preorder.table_id, preorder.shift_id) == (s["table2"].pk, shift["id"])
    kept_line = preorder.lines.get()
    assert (kept_line.pk, kept_line.product_id, kept_line.qty) == (line.pk, s["dish"].pk, 1)
    assert [order["id"] for order in call(admin_a1, "get", orders_url)["orders"]] == [preorder.pk]


@pytest.mark.parametrize("action,state", [("no-show", "no_show"), ("cancel", "cancelled")], ids=["no-show", "cancel"])
def test_admin_terminal_reservation_a1(s, admin_a1, monkeypatch, action, state):
    # Falla si el encargado cierra una reserva pero deja su mesa o pre-pedido activos.
    from realtime.models import SalesEvent

    now = datetime(2026, 10, 2, 14, 30, tzinfo=ZoneInfo(s["org"].timezone)).astimezone(UTC)
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    open_shift(s)
    created = call(
        admin_a1, "post", "reservations",
        raw(s, customer_email="", lines=[{"product_id": s["dish"].pk, "qty": 1}]),
        201,
    )
    assert created["state"] == "confirmed"
    plan_url = f"floors/{s['table'].floor_id}/plan"
    before = call(admin_a1, "get", plan_url)
    reserved = next(table for table in before["tables"] if table["id"] == s["table"].pk)["reserved_at"]
    assert reserved["id"] == created["id"]
    events = SalesEvent.objects.filter(restaurant=s["r1"], kind="tables")
    before_events = events.count()

    url = f"reservations/{created['id']}"
    call(admin_a1, "post", f"{url}/{action}")
    closed = call(admin_a1, "get", url)
    assert (closed["id"], closed["state"], closed["preorder_id"]) == (created["id"], state, created["preorder_id"])
    preorder = Order.objects.get(pk=created["preorder_id"])
    assert preorder.state == "cancelled" and preorder.lines.get().cancelled
    after = call(admin_a1, "get", plan_url)
    assert next(table for table in after["tables"] if table["id"] == s["table"].pk)["reserved_at"] is None
    assert events.count() == before_events + 1


def test_admin_schedule_and_reservation_limits_a1(s, admin_a1):
    # Falla si el horario de A1 no se guarda, rompe reservas previas o permite escribir fuera de sede o rol.
    restaurant_id = s["r1"].pk
    schedule_url = f"reservations/schedule?restaurant_id={restaurant_id}"
    other_url = f"reservations/schedule?restaurant_id={s['r2'].pk}"
    previous_a2 = call(s["client"], "get", other_url)
    previous_a1 = call(admin_a1, "get", schedule_url)
    closed_day = "2026-10-03"
    existing = call(admin_a1, "post", "reservations", raw(s, date=closed_day, customer_email=""), 201)
    updated = {
        "weekly": {**previous_a1["weekly"], "4": [[11, 22]]},
        "overrides": [{"date": closed_day, "ranges": [], "note": "Cerrado"}],
        "rules": {"minNotice": 0, "maxDays": 3},
    }
    call(admin_a1, "put", schedule_url, updated)
    assert call(admin_a1, "get", schedule_url) == updated

    for day in (closed_day, "2026-10-06"):
        assert call(admin_a1, "get", f"reservations/slots?restaurant_id={restaurant_id}&date={day}") == []
        call(admin_a1, "post", "reservations", raw(s, date=day, customer_email=""), 400)

    preserved = call(admin_a1, "get", f"reservations/{existing['id']}")
    assert (preserved["id"], preserved["state"]) == (existing["id"], "confirmed")
    assert list(Reservation.objects.filter(restaurant=s["r1"]).values_list("pk", flat=True)) == [existing["id"]]
    call(admin_a1, "get", other_url, status=404)
    call(admin_a1, "put", other_url, updated, 404)
    assert call(s["client"], "get", other_url) == previous_a2

    org = s["org"]
    org.role_policy["cashier"]["views"].append("reservations")
    org.save(update_fields=["role_policy"])
    delegated = pos_client(account(org, "cashier", "cajero", [s["r1"]]))
    assert call(delegated, "get", schedule_url) == updated
    call(delegated, "put", schedule_url, previous_a1, 403)
    assert call(admin_a1, "get", schedule_url) == updated
