"""Semilla y lecturas de WT-094-C01 para el MySQL aislado de Chromium."""
import json
import os
import secrets
import sys
from hashlib import sha256
from pathlib import Path

ORGANIZACION = "wt094-comensal"
COCINA = "cocina-wt094"
POBLADO = "poblado"
LAURELES = "laureles"
PLATOS = {"arepa": ("Arepa QA 094", 18000), "salsa": ("Salsa QA 094", 3000), "bowl": ("Bowl QA 094", 22000)}


def exigir_ronda():
    from django.conf import settings
    from django.db import connection

    db = connection.settings_dict
    if (settings.DJANGO_ENV != "development" or db["ENGINE"] != "django.db.backends.mysql"
            or db["HOST"] != "127.0.0.1" or db["NAME"] != "test_waiter_qa_ui"
            or db["TEST"].get("NAME") != db["NAME"]
            or settings.DINER_PUBLIC_URL != "http://menu.localhost:3117"
            or not settings.DINER_DEMO_ENABLED or settings.PAYMENTS_LIVE_ENABLED or settings.DINER_EMAIL_ENABLED):
        raise RuntimeError("WT-094-C01 requiere el MySQL y el origen local de la ronda con pago demo.")


def sembrar():
    from accounts.models import Account
    from catalog.models import Category, Product
    from delivery.models import DeliverySettings
    from django.contrib.auth.hashers import make_password
    from django.db import transaction
    from sales.models import CashShift
    from sales.policy import default_role_policy
    from tables.models import Table
    from tenancy.models import Organization, Restaurant

    exigir_ronda()
    with transaction.atomic():
        politica = {**default_role_policy(), "cashier": {"views": ["kitchen"], "actions": []}}
        org, _ = Organization.objects.update_or_create(slug=ORGANIZACION, defaults={
            "name": "Burger House QA 094", "status": "active", "plan": "completo", "max_restaurants": 2,
            "role_policy": politica,
        })
        poblado, _ = Restaurant.objects.get_or_create(organization=org, slug=POBLADO, defaults={"name": "Poblado"})
        laureles, _ = Restaurant.objects.get_or_create(organization=org, slug=LAURELES, defaults={"name": "Laureles"})
        DeliverySettings.objects.update_or_create(restaurant=poblado, defaults={"enabled": True})
        mesas = {}
        for sede, numero in ((poblado, 1), (poblado, 2), (laureles, 7)):
            mesa, _ = Table.objects.get_or_create(floor=sede.floors.get(), number=numero)
            mesas[f"{sede.slug}-{numero}"] = {
                "id": mesa.pk, "numero": numero, "sede": sede.slug,
                "qr_sha256": sha256(mesa.token.encode()).hexdigest(),
            }

        categoria, _ = Category.objects.get_or_create(organization=org, name="Carta QA 094")
        productos = {}
        for clave, (nombre, precio) in PLATOS.items():
            plato, _ = Product.objects.get_or_create(organization=org, name=nombre, defaults={
                "kind": "dish", "price": precio, "track_stock": False, "active": True,
            })
            plato.categories.add(categoria)
            productos[clave] = plato.pk
        Product.objects.filter(pk=productos["arepa"]).update(diner_attributes={"extras": [productos["salsa"]]})

        actor, _ = Account.objects.get_or_create(organization=org, username=COCINA, defaults={
            "name": "Cocina QA 094", "role": "cashier", "activated": True,
            "email": "cocina-wt094@example.invalid", "password": make_password(None),
        })
        actor.restaurants.set([poblado])
        # Caja de contraste con su propio actor. La sesión de Cocina se limita a Poblado.
        caja_control, _ = Account.objects.get_or_create(organization=org, username="caja-wt094-laureles", defaults={
            "name": "Caja QA Laureles", "role": "cashier", "activated": True,
            "email": "caja-wt094-laureles@example.invalid", "password": make_password(None),
        })
        caja_control.restaurants.set([laureles])
        cajas = {}
        for sede, responsable in ((poblado, actor), (laureles, caja_control)):
            caja, _ = CashShift.objects.get_or_create(restaurant=sede, state="open", defaults={
                "opened_by": responsable, "opening_cash": 0,
            })
            if caja.opened_by_id != responsable.pk or caja.opening_cash != 0:
                raise RuntimeError("La caja de la fixture debe pertenecer al actor de prueba de su sede.")
            cajas[sede.slug] = caja.pk
        return {
            "organizacion": org.slug, "sedes": {POBLADO: poblado.pk, LAURELES: laureles.pk},
            "mesas": mesas, "productos": productos, "cajas": cajas, "actor_cocina": actor.pk,
        }


