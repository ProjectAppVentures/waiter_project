"""Genera y reutiliza la plantilla privada de MySQL que precede a los datos de cada ensayo."""
import hashlib
import os
import shutil
import subprocess
import time
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path

from perfil_caja_cerrada import create, validate_passwords
from recursos_qa import now
from restaurar_qa import compatible_schema, import_dump, inventory, mysql_version, verified_dump, verify_writer
from seed_perfil_qa import (
    ADMISSION_PROFILE, PRODUCT_PROFILE, MANIFEST, ROOT, ProfileError, configure_django, deadline_utc, docker_command,
    inspect_mysql, lock_state, matches, mysql_identity, private_json, publish, remaining, require, schema_identity,
)

INPUTS = (
    "experience/requirements.txt", "frontend/package-lock.json", "scripts/calidad/semilla_qa.py",
    "scripts/calidad/seed_perfil_qa.py", "scripts/calidad/restaurar_qa.py", "scripts/calidad/perfil_caja_cerrada.py",
)


def recipe_sha(*, product=False):
    inputs = INPUTS
    if product:
        inputs += ("scripts/calidad/contrato_admision_qa.py", "scripts/calidad/perfil_caso_qa.py",
                   "scripts/calidad/historial_ronda.py")
    migrations = sorted(str(path.relative_to(ROOT)) for path in (ROOT / "experience").glob("**/migrations/*.py"))
    sha = hashlib.sha256()
    for name in (*inputs, *migrations):
        sha.update(name.encode() + b"\0" + hashlib.sha256((ROOT / name).read_bytes()).digest())
    return sha.hexdigest()


def seed_root(config):
    return Path(config["admission"]["seed"]["directory"])


def read_seed(config):
    expected = config["admission"]["seed"]["manifest_sha256"]
    directory = seed_root(config)
    with lock_state(directory, write=False):
        manifest = private_json(directory / "semilla.json", expected_sha256=expected)
        case = config["admission"].get("caso")
        profile = config.get("profile", ADMISSION_PROFILE)
        product = profile == PRODUCT_PROFILE
        from contrato_admision_qa import copy_prefix
        prefix = copy_prefix(case) if product else "wt124"
        require(manifest.get("version") == 1 and manifest.get("profile") == profile
                and manifest.get("case") == case and manifest.get("synthetic") is True
                and manifest.get("sha") == config["sha"]
                and manifest.get("recipe_sha256") == (recipe_sha(product=True) if product else recipe_sha())
                and manifest.get("copy") != config["mount_id"]
                and matches(manifest.get("copy"), prefix + r"-[a-z0-9-]+", 32)
                and (not product or directory.parent.name == ".qa-" + manifest["copy"])
                and all(matches(manifest.get(key), r"[a-f0-9]{64}", 64)
                        for key in ("dump_sha256", "origin_sha256", "schema")),
                "Semilla incompatible con el SHA, la receta o la procedencia del ensayo.")
        if manifest.get("prepared_in_advance"):
            controlled = config["admission"].get("manifest")
            require(product and controlled and manifest.get("project") == "Waiter"
                    and manifest.get("mysql_image") == controlled["selectores"]["verificador_imagen"]["imagen"]
                    and deadline_utc(manifest.get("prepared_at")) <= deadline_utc(now())
                    < deadline_utc(manifest.get("valid_through")),
                    "La base migrada venció o no corresponde a la imagen de la copia.")
        origin = private_json(directory / "origen.json", expected_sha256=manifest["origin_sha256"])
        require(origin == {k: v for k, v in manifest.items() if k not in {"dump_sha256", "origin_sha256"}},
                "El recibo de origen difiere del manifiesto de semilla.")
        return manifest


