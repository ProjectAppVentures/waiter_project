"""Corpus sintético de sedes y periodos de WT-082-C01 para el navegador de CI."""
from datetime import UTC, datetime
from decimal import Decimal
from secrets import token_hex, token_urlsafe
import sys
from uuid import uuid4

from servicio_ronda import require_test_database

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import connection, transaction
from accounts.models import Account, Session
from sales.models import CashShift, Order
from tenancy.models import Organization, PlatformUser, Restaurant


@transaction.atomic
def seed():
    suffix = uuid4().hex[:8]
    org_a, org_b = [
        Organization.objects.create(slug=f"wt131-{key}-{suffix}", name=f"Cliente WT131 {key.upper()} {suffix}",
                                    status="active", timezone="America/Bogota")
        for key in ("a", "b")
    ]
    a1, a2, b1 = [
        Restaurant.objects.create(organization=org, slug=slug, name=name)
        for org, slug, name in (
            (org_a, "centro", "Sede Centro"), (org_a, "norte", "Sede Norte"), (org_b, "externa", "Sede de control"),
        )
    ]
    for venue, rows in (
        (a1, [(11, 8, 11000, 1000), (12, 4, 22000, 2000), (12, 12, 40000, 0)]),
        (a2, [(11, 15, 16000, 0), (12, 7, 30000, 0), (12, 9, 77777, None)]),
        (b1, [(11, 11, 14000, 0), (12, 10, 55000, 5000)]),
    ):
        cashier = Account.objects.create(organization=venue.organization, username=f"caja-{venue.slug}",
                                         name="Caja WT131", role="cashier", activated=True)
        shift = CashShift.objects.create(restaurant=venue, opened_by=cashier, opening_cash=0)
        for tracking, (month, day, total, tip) in enumerate(rows, start=1):
            Order.objects.create(
                organization=venue.organization, restaurant=venue, shift=shift, uuid=uuid4(), service="takeout",
                prefix="TA", tracking=tracking, number=f"TA-{tracking:03d}", total=total, tip=tip or 0,
                state="draft" if tip is None else "paid", created_by=cashier,
                paid_at=None if tip is None else datetime(2026, month, day, 16, tzinfo=UTC),
            )
    password, backup = token_urlsafe(24), token_hex(5)
    admin = PlatformUser.objects.create(
        username=f"administra-wt131-{suffix}", name="Administra QA WT131", activated=True, role="admin",
        email=f"administra-{suffix}@example.test", password=make_password(password), two_factor=True,
        recovery_hashes=[make_password(backup)],
    )
    return {
        "org": org_a.slug, "name": org_a.name, "other": org_b.slug, "otherName": org_b.name,
        "sites": [{"id": venue.pk, "name": venue.name} for venue in (a1, a2, b1)],
        "admin": {"id": admin.pk, "login": admin.username, "password": password, "backup": backup},
    }


def read_mysql(slug, other):
    periods = {}
    for venue in Restaurant.objects.filter(organization__slug__in=(slug, other)).order_by("pk"):
        sales = list(Order.objects.filter(restaurant=venue, state="paid").values_list("paid_at", "total", "tip"))
        for month, period in ((11, "last"), (12, "month")):
            amounts = [total - tip for paid_at, total, tip in sales if paid_at.month == month]
            net = sum(amounts, Decimal(0))
            periods.setdefault(period, []).append({
                "id": venue.pk, "name": venue.name, "sales": float(net), "orders": len(amounts),
                "ticket": float((net / len(amounts)).quantize(Decimal("0.01"))) if amounts else 0,
            })
    sessions = Session.objects.filter(account__organization__slug__in=(slug, other)).count()
    return {"periods": periods, "pos_sessions": sessions}


if __name__ == "__main__":
    import json

    require_test_database()
    db = connection.settings_dict
    if settings.IS_STAGING or not db["NAME"].startswith("test_waiter_qa_ui") or db["NAME"] != db["TEST"]["NAME"]:
        raise SystemExit("WT-131 usa la base MySQL del navegador aislado.")
    args = sys.argv[1:]
    if args == ["seed"]:
        value = seed()
    elif len(args) == 3 and args[0] == "receipt" and all(slug.startswith("wt131-") for slug in args[1:]):
        value = read_mysql(*args[1:])
    else:
        raise SystemExit("Usa seed o receipt con los dos clientes ficticios de WT-131.")
    print(json.dumps(value))