def contexto():
    from accounts.models import Account
    from django.contrib.auth.hashers import make_password
    from tables.models import Table

    actor = Account.objects.get(organization__slug=ORGANIZACION, username=COCINA, role="cashier", active=True)
    if list(actor.restaurants.values_list("slug", flat=True)) != [POBLADO]:
        raise RuntimeError("El actor ficticio de Cocina debe estar limitado a Poblado.")
    password = secrets.token_urlsafe(24)
    actor.password = make_password(password)
    actor.save(update_fields=["password"])
    mesas = Table.objects.filter(floor__restaurant__organization_id=actor.organization_id, active=True)
    # Los valores privados se entregan al proceso de Playwright por memoria y quedan fuera de fixture.json.
    return {
        "qr": {f"{sede}-{numero}": mesas.get(floor__restaurant__slug=sede, number=numero).token
               for sede, numero in ((POBLADO, 1), (POBLADO, 2), (LAURELES, 7))},
        "cocina": {"login": actor.username, "password": password},
    }


def inventario():
    from experience_app.models import Order as DinerOrder
    from experience_app.models import PaymentAttempt
    from inventory.models import StockMove
    from sales.models import CashMove, Course, Order, Payment

    pedidos = Order.objects.filter(organization__slug=ORGANIZACION)
    return {
        "pedidos_comensal": [
            {"uid": str(pedido.pk), "visita": str(pedido.session_id),
             "pedido_pos": pedido.odoo_order_id, "total": float(pedido.total)}
            for pedido in DinerOrder.objects.filter(session__restaurant_slug=ORGANIZACION).order_by("pk")
        ],
        "pedidos_pos": [
            {"id": pedido.pk, "uid": str(pedido.uuid), "sede": pedido.restaurant_id, "mesa": pedido.table_id,
             "tipo": pedido.service, "numero": pedido.number, "origen": pedido.origin, "estado": pedido.state,
             "total": float(pedido.total),
             "lineas": list(pedido.lines.order_by("pk").values("id", "product_id", "note", "course_id"))}
            for pedido in pedidos.order_by("pk")
        ],
        "comandas": list(Course.objects.filter(order__in=pedidos).order_by("pk").values("id", "order_id")),
        "pagos": [
            {"id": pago.pk, "pedido_pos": pago.order_id, "monto": float(pago.amount), "referencia": pago.reference}
            for pago in Payment.objects.filter(order__in=pedidos).order_by("pk")
        ],
        "intentos_pasarela": PaymentAttempt.objects.filter(session__restaurant_slug=ORGANIZACION).count(),
        "movimientos_caja": CashMove.objects.filter(shift__restaurant__organization__slug=ORGANIZACION).count(),
        "movimientos_stock": StockMove.objects.filter(restaurant__organization__slug=ORGANIZACION).count(),
    }


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "experience"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "experience_project.settings")
    import django

    django.setup()
    exigir_ronda()
    operaciones = {"contexto": contexto, "inventario": inventario}
    if len(sys.argv) != 2 or sys.argv[1] not in operaciones:
        raise SystemExit("Indica contexto o inventario.")
    print(json.dumps(operaciones[sys.argv[1]](), ensure_ascii=False))


if __name__ == "__main__":
    main()
