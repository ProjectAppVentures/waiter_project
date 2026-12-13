"""Recupera el corpus ficticio de WT-005-C02 en el MySQL propio del lanzador."""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from perfil_caja_cerrada import permissions_for
from seed_perfil_qa import (
    ADMISSION_PROFILE,
    MANIFEST,
    RESTORE_PROFILE,
    RESTORE_PROFILES,
    ProfileError,
    configure_django,
    docker_command,
    inspect_mysql,
    load_config,
    lock_state,
    matches,
    mysql_identity,
    private_json,
    publish,
    remaining,
    require,
    schema_identity,
)

CASE = "WT-005-C02"
TABLES = ("principal", "otra_mesa", "otra_sede", "otra_organizacion")
SHA = r"[a-f0-9]{64}"
UUID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"


def positive_id(value):
    return type(value) is int and value > 0


def mysql_version(value):
    match = re.fullmatch(r"8\.4\.(\d+)(?:[-+][A-Za-z0-9._-]+)?", value) if isinstance(value, str) else None
    require(match is not None, "El respaldo y el destino deben usar MySQL 8.4 acreditado.")
    return int(match[1])


def snapshot_manifest(config):
    data = private_json(Path(config["snapshot_ref"]), expected_sha256=config["snapshot_sha256"])
    require(isinstance(data, dict) and data.get("version") == 1 and data.get("synthetic") is True
            and data.get("case") == CASE and matches(data.get("dump_sha256"), SHA, 64)
            and data.keys() == {"version", "synthetic", "case", "dump_sha256", "source", "scenario"},
            "Falta el manifiesto del respaldo ficticio, su procedencia o su huella.")
    source = data.get("source")
    require(isinstance(source, dict) and source.keys() == {"copy", "sha", "mysql", "schema", "receipt_sha256"}
            and matches(source["copy"], r"[a-z0-9][a-z0-9-]+", 64)
            and matches(source["sha"], r"(?:[a-f0-9]{40}|[a-f0-9]{64})", 64)
            and matches(source["schema"], SHA, 64) and matches(source["receipt_sha256"], SHA, 64),
            "Faltan copia, SHA, esquema o recibo de origen del respaldo.")
    require(source["receipt_sha256"] == config["origin_receipt_sha256"],
            "El recibo de origen difiere de la huella de custodia esperada.")
    mysql_version(source["mysql"])
    scenario = data.get("scenario")
    require(isinstance(scenario, dict) and scenario.keys() == {"actor", "actor_id", "shift", "visit", "order", "tables"}
            and matches(scenario["actor"], r"[A-Za-z0-9._-]+", 100)
            and positive_id(scenario["actor_id"]) and positive_id(scenario["shift"])
            and matches(scenario["visit"], UUID, 36) and matches(scenario["order"], UUID, 36),
            "Faltan el actor, el turno o las identidades de visita y pedido del punto seguro.")
    ids = scenario["tables"]
    require(isinstance(ids, dict) and set(ids) == set(TABLES)
            and all(positive_id(item) for item in ids.values()) and len(set(ids.values())) == len(TABLES),
            "Faltan las mesas independientes de origen y control.")
    return data


