"""Siembra, API de pruebas y lectura de la reserva pública del caso WT-092-C01."""

import argparse
import json
import os
import sys
from datetime import timedelta
from pathlib import Path

from simular_pasarela_ronda import (
    COMPRADOR,
    IMPORTE,
    ORGANIZACION,
    ORIGEN,
    SEDE,
    URL_PROVEEDOR,
    configuracion,
    envios,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "experience"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "experience_project.settings")

BASE_PRUEBAS = "test_waiter_qa_ui"
CODIGO_RESERVA = "RV001"


def exigir_base_de_pruebas():
    from django.conf import settings
    from django.db import connection

    db = connection.settings_dict
    if (settings.DJANGO_ENV != "development" or settings.PAYMENTS_LIVE_ENABLED or settings.DINER_PUBLIC_URL != ORIGEN
            or db["ENGINE"] != "django.db.backends.mysql" or db["HOST"] != "127.0.0.1"
            or db["NAME"] != BASE_PRUEBAS or db["TEST"].get("NAME") != BASE_PRUEBAS):
        raise RuntimeError("El anticipo de la ronda requiere MySQL local de pruebas y el origen de comensal de CI.")


def sembrar():
    from accounts.models import Account
    from django.db import transaction
    from django.test import override_settings
    from experience_app.models import PaymentGateway
    from experience_app.payments.crypto import encrypt, gateway_context
    from reservations.models import Reservation
    from reservations.schedule import local_now
    from tables.models import Floor, Table
    from tenancy.models import Organization, Restaurant

    exigir_base_de_pruebas()
    config = configuracion()
    with transaction.atomic(), override_settings(PAYMENTS_MASTER_KEYS=config["llave_maestra"]):
        org = Organization.objects.create(slug=ORGANIZACION, name="Waiter QA WT-092", status="active", plan="completo")
        sede = Restaurant.objects.create(organization=org, slug=SEDE, name="Sede QA A1")
        piso = Floor.objects.create(restaurant=sede, name="Salón A1")
        mesa = Table.objects.create(floor=piso, number=1, seats=4)
        titular = Account.objects.create(organization=org, username="titular-anticipo-qa", name="Titular QA", role="owner")
        reserva = Reservation.objects.create(
            organization=org, restaurant=sede, code=CODIGO_RESERVA, customer_name="Visitante QA",
            date=local_now(org).date() + timedelta(days=1), time_start=18, time_end=19.5, main_table=mesa,
            created_by=titular, state="confirmed", deposit_amount=IMPORTE // 100, deposit_state="pending",
        )
        reserva.tables.add(mesa)
        pasarela = PaymentGateway(
            restaurant_slug=org.slug, venue_slug=sede.slug, environment="test", provider="wompi", enabled=True,
            public_key=config["llave_publica"], merchant_name="Simulación local WT-092",
        )
        pasarela.secrets_cipher = encrypt(config["credenciales"], gateway_context(pasarela))
        pasarela.save()


def aplicacion():
    from django.core.wsgi import get_wsgi_application

    os.environ["PAYMENTS_MASTER_KEYS"] = configuracion()["llave_maestra"]
    exigir_base_de_pruebas()
    app = get_wsgi_application()
    from experience_app.payments import wompi

    # La API real conserva su adaptador HTTP y sólo conoce el proveedor local en este proceso de pruebas.
    wompi.BASES = {"test": URL_PROVEEDOR}
    return app


def leer_reserva():
    from reservations.models import Reservation

    return Reservation.objects.select_related("restaurant", "organization").get(
        organization__slug=ORGANIZACION, restaurant__slug=SEDE, code=CODIGO_RESERVA,
    )


def evidencia(reserva):
    from experience_app.models import PaymentAttempt

    intentos = PaymentAttempt.objects.filter(
        gateway__restaurant_slug=ORGANIZACION, gateway__venue_slug=SEDE, reservation_token=reserva.pay_token,
    ).select_related("gateway").order_by("created_at")
    return {
        "reserva": {"id": reserva.pk, "codigo": reserva.code, "sede_id": reserva.restaurant_id,
                    "sede": reserva.restaurant.name, "deposit_state": reserva.deposit_state, "state": reserva.state,
                    "amount_in_cents": int(reserva.deposit_amount * 100), "deposit_paid": reserva.deposit_paid_at is not None},
        "intentos": [{
            "id": intento.id, "reference": intento.reference, "provider_id": intento.provider_id,
            "status": intento.status, "amount_in_cents": intento.amount_in_cents, "method": intento.method,
            "reconciled": intento.reconciled, "environment": intento.gateway.environment,
        } for intento in intentos],
        "proveedor": envios(),
    }


if __name__ == "__main__":
    import django
    from django.core.serializers.json import DjangoJSONEncoder

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("accion", choices=("entrada", "evidencia"))
    accion = parser.parse_args().accion
    exigir_base_de_pruebas()
    django.setup()
    reserva = leer_reserva()
    datos = evidencia(reserva)
    if accion == "entrada":
        from reservations.reading import pay_url

        datos = {"enlace": pay_url(reserva), "comprador": COMPRADOR, "baseline": datos}
    print(json.dumps(datos, cls=DjangoJSONEncoder, ensure_ascii=False))
