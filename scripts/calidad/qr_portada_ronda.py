"""Fixture sintética de portadas, migración de QR y continuidad del borrador."""

import argparse
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "experience"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "experience_project.settings")

ORGANIZACION = "burger-house"
ORGANIZACION_UNICA = "wt093-una-sede"
MESA_LEGADA = 62
MODELO_MESA = "restaurant.table"


def exigir_base_de_pruebas():
    from django.conf import settings
    from django.db import connection

    db = connection.settings_dict
    if (settings.DJANGO_ENV != "development" or db["ENGINE"] != "django.db.backends.mysql"
            or db["HOST"] != "127.0.0.1" or db["NAME"] != "test_waiter_qa_ui"
            or db["TEST"].get("NAME") != db["NAME"]):
        raise RuntimeError("La fixture QR exige la base MySQL local de la ronda de navegador.")


def migrar_poblado(sede, piso, principal, contraste):
    from tables.models import Table
    from tenancy.models import LegacyMap
    from tenancy.odoo_migration.base import fingerprint
    from tenancy.odoo_migration.importer import Migrator
    from tenancy.tests.test_odoo_migration import FakeOdoo

    # Reproduce el registro ficticio de Estabilidad y la exportación en memoria de test_all_domains.
    registro = [{"venue": sede.slug, "odoo_table_id": MESA_LEGADA, "table_number": principal.number,
                 "token": principal.token}]
    fila_piso = {"id": 61, "name": piso.name, "sequence": piso.sequence, "active": True, "pos_config_ids": [11]}
    filas = [{"id": origen, "floor_id": [61, piso.name], "table_number": mesa.number, "seats": mesa.seats,
              "position_h": x, "position_v": 20, "width": mesa.width, "height": mesa.height, "active": True}
             for origen, mesa, x in ((MESA_LEGADA, principal, 20), (63, contraste, 140))]
    cliente = FakeOdoo({"restaurant.floor": [fila_piso], MODELO_MESA: filas})
    migrador = Migrator(cliente, sede.organization, tokens=registro, no_invite=True)
    migrador.configs = [{"id": 11}]
    migrador.remember("pos.config", 11, sede)
    migrador.remember("restaurant.floor", 61, piso)
    migrador.remember(MODELO_MESA, MESA_LEGADA, principal)
    migrador.remember(MODELO_MESA, 63, contraste)
    codigo_local = secrets.token_hex(16)
    Table.objects.filter(pk=principal.pk).update(token=codigo_local)
    migrador.floors()
    principal.refresh_from_db()
    mapa = LegacyMap.objects.get(organization=sede.organization, model=MODELO_MESA, odoo_id=MESA_LEGADA)
    if (principal.token != registro[0]["token"] or principal.token == codigo_local
            or mapa.local_id != str(principal.pk) or mapa.fingerprint != fingerprint(filas[0])
            or Table.objects.get(pk=contraste.pk).token != contraste.token):
        raise RuntimeError("La migración de prueba cambió la referencia o la identidad de una mesa.")
    return {
        "origen": {"id": MESA_LEGADA, "sede": sede.slug, "numero": registro[0]["table_number"],
                   "qr_sha256": hashlib.sha256(registro[0]["token"].encode()).hexdigest()},
        "destino": {"id": principal.pk, "numero": principal.number, "mapa_id": mapa.pk},
        "contraste": {"id": contraste.pk, "numero": contraste.number,
                      "qr_sha256": hashlib.sha256(contraste.token.encode()).hexdigest()},
    }


