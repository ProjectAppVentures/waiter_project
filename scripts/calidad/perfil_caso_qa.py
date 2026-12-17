"""Datos ficticios y lecturas de admisión de los casos de producto autorizados."""

import base64
import secrets
from pathlib import Path

from perfil_caja_cerrada import create
from seed_perfil_qa import matches, require

PLATFORM_ACTORS = {"opera.qa": "operator", "administra.qa": "admin"}


def platform_credentials():
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    return {"platform": {actor: secrets.token_urlsafe(20) for actor in PLATFORM_ACTORS},
            "totp": {"administra.qa": base64.b32encode(secrets.token_bytes(20)).decode()},
            "master_key_qa": "wt127:" + key}


def mfa_environment(access):
    key = access.get("master_key_qa")
    require(matches(key, r"wt127:[A-Za-z0-9_-]{43}", 49), "Falta la llave de la copia ficticia de Plataforma.")
    return {"PAYMENTS_MASTER_KEYS": key, "PAYMENTS_LIVE_ENABLED": "false"}


def paid_history(config):
    from accounts.models import Account
    from catalog.models import Product
    from historial_ronda import order_at, paid_c07, require_test_database
    from sales.models import CashShift
    from sales.policy import default_role_policy
    from tables.models import Table
    from tenancy.models import Restaurant

    require_test_database()
    namespace = config["namespace"]
    a1 = Restaurant.objects.get(organization__slug=f"{namespace}-a", slug="sede-uno")
    a2 = Restaurant.objects.get(organization=a1.organization, slug="sede-dos")
    b1 = Restaurant.objects.get(organization__slug=f"{namespace}-b", slug="sede-uno")
    cashier = Account.objects.get(organization=a1.organization, username="cajero")
    owner = Account.objects.get(organization=a1.organization, username="dueno")
    foreign_actor = Account.objects.get(organization=b1.organization, username="mesero.b1")
    policy = default_role_policy()
    policy["cashier"]["views"].append("history")
    org = a1.organization
    org.role_policy = policy
    org.save(update_fields=["role_policy"])
    for site, opener in ((a1, cashier), (a2, owner), (b1, foreign_actor)):
        CashShift.objects.create(restaurant=site, opened_by=opener)
    witness_dish = Product.objects.create(organization=b1.organization, name="Testigo B1 C-07", kind="dish", price=17000)
    table = Table.objects.get(floor=a1.floors.get(), number=1)
    order, dish = paid_c07(a1, cashier, table, "DI-WT127-C07", "QA-WT127-C07")
    witnesses = (
        order_at(a2, owner, [dish], "takeout", "TA-WT127-A2"),
        order_at(b1, foreign_actor, [witness_dish], "takeout", "TA-WT127-B1"),
    )
    return {"actor": cashier.pk, "pedido": order.pk, "testigos": [witness.pk for witness in witnesses]}


def platform_modules(config, credentials):
    from django.contrib.auth.hashers import make_password
    from experience_app.payments.crypto import encrypt
    from tenancy.models import Organization, OrganizationModule, PlatformUser, Restaurant

    passwords = credentials.get("platform", {})
    require(set(passwords) == set(PLATFORM_ACTORS) and all(
        isinstance(password, str) and 8 <= len(password) <= 128 for password in passwords.values()),
        "Faltan accesos privados de los dos actores ficticios de Plataforma.")
    seed = credentials.get("totp", {}).get("administra.qa")
    require(matches(seed, r"[A-Z2-7]{32}", 32), "Falta el segundo factor ficticio del administrador.")
    for user, role in PLATFORM_ACTORS.items():
        admin = role == "admin"
        PlatformUser.objects.create(
            username=user, name=f"WT-127 {role}", email=f"{user}@example.test", role=role,
            active=True, activated=True, password=make_password(passwords[user]),
            two_factor=admin, totp_secret=encrypt({"secret": seed}) if admin else "",
        )
    org = Organization.objects.get(slug=f'{config["namespace"]}-a')
    site = Restaurant.objects.get(organization=org, slug="sede-dos")
    OrganizationModule.objects.create(organization=org, restaurant=site, key="reservas", active=False)
    return {"organizacion": str(org.pk), "sede_testigo": site.pk}


def create_product_fixture(config, credentials):
    from django.db import transaction

    with transaction.atomic():
        create(config, credentials["accounts"])
        if config["admission"]["caso"] == "WT-022-C01":
            return paid_history(config)
        return platform_modules(config, credentials)


