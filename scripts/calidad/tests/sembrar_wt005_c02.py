"""Prepara exclusivamente el corte ficticio que se exporta en el CI de retoma."""

import json
import sys
from pathlib import Path

checkout, profile = map(Path, sys.argv[1:])
sys.path.insert(0, str(checkout / "scripts/calidad"))
from seed_perfil_qa import (
    MANIFEST,
    configure_django,
    inspect_mysql,
    load_config,
    mysql_identity,
    private_json,
    schema_identity,
)

config = load_config(profile)
assert config["owner"] == "CI" and config["profile"] == "caja-cerrada"
inspect_mysql(config)
manifest = private_json(Path(config["state_dir"]) / MANIFEST)
assert manifest["state"] == "listo" and manifest["config"] == config
access = private_json(Path(config["credentials_ref"]))
configure_django(config, access["db_password"])

from accounts.models import Account, LoginPass, Session
from catalog.models import Category, Product
from django.db import connection, transaction
from django.utils import timezone
from experience_app.adapters.core.pos import resolve
from experience_app.services import catalog, orders, sessions
from sales.models import CashShift, Order
from tables.models import Table
from tenancy.models import Restaurant

connection.settings_dict["NAME"] = config["db"]["name"]
assert mysql_identity(connection, config["db"]["name"]) == manifest["database"]["server_uuid"]
schema = schema_identity(connection)
assert schema == manifest["schema_version"]
namespace = config["namespace"]
with transaction.atomic():
    account = Account.objects.get(username="mesero", organization__slug=f"{namespace}-a")
    principal = Table.objects.get(floor__restaurant__organization_id=account.organization_id, number=1)
    site = principal.floor.restaurant
    secondary = (Restaurant.objects.filter(organization_id=site.organization_id).exclude(pk=site.pk).get())
    other = Restaurant.objects.get(organization__slug=f"{namespace}-b")
    tables = {"principal": principal, "otra_mesa": Table.objects.create(floor=principal.floor, number=2),
              "otra_sede": Table.objects.create(floor=secondary.floors.get(), number=1),
              "otra_organizacion": Table.objects.create(floor=other.floors.get(), number=1)}
    cashier = Account.objects.get(username="cajero", organization_id=site.organization_id)
    shift = CashShift.objects.create(restaurant=site, opened_by=cashier, opening_cash=0)
    category = Category.objects.create(organization=site.organization, name="Carta ficticia para retoma")
    dish = Product.objects.create(organization=site.organization, name="Arepa QA retoma", kind="dish", price=18000)
    dish.categories.add(category)
    tenant = resolve(site.organization.slug, site.slug, principal.token)
    visit, diner = sessions.open_session(tenant, None)
    sessions.add_line(visit, diner, catalog.find_product(tenant, dish.pk), 1)
    order, created = orders.confirm(visit, diner, prepay=True)
    assert created and order.total == 18000 and order.state == order.CHECKOUT
    # Identifica el corte exacto del ticket aun si la receta general asigna otro número inicial.
    Order.objects.filter(pk=order.odoo_order_id, uuid=order.pk, state="draft").update(number="DI-001")
    assert Order.objects.filter(pk=order.odoo_order_id, number="DI-001", table=principal, shift=shift).exists()
    import secrets
    from datetime import timedelta
    expires = timezone.now() + timedelta(hours=1)
    Session.objects.create(account=account, restaurant=site, token_hash=secrets.token_hex(32), expires=expires)
    LoginPass.objects.create(account=account, token_hash=secrets.token_hex(32), expires=expires)

with connection.cursor() as cur:
    cur.execute("SELECT VERSION()")
    version, = cur.fetchone()
print(json.dumps({"source_mysql": version, "schema": schema, "scenario": {
    "actor": account.username, "actor_id": account.pk, "shift": shift.pk, "visit": str(visit.pk),
    "order": str(order.pk), "tables": {role: table.pk for role, table in tables.items()},
}}))