def sembrar():
    from accounts.models import Account
    from catalog.models import Category, Product, RestaurantPrice
    from django.contrib.auth.hashers import make_password
    from django.db import transaction
    from sales.models import CashShift
    from tables.models import Table
    from tenancy.models import Organization, Restaurant

    exigir_base_de_pruebas()
    with transaction.atomic():
        multiple, _ = Organization.objects.get_or_create(slug=ORGANIZACION, defaults={
            "name": "Burger House QA", "status": "active", "plan": "completo", "max_restaurants": 2,
        })
        unica, _ = Organization.objects.get_or_create(slug=ORGANIZACION_UNICA, defaults={
            "name": "Una Sede QA", "status": "active", "plan": "completo",
        })
        poblado, _ = Restaurant.objects.get_or_create(organization=multiple, slug="poblado", defaults={"name": "Poblado"})
        laureles, _ = Restaurant.objects.get_or_create(organization=multiple, slug="laureles", defaults={"name": "Laureles"})
        Restaurant.objects.get_or_create(organization=unica, slug="centro", defaults={"name": "Centro QA"})
        piso = poblado.floors.get()
        principal, _ = Table.objects.get_or_create(floor=piso, number=1)
        contraste, _ = Table.objects.get_or_create(floor=piso, number=2, defaults={"x": 140})
        Table.objects.get_or_create(floor=laureles.floors.get(), number=7)
        for org, nombre, precio in ((multiple, "Arepa QA", 14000), (unica, "Sanduche Centro QA", 12000)):
            categoria, _ = Category.objects.get_or_create(organization=org, name="Carta QA")
            plato, _ = Product.objects.get_or_create(organization=org, name=nombre, defaults={
                "kind": "dish", "price": precio, "track_stock": False,
            })
            plato.categories.add(categoria)
        RestaurantPrice.objects.get_or_create(restaurant=laureles, product=Product.objects.get(
            organization=multiple, name="Arepa QA"), defaults={"price": 19000})
        cajero, _ = Account.objects.get_or_create(
            organization=multiple, username="cajero-wt093-c05",
            defaults={"name": "Cajero ficticio C05", "role": "cashier", "activated": True,
                      "email": "cajero-wt093-c05@example.invalid", "password": make_password(None)},
        )
        cajero.restaurants.set([poblado])
        turno = CashShift.objects.select_for_update().filter(restaurant=poblado, state="open").first()
        if cajero.role != "cashier" or (turno and (turno.opened_by_id != cajero.pk or turno.opening_cash != 0)):
            raise RuntimeError("La caja ficticia de C05 debe pertenecer al cajero de Poblado y tener fondo cero.")
        # El migrador de planos exige caja cerrada. Al resembrar, sólo cambia el turno de esta
        # fixture dentro de la transacción y se restablece su estado antes de confirmar.
        if turno:
            turno.state = "closed"
            turno.save(update_fields=["state"])
        datos = migrar_poblado(poblado, piso, principal, contraste)
        if turno:
            turno.state = "open"
            turno.save(update_fields=["state"])
        else:
            turno = CashShift.objects.create(restaurant=poblado, opened_by=cajero, opening_cash=0)
        datos["caja_c05"] = {
            "organizacion": turno.opened_by.organization.slug, "sede": turno.restaurant.slug,
            "turno_id": turno.pk, "estado": turno.state, "fondo": float(turno.opening_cash),
            "cajero_id": turno.opened_by_id, "rol": turno.opened_by.role,
            "sedes_cajero": list(turno.opened_by.restaurants.values_list("slug", flat=True)),
        }
        return datos


def referencias():
    from tables.models import Table
    from tenancy.models import LegacyMap

    exigir_base_de_pruebas()
    mapa = LegacyMap.objects.get(organization__slug=ORGANIZACION, model=MODELO_MESA, odoo_id=MESA_LEGADA)
    mesas = Table.objects.filter(floor__restaurant__organization__slug=ORGANIZACION, active=True)
    principal = mesas.get(pk=mapa.local_id, floor__restaurant__slug="poblado", number=1)
    contraste = mesas.get(floor__restaurant__slug="poblado", number=2)
    otra_sede = mesas.get(floor__restaurant__slug="laureles", number=7)
    # Esta salida se entrega al proceso del navegador por memoria y queda fuera del artefacto.
    return {"principal": principal.token, "contraste": contraste.token, "laureles": otra_sede.token}


def saldo_continuidad(session_id):
    from experience_app.models import Order as DinerOrder, TableSession
    from experience_app.models.payment import PaymentAttempt
    from sales.models import CashMove, Order, Payment

    exigir_base_de_pruebas()
    saldo = {
        "pedidos_pos": Order.objects.count(),
        "pedidos_comensal": DinerOrder.objects.count(),
        "pagos": Payment.objects.count(),
        "intentos": PaymentAttempt.objects.count(),
        "movimientos": CashMove.objects.count(),
    }
    if not session_id:
        return {"saldo": saldo}
    sesion = TableSession.objects.get(pk=session_id, restaurant_slug=ORGANIZACION, venue_slug="poblado", table_number=1)
    return {
        "saldo": saldo,
        "sesion": str(sesion.pk),
        "lineas": [
            {"id": linea.pk, "comensal": str(linea.diner_id), "cantidad": linea.qty,
             "subtotal": float(linea.subtotal), "estado": linea.status, "pedido": linea.order_id}
            for linea in sesion.lines.order_by("pk")
        ],
    }


if __name__ == "__main__":
    import django

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--saldo-wt133", nargs="?", const="", metavar="SESION")
    args = parser.parse_args()
    django.setup()
    print(json.dumps(referencias() if args.saldo_wt133 is None else saldo_continuidad(args.saldo_wt133)))