def server_profile(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT VERSION(), @@character_set_server, @@collation_server, @@lower_case_table_names, @@sql_mode")
        version, charset, collation, case, mode = cursor.fetchone()
    mysql_version(version)
    return {"version": version, "charset": charset, "collation": collation, "case": case, "mode": mode}


def empty_schema(connection, name):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s LIMIT 1", [name])
        require(cursor.fetchone() is None, "El esquema de admisión ya contiene tablas. Se conserva intacto.")


def clean_template(*, product=False):
    from accounts.models import Account, LoginPass, Session
    from experience_app.models import Diner, Order, TableSession
    from tenancy.models import PlatformUser

    models = (Account, LoginPass, Session, Diner, Order, TableSession, PlatformUser)
    if product:
        from sales.models import CashMove, CashShift, Order as SalesOrder, Payment

        models += (CashMove, CashShift, SalesOrder, Payment)
    require(not any(model.objects.exists() for model in models),
            "La semilla anterior a los actores contiene cuentas, sesiones, pedidos o movimientos.")


def write_seed(config, docker, password, schema, engine, directory, *, template=False):
    directory.mkdir(mode=0o700, exist_ok=False)
    db = config["db"]
    command = [*docker, "exec", "--env", "MYSQL_PWD", db["container_id"], "mysqldump",
               "--no-defaults", "--protocol=TCP", "--host=127.0.0.1", "--user", db["user"], "--single-transaction",
               "--skip-lock-tables", "--skip-add-locks", "--skip-add-drop-table", "--no-tablespaces",
               "--set-gtid-purged=OFF", "--column-statistics=0", db["name"]]
    with lock_state(directory, write=True) as fd:
        dump = directory / "snapshot.sql"
        with os.fdopen(os.open(dump, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w+b") as stream:
            result = subprocess.run(command, env={"MYSQL_PWD": password}, stdout=stream,
                                    stderr=subprocess.DEVNULL, timeout=remaining(config, 90), check=False)
            require(result.returncode == 0 and stream.tell() > 0, "No se pudo exportar la semilla privada.")
            stream.flush()
            os.fsync(stream.fileno())
            stream.seek(0)
            dump_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        product = config["profile"] == PRODUCT_PROFILE
        origin = {"version": 1, "profile": config["profile"], "synthetic": True, "copy": config["mount_id"],
                  "sha": config["sha"], "recipe_sha256": recipe_sha(product=True) if product else recipe_sha(),
                  "schema": schema, "engine": engine}
        if product:
            origin["case"] = config["admission"]["caso"]
        if template:
            admission = config["admission"]
            origin.update(project="Waiter", prepared_in_advance=True, prepared_at=now(),
                          valid_through=admission["operational_deadline_utc"],
                          mysql_image=admission["manifest"]["selectores"]["verificador_imagen"]["imagen"])
            remaining(config, None)
        origin_path = directory / "origen.json"
        publish(origin_path, origin, fd)
        manifest = {**origin, "origin_sha256": hashlib.sha256(origin_path.read_bytes()).hexdigest(), "dump_sha256": dump_sha}
        path = directory / "semilla.json"
        publish(path, manifest, fd)
        return manifest, hashlib.sha256(path.read_bytes()).hexdigest()


def create_scenario(config, passwords):
    from accounts.models import Account
    from catalog.models import Category, Product
    from django.db import transaction
    from experience_app.adapters.core.pos import resolve
    from experience_app.services import catalog, orders, sessions
    from sales.models import CashShift, Order
    from tables.models import Table
    from tenancy.models import Restaurant

    with transaction.atomic():
        create(config, passwords)
        org_a, org_b = (f'{config["namespace"]}-{key}' for key in ("a", "b"))
        a1 = Restaurant.objects.get(organization__slug=org_a, slug="sede-uno")
        a2 = Restaurant.objects.get(organization__slug=org_a, slug="sede-dos")
        b1 = Restaurant.objects.get(organization__slug=org_b, slug="sede-uno")
        a_floor = a1.floors.get()
        home = Table.objects.get(floor=a_floor, number=1)
        tables = {"principal": home, "otra_mesa": Table.objects.create(floor=a_floor, number=2),
                  "otra_sede": Table.objects.create(floor=a2.floors.get(), number=1),
                  "otra_organizacion": Table.objects.create(floor=b1.floors.get(), number=1)}
        waiter = Account.objects.get(username="mesero", organization_id=a1.organization_id)
        cashier = Account.objects.get(username="cajero", organization_id=a1.organization_id)
        shift = CashShift.objects.create(restaurant=a1, opened_by=cashier, opening_cash=0)
        category = Category.objects.create(organization=a1.organization, name="Carta ficticia WT-124")
        item = Product.objects.create(organization=a1.organization, name="Arepa QA admisión", kind="dish", price=18000)
        item.categories.add(category)
        visits = {}
        for role, table in tables.items():
            site = table.floor.restaurant
            tenant = resolve(site.organization.slug, site.slug, table.token)
            visit, diner = sessions.open_session(tenant, None)
            visits[role] = str(visit.pk)
            if role == "principal":
                sessions.add_line(visit, diner, catalog.find_product(tenant, item.pk), 1)
                order, created = orders.confirm(visit, diner, prepay=True)
                require(created and order.state == order.CHECKOUT, "No se preparó el pedido pendiente del ensayo.")
        number = Order.objects.get(uuid=order.pk).number
        return {"actor": waiter.username, "actor_id": waiter.pk, "shift": shift.pk,
                "visit": visits["principal"], "order": str(order.pk), "number": number, "visits": visits,
                "tables": {role: table.pk for role, table in tables.items()}}


def migrate_cold(config):
    from django.core.management import call_command

    trace = Path(config["state_dir"]) / "migraciones-qa.log"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(trace, flags, 0o600), "w", buffering=1, encoding="utf-8") as output:
        output.write(f"{now()} inicio de migraciones\n")
        # Los receptores de post_migrate también escriben directamente en stdout.
        with redirect_stdout(output):
            call_command("migrate", interactive=False, verbosity=2, no_color=True, stdout=output, stderr=StringIO())
        output.write(f"{now()} fin de migraciones\n")


def prepare_schema(config, connection, docker, password, engine, identity, path, fd, *, template=False):
    name = config["db"]["name"]
    empty_schema(connection, name)
    admission = config["admission"]
    seed = admission["seed"]
    started = time.monotonic_ns()
    recovery = None
    directory = seed_root(config)
    with ExitStack() as resources:
        stream = None
        if seed["mode"] == "reuso":
            try:
                manifest = read_seed(config)
                require(manifest.get("engine") == engine, "El MySQL o sus parámetros son incompatibles con la semilla.")
                compatible_schema(connection, manifest["schema"])
                stream = resources.enter_context(verified_dump(directory / "snapshot.sql", manifest["dump_sha256"]))
            except (FileNotFoundError, ProfileError) as exc:
                if not admission.get("cold_fallback"):
                    raise
                recovery = {"causa": str(exc) if isinstance(exc, ProfileError) else "Falta un archivo de la plantilla.",
                            "reuso_intentado_ns": time.monotonic_ns() - started}
                directory = Path(config["state_dir"]) / "semilla"
        if stream is not None:
            publish(path, {"state": "preparando", "config": config}, fd)
            import_dump(config, docker, password, stream)
            connection.close()
            require(mysql_identity(connection, name) == identity["server_uuid"]
                    and schema_identity(connection) == manifest["schema"], "El destino o sus migraciones cambiaron.")
            clean_template(product=config["profile"] == PRODUCT_PROFILE)
            return manifest, seed["manifest_sha256"], None

    require(not directory.exists(), "Ya existe una preparación de semilla en el estado de esta copia.")
    publish(path, {"state": "preparando", "config": config, **({"seed_recovery": recovery} if recovery else {})}, fd)
    remaining(config, 90)
    migrate_cold(config)
    clean_template(product=config["profile"] == PRODUCT_PROFILE)
    manifest, fingerprint = write_seed(config, docker, password, schema_identity(connection), engine, directory,
                                       template=template)
    return manifest, fingerprint, recovery


def run_profile(config, command, saved, fd):
    path = Path(config["state_dir"]) / MANIFEST
    if saved is not None:
        require(saved.get("state") == "listo" and saved.get("config") == config,
                "La admisión tiene un estado parcial u otra configuración.")
    else:
        require(command in {"prepare", "template"}, "La admisión aún carece de datos verificados.")
    if command == "template":
        require(saved is None and config["profile"] == PRODUCT_PROFILE and config["admission"].get("manifest")
                and config["admission"]["seed"]["mode"] == "frio",
                "La base migrada requiere un destino técnico propio en frío.")

    access = private_json(Path(config["credentials_ref"]))
    password, accounts = access.get("db_password"), access.get("accounts")
    require(isinstance(password, str) and password and validate_passwords(accounts),
            "Faltan accesos protegidos del esquema y actores propios.")
    identity = inspect_mysql(config)
    docker = docker_command(config)
    binary = shutil.which(docker[0])
    require(binary is not None, "Falta el cliente Docker del motor acreditado.")
    docker[0] = binary
    name = config["db"]["name"]
    if saved is None:
        remaining(config, 90)
    configure_django(config, password, database=name)
    from django.db import connection
    from MySQLdb import get_client_info

    identity["server_uuid"] = mysql_identity(connection, name)
    engine = server_profile(connection)
    verify_writer(connection, name)
    if saved is None:
        manifest, manifest_sha, recovery = prepare_schema(
            config, connection, docker, password, engine, identity, path, fd, template=command == "template",
        )
        if command == "template":
            receipt = {"version": 1, "state": "plantilla", "config": config, "database": identity,
                       "seed": manifest, "seed_sha256": manifest_sha}
            publish(path, receipt, fd)
            return "plantilla", receipt
        remaining(config, 90)
        if config["profile"] == PRODUCT_PROFILE:
            from perfil_caso_qa import create_product_fixture
            scenario = create_product_fixture(config, access)
        else:
            scenario = create_scenario(config, accounts)
    else:
        scenario = saved["scenario"]
        manifest, manifest_sha = saved["seed"], saved["seed_sha256"]
        recovery = saved.get("seed_recovery")

    schema = schema_identity(connection)
    if config["profile"] == PRODUCT_PROFILE:
        from perfil_caso_qa import product_inventory
        data = product_inventory(config, scenario)
    else:
        from experience_app.models import TableSession
        data = inventory(config, scenario, accounts, number=scenario["number"])
        require({str(pk) for pk in TableSession.objects.values_list("pk", flat=True)} == set(scenario["visits"].values()),
                "El ensayo agregó visitas o perdió uno de los ámbitos previstos.")
    receipt = {"version": 1, "state": "listo", "config": config, "scenario": scenario, "seed": manifest,
               "seed_sha256": manifest_sha, "schema_version": schema, "database": identity,
               "inventory": data, "engine": engine}
    if recovery is not None:
        receipt["seed_recovery"] = recovery
    if config.get("mysql_client"):
        receipt["mysql_client"] = {"version": get_client_info(), "plugin_sha256": config["mysql_client"]["sha256"]}
    if saved is not None:
        require(receipt == saved, "Cambió la base, el estado inicial o el aislamiento de la admisión.")
        return ("reutilizado" if command == "prepare" else "verificado"), saved
    publish(path, receipt, fd)
    return "creado", receipt
