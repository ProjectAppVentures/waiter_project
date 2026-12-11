"""Semilla, aplicación y lecturas MySQL de la ronda aislada de WT-093-C04."""

import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import sys

import pasarela_modulos_ronda as pasarela

EXPERIENCE = Path(__file__).resolve().parents[2] / "experience"
sys.path.insert(0, str(EXPERIENCE))

IMPORTE = 22000
PLATO = "Bowl Andino QA C04"
MODULOS = ("asistente_menu", "pagos_en_linea", "fidelizacion")


def configurar_django(config):
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "experience_project.settings")
    os.environ["PAYMENTS_MASTER_KEYS"] = config["master_keys"]
    from django.conf import settings
    from django.db import connection

    db = connection.settings_dict
    if (
        settings.IS_PRODUCTION or settings.IS_STAGING
        or db["ENGINE"] != "django.db.backends.mysql" or db["HOST"] != "127.0.0.1"
        or not db["NAME"].startswith("test_waiter_qa_ui") or db["NAME"] != db["TEST"]["NAME"]
    ):
        raise SystemExit(f"{pasarela.CASE} requiere el MySQL local de navegador nombrado para la ronda.")


def sesion_plataforma(org):
    from django.contrib.auth.hashers import make_password
    from django.utils import timezone
    from rest_framework.test import APIClient

    from experience_app.payments.crypto import encrypt
    from tenancy.models import PlatformUser
    from tenancy.two_factor import totp

    clave = secrets.token_urlsafe(24)
    secreto = base64.b32encode(secrets.token_bytes(20)).decode("ascii")
    actor = PlatformUser.objects.create(
        username=org.slug, email=f"{org.slug}@example.invalid", name="Administrador QA C04",
        role="admin", activated=True, password=make_password(clave), two_factor=True,
        totp_secret=encrypt({"secret": secreto}),
    )
    cliente = APIClient(HTTP_HOST="127.0.0.1")
    entrada = cliente.post("/api/platform/v1/auth/login", {"login": actor.username, "password": clave}, format="json")
    if entrada.status_code != 200 or not entrada.data.get("two_factor"):
        raise RuntimeError(f"La cuenta ficticia de {pasarela.CASE} no recibió su desafío de plataforma.")
    codigo = totp(secreto, int(timezone.now().timestamp()) // 30)
    sesion = cliente.post(
        "/api/platform/v1/auth/2fa/verify",
        {"challenge": entrada.data["challenge"], "code": codigo}, format="json",
    )
    if sesion.status_code != 200 or sesion.data["user"]["id"] != actor.pk:
        raise RuntimeError(f"El segundo factor no acreditó al administrador ficticio de {pasarela.CASE}.")
    return {"id": actor.pk, "cookie": sesion.cookies["waiter_platform_sid"].value}


def sembrar(config):
    from django.db import transaction
    from django.utils import timezone

    from accounts.models import Account
    from catalog.models import Category, Product
    from catalog.services import seed_organization as sembrar_catalogo
    from experience_app.adapters.core.pos import resolve
    from experience_app.models import DinerAccount, DinerFavorite, Order as DinerOrder, PaymentGateway
    from experience_app.services import catalog, orders, sessions
    from sales.models import CashShift
    from sales.services import seed_organization as sembrar_ventas, seed_restaurant
    from tables.models import Table
    from tenancy.models import Organization, Restaurant

    with transaction.atomic():
        org = Organization.objects.create(slug=config["organization"], name="Burger House QA C04", plan="completo", status="active")
        sembrar_catalogo(org)
        sembrar_ventas(org)
        owner = Account.objects.create(
            organization=org, username="propietario-c04", email=f"owner-{org.slug}@example.invalid",
            name="Propietario QA C04", role="owner", activated=True,
        )
        categoria = Category.objects.create(organization=org, name="Platos QA C04")
        plato = Product.objects.create(organization=org, name=PLATO, kind="dish", price=IMPORTE)
        plato.categories.add(categoria)
        cuenta = DinerAccount.objects.create(
            organization_slug=org.slug, name="Comensal QA C04", email=f"diner-{org.slug}@example.invalid",
            verified=True, verified_at=timezone.now(), accepts_data=True, discount_used_at=timezone.now(),
        )
        DinerFavorite.objects.create(account=cuenta, restaurant_slug=org.slug, venue_slug="", product_id=plato.pk)
        actor = sesion_plataforma(org)
        mesas = []
        pedido = None
        for slug, nombre, numeros in (("poblado", "Poblado", (1, 2)), ("laureles", "Laureles", (7,))):
            sede = Restaurant.objects.create(organization=org, slug=slug, name=nombre)
            seed_restaurant(sede)
            owner.restaurants.add(sede)
            CashShift.objects.create(restaurant=sede, opened_by=owner, opening_cash=0)
            PaymentGateway.objects.create(
                restaurant_slug=org.slug, venue_slug=sede.slug, provider="wompi", environment="test",
                enabled=True, public_key=config["public_key"],
            )
            piso = sede.floors.get()
            for numero in numeros:
                mesa = Table.objects.create(floor=piso, number=numero)
                contexto = resolve(org.slug, sede.slug, mesa.token)
                visita, comensal = sessions.open_session(contexto, None)
                comensal.account = cuenta
                comensal.save(update_fields=["account"])
                mesas.append({
                    "venue": slug, "venue_id": sede.pk, "table": numero, "qr": mesa.token,
                    "visit": str(visita.pk), "cookie": comensal.key,
                })
                if numero == 1:
                    sessions.add_line(visita, comensal, catalog.find_product(contexto, plato.pk), 1)
                    pedido, creado = orders.confirm(visita, comensal, prepay=True)
                    if not creado or pedido.state != DinerOrder.CHECKOUT or pedido.total != IMPORTE or not pedido.odoo_order_id:
                        raise RuntimeError(
                            f"El pedido testigo de {pasarela.CASE} requiere saldo y vínculo con el POS "
                            f"(creado={creado}, estado={pedido.state}, total={pedido.total}, vinculado={bool(pedido.odoo_order_id)})."
                        )

    if pedido is None:
        raise RuntimeError(f"La semilla de {pasarela.CASE} carece del pedido de Poblado.")
    manifiesto = {
        "case": pasarela.CASE, "organization": org.slug, "platform": actor, "tables": mesas,
        "order": str(pedido.pk), "pos_order": pedido.odoo_order_id, "product": {"id": plato.pk, "name": PLATO},
    }
    with (pasarela.directorio() / "fixture.json").open("x", encoding="utf-8") as handle:
        json.dump(manifiesto, handle)


def leer_corte(config):
    from experience_app.models import Order as DinerOrder, PaymentAttempt
    from sales.models import Order, Payment
    from tenancy.models import Organization, OrganizationModule, PlatformAudit
    from tenancy.modules import resolved_modules

    datos = json.loads((pasarela.directorio() / "fixture.json").read_text(encoding="utf-8"))
    org = Organization.objects.get(slug=config["organization"])
    if (datos["case"], datos["organization"]) != (pasarela.CASE, org.slug):
        raise RuntimeError("Los identificadores de la semilla no corresponden a este simulador.")
    pedido = DinerOrder.objects.select_related("session").get(pk=datos["order"], session__restaurant_slug=org.slug)
    pos = Order.objects.get(pk=datos["pos_order"], organization=org, uuid=pedido.pk)
    reglas = list(
        OrganizationModule.objects.filter(organization=org).order_by("id").values("key", "restaurant_id", "active", "actor_id")
    )
    auditoria = [
        {"id": fila.pk, "actor_id": fila.actor_id, **{
            key: fila.detail[key] for key in ("key", "restaurant_id", "active")
        }}
        for fila in PlatformAudit.objects.filter(organization=org, action="module_change").order_by("id")
    ]
    vigentes = {
        sede.slug: {fila["key"]: fila["active"] for fila in resolved_modules(org, sede) if fila["key"] in MODULOS}
        for sede in org.restaurants.all()
    }
    return {
        "case": pasarela.CASE, "organization": org.slug, "modules": vigentes, "overrides": reglas, "audit": auditoria,
        "order": {
            "id": pedido.pk, "visit": pedido.session_id, "visit_state": pedido.session.state,
            "state": pedido.state, "requires_payment": pedido.requires_payment, "total": pedido.total,
            "lines": list(pedido.lines.order_by("id").values("id", "product_id", "qty", "final_unit_price", "status")),
            "pos": {
                "id": pos.pk, "uuid": pos.uuid, "venue_id": pos.restaurant_id,
                "table_id": pos.table_id, "shift_id": pos.shift_id,
                "state": pos.state, "total": pos.total, "paid": pos.paid,
                "lines": list(pos.lines.order_by("id").values("id", "product_id", "qty", "unit_price", "cancelled")),
            },
        },
        "counts": {
            "diner_orders": DinerOrder.objects.filter(session__restaurant_slug=org.slug).count(),
            "pos_orders": Order.objects.filter(organization=org).count(),
            "payment_attempts": PaymentAttempt.objects.filter(session__restaurant_slug=org.slug).count(),
            "payments": Payment.objects.filter(organization=org).count(),
        },
        "provider": pasarela.estado(config),
    }


def aplicacion():
    """WSGI de la ronda con el SDK limitado al comercio de loopback."""
    from django.core.wsgi import get_wsgi_application

    config = pasarela.configuracion()
    configurar_django(config)
    pasarela.estado(config)
    from experience_app.payments import wompi

    wompi.BASES = {"test": f"{pasarela.URL}/v1"}
    return get_wsgi_application()


if __name__ == "__main__":
    import django

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operacion", choices=("sembrar", "leer"))
    args = parser.parse_args()
    config = pasarela.configuracion()
    configurar_django(config)
    django.setup()
    from experience_app.payments import wompi

    wompi.BASES = {"test": f"{pasarela.URL}/v1"}
    if args.operacion == "sembrar":
        sembrar(config)
    else:
        print(json.dumps(leer_corte(config), default=str, ensure_ascii=False))