def paid_context(selector, scenario):
    from accounts.models import Account
    from historial_ronda import C07_TOTALS
    from sales.models import CashShift, Order, Payment
    from sales.policy import can

    cashier = Account.objects.get(pk=scenario["actor"])
    order = Order.objects.select_related("restaurant", "organization").get(pk=scenario["pedido"])
    site = order.restaurant
    own_shift = CashShift.objects.filter(pk=order.shift_id, restaurant=site, state="open", closed_at__isnull=True).exists()
    payment = Payment.objects.get(order=order)
    witnesses = list(Order.objects.filter(pk__in=scenario["testigos"]).order_by("pk"))
    breakdown = {column: getattr(order, column) for column in C07_TOTALS}
    require(breakdown == C07_TOTALS, "El pedido de Historial requiere subtotal, impuesto, propina y total del caso.")
    require(cashier.active and cashier.activated and cashier.username == selector["usuario"]
            and cashier.role == selector["rol"] and cashier.organization_id == order.organization_id
            and cashier.restaurants.filter(pk=site.pk).exists() and can(cashier, "history")
            and order.organization.slug == selector["organizacion"] and site.slug == selector["sede_slug"]
            and site.active and own_shift and order.state == "paid" and order.total > 0
            and payment.amount == order.total and len(witnesses) == 2
            and all(witness.restaurant_id != site.pk for witness in witnesses)
            and {witness.organization_id == order.organization_id for witness in witnesses} == {True, False},
            "El cajero, la sede, el permiso de Historial o el pedido pagado difieren de la receta.")
    return {**selector, "actor_id": cashier.pk, "sede_id": site.pk, "org_id": str(order.organization_id),
            "pedido_id": order.pk, "pedido_uuid": str(order.uuid), "numero": order.number, "estado": "paid",
            "caja_id": order.shift_id, "total": str(order.total), "pago_id": payment.pk,
            "desglose": {column: int(value) for column, value in breakdown.items()},
            "testigos": [{"pedido_id": row.pk, "sede_id": row.restaurant_id,
                          "org_id": str(row.organization_id)} for row in witnesses]}


def module_contexts(selectors, scenario):
    from tenancy.models import Organization, PlatformUser, Restaurant
    from tenancy.modules import resolved_modules

    org = Organization.objects.get(pk=scenario["organizacion"])
    site = Restaurant.objects.get(pk=scenario["sede_testigo"], organization=org, slug="sede-dos")
    company = {row["key"]: row for row in resolved_modules(org)}
    local = {row["key"]: row for row in resolved_modules(org, site)}
    require(all(scope["inventario"]["active"] is True and scope["inventario"]["source"] == "plan"
                for scope in (company, local))
            and company["reservas"]["active"] is True and company["reservas"]["source"] == "plan"
            and local["reservas"]["active"] is False and local["reservas"]["source"] == "restaurant",
            "Se requiere Inventario por plan y la excepción local de Reservas en A2.")
    contexts = {}
    for key, selector in selectors.items():
        actor = PlatformUser.objects.get(username=selector["usuario"])
        require(actor.active and actor.activated and actor.role == selector["rol"]
                and actor.two_factor is selector["segundo_factor"] and org.slug == selector["organizacion"], "El rol de Plataforma difiere del caso.")
        contexts[key] = {**selector, "actor_id": actor.pk, "org_id": str(org.pk), "sede_testigo_id": site.pk,
                         "inventario": True, "inventario_origen": company["inventario"]["source"],
                         "excepcion_a2": False, "excepcion_a2_modulo": local["reservas"]["key"]}
    require(len({context["actor_id"] for context in contexts.values()}) == len(contexts),
            "Se requieren actores de Plataforma distintos.")
    return contexts


def product_inventory(config, scenario):
    from experience_app.models import PaymentAttempt
    from notifications.models import Notification
    from sales.models import CashMove, CashShift, Course, Order, Payment, Refund
    from tables.models import Table

    admission = config["admission"]
    selectors = admission["contextos"]
    contexts = ({"cajero": paid_context(selectors["cajero"], scenario)}
                if admission["caso"] == "WT-022-C01" else module_contexts(selectors, scenario))
    mail = Path(config["state_dir"]) / "mail"
    require(mail.is_dir() and not mail.is_symlink(), "El correo debe quedar en el sumidero privado de la copia.")
    return {"contextos": contexts, "efectos": {
        "cajas": CashShift.objects.count(), "movimientos": CashMove.objects.count(),
        "pedidos": Order.objects.count(), "pagos": Payment.objects.count(), "reembolsos": Refund.objects.count(),
        "intentos_pago": PaymentAttempt.objects.count(), "comandas": Course.objects.count(),
        "avisos": Notification.objects.count(), "llamadas": Table.objects.exclude(call="none").count(),
        "correos": sum(1 for _ in mail.iterdir()),
    }}