@contextmanager
def verified_dump(path, expected):
    """Copia y verifica el mismo flujo privado que recibirá MySQL."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise ProfileError("Falta el volcado privado snapshot.sql de esta copia.") from None
    with os.fdopen(fd, "rb") as incoming, tempfile.TemporaryFile(dir=path.parent) as verified:
        info = os.fstat(incoming.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "El volcado requiere archivo regular privado del titular.")
        digest = hashlib.sha256()
        for chunk in iter(lambda: incoming.read(1024 * 1024), b""):
            verified.write(chunk)
            digest.update(chunk)
        require(info.st_size > 0 and digest.hexdigest() == expected, "La huella del volcado no coincide.")
        verified.seek(0)
        yield verified


def compatible_schema(connection, known):
    from django.db.migrations.executor import MigrationExecutor

    executor = MigrationExecutor(connection)
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes(), clean_start=True)
    planned = sorted((migration.app_label, migration.name) for migration, backwards in plan if not backwards)
    served = hashlib.sha256(json.dumps(planned).encode()).hexdigest()
    require(served == known, "Las migraciones declaradas del respaldo son incompatibles con el SHA servido.")
    return served


def verify_writer(connection, schema):
    with connection.cursor() as cursor:
        cursor.execute("SELECT @@GLOBAL.partial_revokes")
        literal, = cursor.fetchone()
        cursor.execute("SHOW GRANTS")
        grants = [row[0] for row in cursor.fetchall()]
    own = connection.ops.quote_name(schema) + ".*"
    targets = set()
    for grant in grants:
        privilege, _, target = grant.split(" TO ", 1)[0].partition(" ON ")
        require(" WITH GRANT OPTION" not in grant and
                ((privilege == "GRANT USAGE" and target == "*.*") or (privilege.startswith("GRANT ") and target == own)),
                "La cuenta de restauración tiene privilegios fuera del esquema propio.")
        targets.add(target)
    require(literal == 1 and own in targets, "El esquema de escritura exige un permiso literal y exclusivo.")


def import_dump(config, docker, password, stream):
    db = config["db"]
    command = [
        *docker, "exec", "-i", "--env", "MYSQL_PWD", db["container_id"], "mysql",
        "--no-defaults", "--binary-mode=1", "--local-infile=0", "--protocol=TCP", "--host=127.0.0.1",
        "--user", db["user"], "--database", db["name"],
    ]
    try:
        result = subprocess.run(command, env={"MYSQL_PWD": password}, stdin=stream, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=remaining(config, 90), check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ProfileError("La importación privada del respaldo no pudo completarse.") from None
    require(result.returncode == 0, "MySQL rechazó el respaldo. La copia queda incompleta para diagnóstico.")


def owned_tables(ids, orgs):
    from tables.models import Table

    rows = Table.objects.select_related("floor__restaurant__organization").in_bulk(ids.values())
    require(len(rows) == len(TABLES), "Falta una mesa del punto seguro.")
    tables = {role: rows[ids[role]] for role in TABLES}
    require(all(t.active and t.floor.active and t.floor.restaurant.active and matches(t.token, r"[A-Za-z0-9]{6,64}", 64)
                for t in tables.values()), "Una mesa del punto seguro no admite entrada por QR.")
    main, peer, site, other = (tables[role].floor.restaurant for role in TABLES)
    require(main.pk == peer.pk and main.pk != site.pk and main.organization_id == site.organization_id
            and main.organization_id != other.organization_id
            and {rs.organization.slug for rs in (main, site, other)} == set(orgs),
            "Las mesas no separan los ámbitos de mesa, sede y organización del perfil.")
    return tables


def inventory(config, scenario, passwords, *, number="DI-001"):
    from accounts.models import Account
    from django.contrib.auth.hashers import check_password
    from experience_app.models import Order as DinerOrder
    from experience_app.models import PaymentAttempt, TableSession
    from sales.models import CashShift, Course, Order, Payment

    tables = owned_tables(scenario["tables"], config["origins"]["organizations"])
    principal = tables["principal"]
    site = principal.floor.restaurant
    actor = Account.objects.filter(pk=scenario["actor_id"], username=scenario["actor"], organization=site.organization,
                                   role="waiter", active=True, activated=True).first()
    secret = passwords.get(scenario["actor"])
    require(actor is not None and isinstance(secret, str) and check_password(secret, actor.password),
            "Falta el mesero ficticio activo de A1 o su acceso protegido.")
    permissions = permissions_for(actor)
    home = permissions.get(str(site.pk), {})
    require(set(permissions) == {str(site.pk)} and "tables" in home.get("views", [])
            and "serve_orders" in home.get("actions", []),
            "El mesero no acredita el alcance exclusivo de A1 y el permiso de servicio.")

    shift = CashShift.objects.filter(pk=scenario["shift"], restaurant=site, state="open").first()
    require(shift is not None, "El turno del punto seguro ya no está abierto en A1.")
    visit = TableSession.objects.filter(pk=scenario["visit"], restaurant_slug=site.organization.slug,
                                        venue_slug=site.slug, table_number=principal.number,
                                        table_token=principal.token, state=TableSession.CONFIRMED).first()
    order = DinerOrder.objects.filter(pk=scenario["order"], session=visit, state=DinerOrder.CHECKOUT,
                                      requires_payment=True, total="18000.00").first() if visit else None
    pos = Order.objects.filter(uuid=order.pk, organization=site.organization, restaurant=site, table=principal,
                               shift=shift, state="draft", origin="diner", number=number, total="18000.00",
                               paid=0).first() if order else None
    require(pos is not None and order.odoo_order_id == pos.pk,
            f"El mismo {number} debe seguir pendiente de pago en la mesa y el turno de origen.")

    entries, visits = {}, {}
    for role, table in tables.items():
        restaurant = table.floor.restaurant
        org = restaurant.organization.slug
        ids = list(TableSession.objects.filter(restaurant_slug=org, venue_slug=restaurant.slug, table_token=table.token,
                                              table_number=table.number, state__in=TableSession.OPEN_STATES)
                   .values_list("pk", flat=True)[:2])
        require(len(ids) <= 1, "Una mesa tiene visitas abiertas ambiguas.")
        visits[role] = str(ids[0]) if ids else None
        entries[role] = {"table_id": table.pk, "number": table.number, "site_id": restaurant.pk,
                         "site": restaurant.slug, "organization": org}

    require(visits["principal"] == str(visit.pk)
            and len({v for v in visits.values() if v}) == sum(v is not None for v in visits.values()),
            "Las visitas de las mesas no mantienen el aislamiento esperado.")
    scoped_orders = Order.objects.filter(table_id__in=scenario["tables"].values())
    mail = Path(config["state_dir"]) / "mail"
    require(not mail.is_symlink() and mail.is_dir(), "Falta el sumidero de correo propio de la copia.")
    business = {
        "calls": sum(t.call != "none" or t.call_at is not None for t in tables.values()),
        "payments": Payment.objects.filter(order__in=scoped_orders).count(),
        "payment_attempts": PaymentAttempt.objects.filter(session_id__in=[v for v in visits.values() if v]).count(),
        "courses": Course.objects.filter(order__in=scoped_orders).count(),
        "mail": sum(1 for _ in mail.iterdir()),
    }
    require(not any(business.values()), "El punto seguro contiene llamadas, pagos, comandas o salidas del guion.")
    return {
        "actors": {actor.username: {
            "id": actor.pk, "organization_id": str(site.organization_id), "organization": site.organization.slug,
            "role": actor.role, "active": actor.active, "activated": actor.activated,
            "assigned": list(actor.restaurants.order_by("pk").values_list("pk", flat=True)), "permissions": permissions,
            "landing": "/salon",
        }},
        "restaurants": [{"id": site.pk, "organization_id": str(site.organization_id),
                         "name": site.name, "active": site.active, "cash": "abierta"}],
        "retoma": {"actor": actor.username, "actor_id": actor.pk, "shift": shift.pk, "order": str(order.pk), "pos_id": pos.pk,
                   "number": pos.number, "amount_cop": 18000, "state": "pendiente_pago",
                   "tables": entries, "principal_visit": str(visit.pk),
                   "order_ids": list(scoped_orders.order_by("pk").values_list("pk", flat=True)),
                   "diner_order_ids": [str(pk) for pk in DinerOrder.objects.filter(
                       session_id__in=[v for v in visits.values() if v]).order_by("pk").values_list("pk", flat=True)]},
        "business": business,
    }


def run_profile(config, command, saved, directory_fd):
    directory = Path(config["state_dir"])
    path = directory / MANIFEST
    snapshot = snapshot_manifest(config)
    require(snapshot["source"]["copy"] != config["mount_id"], "La copia de origen y el destino deben ser distintos.")
    if saved is None:
        require(command == "prepare", "La copia restaurada carece de manifiesto de datos.")
    else:
        require(saved.get("state") == "listo" and saved.get("version") == 1
                and saved.get("config") == config and saved.get("snapshot") == snapshot,
                "La preparación está incompleta o cambió la acreditación del respaldo.")

    credentials = private_json(Path(config["credentials_ref"]))
    password = credentials.get("db_password")
    passwords = credentials.get("accounts")
    require(isinstance(password, str) and password and isinstance(passwords, dict),
            "Falta el acceso ficticio protegido de la restauración.")
    identity = inspect_mysql(config)
    docker = docker_command(config)
    binary = shutil.which(docker[0])
    require(binary is not None, "Falta el cliente Docker del motor acreditado.")
    docker[0] = binary
    name = config["db"]["name"]
    configure_django(config, password, database=name)
    from django.db import connection

    identity["server_uuid"] = mysql_identity(connection, name)
    verify_writer(connection, name)
    with connection.cursor() as cursor:
        cursor.execute("SELECT VERSION()")
        version, = cursor.fetchone()
    require(mysql_version(snapshot["source"]["mysql"]) <= mysql_version(version),
            "El MySQL de destino es anterior al del respaldo.")
    if saved is None:
        compatible_schema(connection, snapshot["source"]["schema"])
        with verified_dump(directory / "snapshot.sql", snapshot["dump_sha256"]) as stream:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s LIMIT 1", [name])
                require(cursor.fetchone() is None, "El esquema restaurable ya contiene tablas. Se conserva intacto.")
            publish(path, {"version": 1, "state": "preparando", "config": config, "snapshot": snapshot}, directory_fd)
            import_dump(config, docker, password, stream)
            connection.close()

    require(mysql_identity(connection, name) == identity["server_uuid"], "Cambió el servidor de la restauración.")
    schema = schema_identity(connection)
    require(schema == snapshot["source"]["schema"], "El esquema restaurado difiere del esquema acreditado.")
    data = inventory(config, snapshot["scenario"], passwords)
    receipt = {"version": 1, "state": "listo", "config": config, "snapshot": snapshot, "database": identity,
               "schema_version": schema, "inventory": data,
               "compatibility": {"sha": config["sha"], "schema": schema, "mysql": version},
               "restoration": {"state": "verificada", "copy": config["mount_id"], "schema": name,
                               "credencial": "esquema_exclusivo"}}
    if saved is not None:
        require(saved == receipt, "Cambió la base, el alcance o los efectos del punto seguro.")
        return ("reutilizado" if command == "prepare" else "verificado"), saved
    from accounts.models import LoginPass, Session
    from django.db import transaction
    from django.utils import timezone

    # Los accesos POS del checkpoint pertenecen al arranque anterior. Sólo vencen en el destino propio.
    with transaction.atomic():
        now = timezone.now()
        actor_id = snapshot["scenario"]["actor_id"]
        Session.objects.filter(account_id=actor_id, expires__gt=now).update(expires=now)
        LoginPass.objects.filter(account_id=actor_id, expires__gt=now).update(expires=now)
    publish(path, receipt, directory_fd)
    return "creado", receipt


def access_runtime(config):
    from recursos_qa import expected_identity

    directory = Path(config["state_dir"])
    mount = private_json(directory / "montaje-qa.json")
    require(mount.get("state") == "listo" and mount.get("profile_config") == str(directory / "perfil-config.json"),
            "La copia restaurada debe estar acreditada y disponible.")
    runtime = {name: expected_identity(mount["services"][name]) for name in ("frontend", "api")}
    require(all(row["mount_id"] == config["mount_id"] and row["sha"] == config["sha"] for row in runtime.values()),
            "El arranque acreditado no corresponde a esta restauración.")
    return runtime


def verified_access_profile(config, directory, fd):
    saved = private_json(directory / MANIFEST)
    if config["profile"] == ADMISSION_PROFILE:
        from semilla_qa import run_profile as admission_profile
        _, receipt = admission_profile(config, "verify", saved, fd)
        return receipt, receipt["scenario"]
    _, receipt = run_profile(config, "verify", saved, fd)
    return receipt, receipt["snapshot"]["scenario"]


def prepare_access(config):
    require(config["profile"] in RESTORE_PROFILES, "Los accesos requieren un perfil de restauración acreditado.")
    directory = Path(config["state_dir"])
    with lock_state(directory, write=True) as fd:
        runtime = access_runtime(config)
        receipt, scenario = verified_access_profile(config, directory, fd)
        from django.db import transaction
        from experience_app.adapters.core.pos import resolve
        from experience_app.services.sessions import open_session

        tables = owned_tables(scenario["tables"], config["origins"]["organizations"])
        entries = {}
        with transaction.atomic():
            # Las visitas de control nacen por separado. La apertura interna no dispara el aviso de una entrada pública.
            for role, table in tables.items():
                site = table.floor.restaurant
                org = site.organization.slug
                context = resolve(org, site.slug, table.token)
                visit, diner = open_session(context, None)
                entries[role] = {"qr": table.token, "visit": str(visit.pk), "diner": str(diner.pk), "cookie": diner.key}
            require(entries["principal"]["visit"] == scenario["visit"]
                    and len({entry["visit"] for entry in entries.values()}) == len(TABLES)
                    and len({entry["diner"] for entry in entries.values()}) == len(TABLES),
                    "La preparación mezcló visitas o cambió la del pedido de origen.")
            credentials = private_json(Path(config["credentials_ref"]))
            require(inventory(config, scenario, credentials["accounts"], number=scenario.get("number", "DI-001"))
                    == receipt["inventory"],
                    "La preparación de accesos cambió el punto seguro.")
        output = directory / "retoma-accesos.json"
        publish(output, {"version": 1, "copia": config["mount_id"], "sha": config["sha"], "identity": runtime,
                         "expires_at": int(time.time()) + 900, "entries": entries}, fd)
        return output


def read_diners(config, sampled):
    require(isinstance(sampled, dict) and set(sampled) == set(TABLES)
            and all(matches(cookie, r"[A-Za-z0-9_-]+", 64) for cookie in sampled.values()),
            "Falta la sesión efectiva de uno de los contextos.")
    directory = Path(config["state_dir"])
    with lock_state(directory, write=False) as fd:
        runtime = access_runtime(config)
        receipt, _ = verified_access_profile(config, directory, fd)
        access = private_json(directory / "retoma-accesos.json")
        require(access.get("sha") == config["sha"] and access.get("copia") == config["mount_id"]
                and access.get("identity") == runtime and access.get("expires_at", 0) > int(time.time()),
                "Venció o cambió la preparación privada del comensal.")
        from experience_app.models import Diner

        actual = {}
        for role in TABLES:
            diner = Diner.objects.select_related("session").filter(key=sampled[role]).first()
            planned = access["entries"][role]
            table = receipt["inventory"]["retoma"]["tables"][role]
            require(diner is not None and str(diner.pk) == planned["diner"]
                    and str(diner.session_id) == planned["visit"] and diner.session.odoo_table_id == table["table_id"]
                    and diner.session.venue_slug == table["site"]
                    and diner.session.restaurant_slug == table["organization"],
                    f"La sesión efectiva de {role} no corresponde a su mesa, sede y organización.")
            actual[role] = {"comensal": str(diner.pk), "visita": str(diner.session_id), "mesa": table["table_id"]}
        return actual


def main():
    parser = argparse.ArgumentParser(description="Prepara o coteja accesos privados en una restauración ficticia.")
    parser.add_argument("--config", required=True, type=Path, help="perfil-config.json resuelto por el lanzador")
    parser.add_argument("--leer-sesiones", action="store_true", help="recibe por stdin las cookies observadas en la copia")
    args = parser.parse_args()
    try:
        config = load_config(args.config)
        require(args.config.resolve() == Path(config["state_dir"]) / "perfil-config.json",
                "Usa la configuración propia resuelta por el lanzador.")
        if args.leer_sesiones:
            print(json.dumps(read_diners(config, json.loads(sys.stdin.read(8192))), ensure_ascii=False))
        else:
            result = prepare_access(config)
            print(json.dumps({"estado": "accesos_privados_preparados", "archivo": str(result)}, ensure_ascii=False))
        return 0
    except ProfileError as error:
        print(f"Retoma QA: {error}", file=sys.stderr)
        return 2
    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - el diagnóstico no expone datos privados
        print("Retoma QA: la preparación técnica no terminó. Conserva el último recibo.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
