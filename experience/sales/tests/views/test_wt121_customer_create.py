"""Cobertura de alta de pedidos con un cliente registrado desde Mesas."""

from uuid import uuid4

import pytest

from loyalty.models import Customer
from sales.models import Order, OrderLine
from sales.policy import default_role_policy
from sales.tests.helpers import BASE, line, open_shift
from tables.models import Table
from tenancy.tests.helpers import account, organization, pos_client

pytestmark = pytest.mark.django_db

@pytest.fixture
def wt121_context(setup):
    """Prepara dos sedes, el mesero de A1 y clientes separados por organización."""
    s = setup
    open_shift(s)
    table = Table.objects.create(floor=s["r1"].floors.get(), number=10)
    actor = account(s["org"], "waiter", "mesero-wt121", restaurants=[s["r1"]])
    own = Customer.objects.create(organization=s["org"], name="Cliente propio WT-121")
    inactive = Customer.objects.create(organization=s["org"], name="Cliente inactivo", active=False)
    other_org = organization("wt121-otra-organizacion")
    foreign = Customer.objects.create(organization=other_org, name="Cliente de B WT-121")
    payload = {
        "restaurant_id": s["r1"].pk, "uuid": str(uuid4()), "service": "dine_in",
        "table_id": table.pk, "lines": [line(s)], "fire": False,
    }
    return s, actor, own, inactive, foreign, payload


# Falla si el alta requiere cobro para vincular el cliente propio, acepta otro nombre o duplica un reintento.
def test_wt121_create_with_customer(wt121_context):
    """Comprueba el vínculo, el nombre del cliente y el reintento idempotente."""
    s, actor, own, _, _, payload = wt121_context
    client = pos_client(actor)
    data = {**payload, "customer_id": own.pk, "customer_name": "Nombre no confirmado"}
    first = client.post(BASE + "orders", data, format="json")
    assert first.status_code == 201, first.data
    saved = Order.objects.get(pk=first.data["order"]["id"])
    assert (saved.customer_id, saved.customer_name, saved.restaurant_id, saved.organization_id, saved.created_by_id) == (
        own.pk, own.name, s["r1"].pk, s["org"].pk, actor.pk,
    )
    retry = client.post(BASE + "orders", data, format="json")
    assert retry.status_code == 200, retry.data
    assert retry.data["order"]["id"] == saved.pk
    assert Order.objects.get(uuid=payload["uuid"]).customer_id == own.pk
    assert not saved.payments.exists()


# Falla si sin selección se exige elegir cliente o el nombre libre se vuelve una relación.
@pytest.mark.parametrize("name", ["", "Nombre libre WT-121"])
def test_wt121_create_without_customer(wt121_context, name):
    """Comprueba las altas sin cliente, incluido el nombre libre."""
    _, actor, _, _, _, payload = wt121_context
    response = pos_client(actor).post(BASE + "orders", {**payload, "customer_name": name}, format="json")
    assert response.status_code == 201, response.data
    saved = Order.objects.get(pk=response.data["order"]["id"])
    assert (saved.customer_id, saved.customer_name) == (None, name)


# Falla si un cliente ajeno o inactivo, o una sede ajena, permiten dejar un pedido parcial.
@pytest.mark.parametrize("scope", ["foreign", "inactive", "restaurant"])
def test_wt121_rejects_out_of_scope_without_writing(wt121_context, scope):
    """Exige el rechazo de referencias fuera de alcance antes de escribir."""
    s, actor, own, inactive, foreign, payload = wt121_context
    data = {**payload, "customer_id": own.pk}
    if scope == "restaurant":
        data["restaurant_id"] = s["r2"].pk
    else:
        data["customer_id"] = (foreign if scope == "foreign" else inactive).pk
    order_count = Order.objects.count()
    line_count = OrderLine.objects.count()
    response = pos_client(actor).post(BASE + "orders", data, format="json")
    assert (response.status_code, response.data["error"]) == (404, "not_found"), response.data
    assert (Order.objects.count(), OrderLine.objects.count()) == (order_count, line_count)


# Falla si el nuevo campo abre el alta a quien no tiene create_orders o amplía las acciones de cobro.
def test_wt121_preserves_creation_and_charging_permissions(wt121_context):
    """Comprueba que las guardas del alta, la edición y el cobro siguen aplicándose."""
    s, actor, own, _, _, payload = wt121_context
    client = pos_client(actor)
    response = client.post(BASE + "orders", payload, format="json")
    assert response.status_code == 201, response.data
    saved = Order.objects.get(pk=response.data["order"]["id"])
    route = BASE + f"orders/{saved.pk}"
    assert client.patch(route, {"customer_id": own.pk}, format="json").status_code == 403
    assert client.post(route + "/pay", {}, format="json").status_code == 403
    assert not saved.payments.exists()

    policy = default_role_policy()
    policy["waiter"]["actions"].remove("create_orders")
    s["org"].role_policy = policy
    s["org"].save(update_fields=["role_policy"])
    blocked_payload = {**payload, "uuid": str(uuid4()), "customer_id": own.pk}
    blocked = client.post(BASE + "orders", blocked_payload, format="json")
    assert (blocked.status_code, blocked.data["error"]) == (403, "forbidden")
    assert not Order.objects.filter(uuid=blocked_payload["uuid"]).exists()
