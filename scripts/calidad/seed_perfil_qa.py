"""Prepara o verifica un perfil de QA en un MySQL reservado para su copia."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from decimal import InvalidOperation
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
from perfil_caja_cerrada import ProfileError, create, inventory, validate_passwords
from plataforma_qa import ACTOR_PLATAFORMA

ROOT = Path(__file__).resolve().parents[2]
SOURCE_DB = "waiter_qa_source"
PROFILE = "caja-cerrada"
RESTORE_PROFILE = "wt005-c02-restaurado"
ADMISSION_PROFILE = "wt124-admision"
PRODUCT_PROFILE = "caso-producto-qa"
RESTORE_PROFILES = (RESTORE_PROFILE, ADMISSION_PROFILE)
SEED_PROFILES = (ADMISSION_PROFILE, PRODUCT_PROFILE)
ISOLATED_SCHEMA_PROFILES = (*RESTORE_PROFILES, PRODUCT_PROFILE)
MOUNT_LABEL = "io.waiter.qa.mount"
MANIFEST = "perfil-datos.json"
SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
INITIAL_ACCESS = {"sessions": 0, "attendances": 0, "login_passes": 0}


def require(condition, message):
    if not condition:
        raise ProfileError(message)


def matches(value, pattern, limit):
    return isinstance(value, str) and len(value) <= limit and re.fullmatch(pattern, value)


def private_path(value):
    path = Path(value)
    require(path.is_absolute() and path.resolve() == path, "Se esperaba una ruta absoluta y sin enlaces.")
    return path


def private_json(path, *, missing_ok=False, expected_sha256=None, with_digest=False, parse_float=None):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise ProfileError("Falta un archivo privado requerido por el perfil.") from None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
            "El archivo de QA debe ser regular, privado y del operador.",
        )
        raw = stream.read()
        digest = hashlib.sha256(raw).hexdigest() if expected_sha256 or with_digest else None
        if expected_sha256 is not None:
            require(digest == expected_sha256,
                    "La huella del manifiesto difiere de la configuración protegida.")
        try:
            data = json.loads(raw.decode("utf-8"), parse_float=parse_float)
        except (ValueError, InvalidOperation):
            raise ProfileError("Un archivo privado del perfil no tiene JSON válido.") from None
    require(isinstance(data, dict), "Se esperaba un objeto JSON en un archivo del perfil.")
    return (data, digest) if with_digest else data


def mysql_client_environment(config, *, check_file=True):
    client = config.get("mysql_client")
    if client is None:
        return {}
    require(isinstance(client, dict) and set(client) == {"plugin", "sha256"}
            and isinstance(client["plugin"], str) and matches(client["sha256"], r"[a-f0-9]{64}", 64),
            "Falta la acreditación del complemento MySQL de la copia.")
    path = private_path(client["plugin"])
    require(path.name == "caching_sha2_password.so" and Path(config["state_dir"]) in path.parents,
            "El complemento de autenticación debe pertenecer al estado privado de la copia.")
    if not check_file:
        return {}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise ProfileError("El complemento MySQL acreditado está ausente.") from None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o022,
                "El complemento MySQL debe ser un archivo regular protegido.")
        require(hashlib.file_digest(stream, "sha256").hexdigest() == client["sha256"],
                "La huella del complemento MySQL cambió.")
    return {"MARIADB_PLUGIN_DIR": str(path.parent)}


def isolated_runtime_environment(config):
    from entorno_qa import runtime_environment

    environment = {**runtime_environment(config), **mysql_client_environment(config)}
    if (config.get("admission") or {}).get("caso") == "WT-084-C01":
        from perfil_caso_qa import mfa_environment

        environment.update(mfa_environment(private_json(Path(config["credentials_ref"]))))
    return environment


def capture(command, *, env=None, timeout=15):
    try:
        return subprocess.run(command, check=True, capture_output=True, text=True, env=env, timeout=timeout).stdout
    except (subprocess.SubprocessError, OSError):
        raise ProfileError(f"No se pudo verificar la identidad mediante {command[0]}.") from None


def validate_origins(origins, namespace):
    require(isinstance(origins, dict), "Falta el mapa de orígenes.")
    try:
        central = urlsplit(origins["central"])
        api = urlsplit(origins["api"])
        host, port = central.hostname, central.port
        valid = (
            central.scheme in ("http", "https")
            and matches(host, r"qa-[a-z0-9]+\.waiter\.localhost", 63)
            and port and origins["central"] == f"{central.scheme}://{host}:{port}"
            and api.scheme == "http" and api.hostname == "127.0.0.1"
            and api.port and origins["api"] == f"http://127.0.0.1:{api.port}"
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        valid = False
    require(valid, "El mapa requiere un origen central QA y un API privado con puerto.")
    base = f"{host}:{port}"
    scheme = central.scheme
    require(
        origins == {
            "central": origins["central"], "api": origins["api"],
            "platform": f"{scheme}://platform.{base}", "menu": f"{scheme}://menu.{base}",
            "organizations": {f"{namespace}-{key}": f"{scheme}://{namespace}-{key}.{base}" for key in ("a", "b")},
        },
        "Los orígenes de organización, plataforma y menú deben compartir el origen central QA.",
    )


def load_config(path):
    return validate_config(private_json(path))


def validate_config(raw, *, check_checkout=True, check_runtime=True, unassigned_container=False):
    require(
        type(raw.get("version")) is int and raw["version"] == 1
        and raw.get("profile") in (PROFILE, *ISOLATED_SCHEMA_PROFILES)
        and type(raw.get("profile_version")) is int and raw["profile_version"] == 1,
        "Versión de configuración o perfil incompatible.",
    )
    require(
        raw.get("environment") == "development" and os.getenv("DJANGO_ENV", "development") == "development",
        "El perfil exige modo development.",
    )
    mount = raw.get("mount_id")
    namespace = raw.get("namespace")
    require(matches(mount, SLUG, 32) and matches(namespace, SLUG, 24), "Montaje o namespace inválido.")
    require(isinstance(raw.get("owner"), str) and raw["owner"].strip(), "Falta el titular del montaje.")
    require(raw.get("checkout") == str(ROOT), "El lanzador del perfil no pertenece al checkout acreditado.")
    require(matches(raw.get("sha"), r"(?:[a-f0-9]{40}|[a-f0-9]{64})", 64), "Se requiere un SHA válido.")
    if check_checkout:
        git = ["git", "--no-optional-locks", "-C", str(ROOT)]
        head = capture([*git, "rev-parse", "HEAD"]).strip()
        require(raw["sha"] == head, "El SHA del perfil difiere del checkout.")
        require(
            not capture([*git, "status", "--porcelain", "--untracked-files=no"]),
            "El checkout del perfil tiene cambios en archivos versionados.",
        )
    try:
        state_dir = private_path(raw["state_dir"])
        credentials = private_path(raw["credentials_ref"])
    except (KeyError, TypeError):
        raise ProfileError("Falta la ruta de estado o la referencia protegida de acceso.") from None
    require(credentials.parent == state_dir and credentials.name != MANIFEST,
            "La referencia protegida debe estar dentro del directorio de estado.")
    db = raw.get("db")
    require(
        isinstance(db, dict) and db.keys() == {"host", "port", "source", "name", "container_id", "volume", "user"}
        and db["host"] == "127.0.0.1" and db["source"] == SOURCE_DB
        and db["name"] == "test_waiter_qa_" + mount.replace("-", "_")
        and type(db["port"]) is int and 1 <= db["port"] <= 65535
        and (matches(db["container_id"], r"[a-f0-9]{64}", 64)
             or (unassigned_container and db["container_id"] is None))
        and matches(db["volume"], r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", 100)
        and matches(db["user"], r"[a-zA-Z0-9_]+", 32),
        "Se requiere MySQL por loopback con origen y destino de prueba explícitos y recursos identificados.",
    )
    validate_origins(raw.get("origins"), namespace)
    qualification = raw.get("qualification")
    if "qualification" in raw:
        require(isinstance(qualification, dict) and qualification.keys() == {"system", "socket", "engine_id"}
                and qualification["system"] in ("wsl2", "linux-ci")
                and matches(qualification["socket"], r"unix:///[A-Za-z0-9_./-]+", 512)
                and matches(qualification["engine_id"], r"[A-Za-z0-9:_-]+", 128),
                "La cualificación requiere sistema, socket Unix explícito e identidad del motor Docker.")
    # Los campos operativos del lanzador pueden convivir con el contrato de datos.
    keys = ("version", "environment", "mount_id", "owner", "checkout", "sha", "profile",
            "profile_version", "namespace", "state_dir", "credentials_ref", "db", "origins")
    if qualification:
        keys += ("qualification",)
    if raw["profile"] == RESTORE_PROFILE:
        require(qualification and db["user"] != "root", "La restauración requiere motor acreditado y usuario propio.")
        snapshot = raw.get("snapshot_ref")
        require(isinstance(snapshot, str) and private_path(snapshot) == state_dir / "snapshot.json",
                "Falta el manifiesto privado snapshot.json de la restauración.")
        require(all(matches(raw.get(key), r"[a-f0-9]{64}", 64)
                    for key in ("snapshot_sha256", "origin_receipt_sha256")),
                "Faltan las huellas esperadas del manifiesto y del recibo de custodia.")
        keys += ("snapshot_ref", "snapshot_sha256", "origin_receipt_sha256")
    if raw["profile"] in SEED_PROFILES:
        admission = raw.get("admission")
        require(qualification and db["user"] != "root" and isinstance(admission, dict)
                and {"reparto", "intento", "seed", "operational_deadline_utc"} <= admission.keys()
                and all(matches(admission.get(key), r"[A-Za-z0-9][A-Za-z0-9._-]*", 80)
                        for key in ("reparto", "intento")),
                "La admisión exige motor privado, cuenta de esquema, copia, reparto e intento.")
        if raw["profile"] == ADMISSION_PROFILE:
            require(mount.startswith("wt124-")
                    and set(admission) == {"reparto", "intento", "seed", "operational_deadline_utc"},
                    "La receta de WT-124 requiere sus propios campos y nombre de copia.")
        else:
            from contrato_admision_qa import validate_product_config
            validate_product_config(raw)
        seed = admission["seed"]
        require(isinstance(seed, dict) and seed.get("mode") in {"frio", "reuso"}
                and isinstance(seed.get("directory"), str), "Falta el modo y directorio privado de la semilla.")
        directory = private_path(seed["directory"])
        if seed["mode"] == "frio":
            require(set(seed) == {"mode", "directory"} and directory == state_dir / "semilla",
                    "En frío la semilla se publica únicamente en el estado propio del ensayo.")
        else:
            require(set(seed) == {"mode", "directory", "manifest_sha256"} and directory != state_dir
                    and state_dir not in directory.parents
                    and matches(seed.get("manifest_sha256"), r"[a-f0-9]{64}", 64),
                    "El reúso requiere la huella de una semilla privada de otra copia.")
        deadline_utc(admission["operational_deadline_utc"])
        keys += ("admission",)
    if "mysql_client" in raw:
        require(raw["profile"] in SEED_PROFILES and raw["mysql_client"] is not None,
                "El cliente MySQL cualificado requiere una copia sintética de admisión.")
        mysql_client_environment(raw, check_file=check_runtime)
        keys += ("mysql_client",)
    if "runtime_qa" in raw:
        from entorno_qa import validate_runtime
        validate_runtime(raw)
        keys += ("runtime_qa",)
    return {key: raw[key] for key in keys}


def deadline_utc(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() == timedelta(0):
            return stamp
    except (TypeError, ValueError):
        pass
    raise ProfileError("El límite operativo del intento requiere una hora UTC verificable.")


def remaining(config, maximum, *, allow_expired=False):
    admission = config.get("admission")
    ordinary = (config.get("runtime_qa") or {}).get("ordinary")
    if not admission and not ordinary:
        return maximum
    cutoff = ordinary["deadline"] if ordinary else admission["operational_deadline_utc"]
    left = (deadline_utc(cutoff) - datetime.now(timezone.utc)).total_seconds()
    require(allow_expired or left > 0, "Se agotó la ventana operativa del intento; revisa la devolución propia.")
    return left if maximum is None else min(left, maximum)


@contextmanager
def lock_state(directory, *, write):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "El directorio de estado debe ser privado y del operador.")
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProfileError("Otra operación del perfil tiene el montaje bloqueado.") from None
        yield fd
    finally:
        os.close(fd)


def publish(path, data, directory_fd):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, path)
            os.fsync(directory_fd)
        finally:
            temporary.unlink(missing_ok=True)


def docker_client(environment):
    path = shutil.which("docker", path=environment.get("PATH", os.defpath))
    require(path and Path(path).is_absolute(), "Falta el cliente Docker ejecutable en el PATH efectivo.")
    executable = Path(path).resolve(strict=True)
    require(executable.is_file() and os.access(executable, os.X_OK),
            "El cliente Docker del entorno efectivo no se puede ejecutar.")
    version = capture([str(executable), "--version"], env=environment, timeout=10).strip()
    require(matches(version, r"Docker version [^\r\n]+", 160),
            "El cliente Docker no acreditó su versión en el entorno efectivo.")
    return {"ruta": str(executable), "version": version}


def docker_command(config=None, *, client=None, environment=None):
    qualification = (config or {}).get("qualification")
    inherited = os.getenv("DOCKER_HOST")
    socket = qualification["socket"] if qualification else inherited or "unix:///var/run/docker.sock"
    require(socket.startswith("unix:///"), "Se requiere un socket Docker local.")
    command = [client["ruta"] if client else "docker", "--host", socket]
    if qualification:
        require(not inherited or inherited == socket, "DOCKER_HOST apunta a un socket ajeno a la copia.")
        require(Path(socket.removeprefix("unix://")).is_socket(), "El socket Docker acreditado está ausente.")
        engine = capture([*command, "info", "--format", "{{.ID}}"], env=environment).strip()
        require(engine == qualification["engine_id"], "El socket responde con un motor Docker ajeno a la copia.")
    return command


def qualified_mysql_image(config, docker, *, actual=None, env=None):
    """Resuelve el digest nominado en el motor privado sin descargar imágenes."""
    ordinary = (config.get("runtime_qa") or {}).get("ordinary")
    image = (ordinary["image"] if ordinary else
             config["admission"]["manifest"]["selectores"]["verificador_imagen"]["imagen"])
    reference = actual or image
    if (actual is None and config["qualification"]["system"] == "linux-ci"
            and image == os.getenv("WAITER_QA_CI_MYSQL_DIGEST")):
        reference = f"public.ecr.aws/docker/library/{image}"
    metadata, = json.loads(capture([*docker, "image", "inspect", reference], env=env, timeout=15))
    image_id = metadata["Id"]
    require(matches(image_id, r"sha256:[a-f0-9]{64}", 71)
            and any(ref.rsplit("/", 1)[-1] == image for ref in metadata["RepoDigests"] or [])
            and (actual is None or actual == image_id),
            "El motor privado requiere el contenido MySQL del manifiesto de la copia.")
    return image_id


def mysql_container(config, *, docker=None, env=None):
    db = config["db"]
    docker = docker if docker is not None else docker_command(config)
    container, = json.loads(capture([*docker, "inspect", "--type", "container", db["container_id"]], env=env))
    volume, = json.loads(capture([*docker, "volume", "inspect", db["volume"]], env=env))
    mount_id = config["mount_id"]
    require(
        container["Id"] == db["container_id"]
        and (container["Config"]["Labels"] or {}).get(MOUNT_LABEL) == mount_id
        and volume["Name"] == db["volume"] and volume["Driver"] == "local"
        and (volume["Labels"] or {}).get(MOUNT_LABEL) == mount_id,
        "El contenedor o volumen MySQL no pertenece al montaje.",
    )
    mounts = [row for row in container["Mounts"] if row["Destination"] == "/var/lib/mysql"]
    require(
        len(mounts) == 1 and mounts[0]["Type"] == "volume" and mounts[0]["Name"] == volume["Name"]
        and mounts[0]["Source"] == volume["Mountpoint"] and mounts[0]["RW"],
        "La ruta de datos MySQL no usa el volumen acreditado.",
    )
    if (config.get("admission") or {}).get("manifest"):
        qualified_mysql_image(config, docker, actual=container["Image"], env=env)
    return container, volume


def check_mysql_binding(config, container):
    db = config["db"]
    binding = [{"HostIp": db["host"], "HostPort": str(db["port"])}]
    require(container["State"]["Running"] and container["NetworkSettings"]["Ports"].get("3306/tcp") == binding,
            "MySQL no escucha exclusivamente en el puerto local acreditado.")


def inspect_mysql(config):
    container, volume = mysql_container(config)
    check_mysql_binding(config, container)
    return {"container_id": container["Id"], "volume": volume["Name"], "volume_created_at": volume["CreatedAt"]}


def configure_django(config, db_password, *, database=SOURCE_DB):
    db = config["db"]
    client = isolated_runtime_environment(config)
    # El comando sólo importa Django después de fijar un entorno propio. No hereda proveedores ni archivos .env.
    os.environ.clear()
    os.environ.update({
        **client,
        "DJANGO_SETTINGS_MODULE": "experience_project.settings",
        "DJANGO_ENV": "development",
        "DJANGO_DEBUG": "false",
        "PYTHON_DOTENV_DISABLED": "1",
        "DJANGO_DB_ENGINE": "django.db.backends.mysql",
        "DJANGO_DB_NAME": database,
        "DJANGO_TEST_DB_NAME": db["name"],
        "DB_HOST": db["host"],
        "DB_PORT": str(db["port"]),
        "DB_USER": db["user"],
        "DB_PASSWORD": db_password,
        "DINER_DEMO_ENABLED": "false",
    })
    sys.path.insert(0, str(ROOT / "experience"))
    import django
    from django.conf import settings

    django.setup()
    os.environ.pop("DB_PASSWORD")
    mail = {"BACKEND": "django.core.mail.backends.filebased.EmailBackend",
            "OPTIONS": {"file_path": str(Path(config["state_dir"]) / "mail")}}
    settings.MAILERS = {"default": mail, "waiter": mail}
    settings.MEDIA_ROOT = Path(config["state_dir"]) / "media"


def mysql_identity(connection, name):
    with connection.cursor() as cursor:
        cursor.execute("SELECT DATABASE(), VERSION(), @@server_uuid")
        selected, version, server_uuid = cursor.fetchone()
    require(selected == name and version.startswith("8.4.") and server_uuid,
            "La conexión efectiva no corresponde al MySQL 8.4 acreditado.")
    return server_uuid


def schema_identity(connection):
    from django.db.migrations.executor import MigrationExecutor

    executor = MigrationExecutor(connection)
    require(not executor.migration_plan(executor.loader.graph.leaf_nodes()),
            "El esquema del corpus tiene migraciones pendientes.")
    applied = sorted(executor.loader.applied_migrations)
    return hashlib.sha256(json.dumps(applied).encode()).hexdigest()


def create_schema(connection, name):
    # Reserva atómica. CREATE falla si apareció una base entre el inventario y la preparación.
    with connection.cursor() as cursor:
        quoted_name = connection.ops.quote_name(name)
        cursor.execute(f"CREATE DATABASE {quoted_name} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
    # El runner de Django prepara la base reservada. keepdb impide que borre un esquema.
    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        connection.creation.create_test_db(verbosity=0, autoclobber=False, keepdb=True)


def run_profile(config, command):
    directory = Path(config["state_dir"])
    path = directory / MANIFEST
    with lock_state(directory, write=command in {"prepare", "template"}) as fd:
        saved = private_json(path, missing_ok=True)
        if config["profile"] == RESTORE_PROFILE:
            from restaurar_qa import run_profile as restore
            return restore(config, command, saved, fd)
        if config["profile"] in SEED_PROFILES:
            from semilla_qa import run_profile as admit
            return admit(config, command, saved, fd)
        if saved is None:
            require(command == "prepare", "El montaje aún no tiene un manifiesto de datos.")
        else:
            require(saved.get("state") == "listo", "Hay una preparación parcial. Se conserva el corpus.")
            require(saved.keys() == {"version", "state", "config", "database",
                                     "schema_version", "inventory", "initial_access"}
                    and saved.get("version") == 1 and saved.get("config") == config
                    and saved.get("initial_access") == INITIAL_ACCESS,
                    "La configuración o versión difiere del manifiesto.")

        identity = inspect_mysql(config)
        credentials = private_json(Path(config["credentials_ref"]))
        require(isinstance(credentials.get("db_password"), str) and credentials["db_password"],
                "Falta la referencia válida de acceso a la base.")
        configure_django(config, credentials["db_password"])
        from django.db import connection, transaction

        passwords = credentials.get("accounts")
        require(validate_passwords(passwords), "Faltan credenciales ficticias válidas para los actores del perfil.")
        platform_password = None
        if "platform" in credentials:
            platform = credentials["platform"]
            require(isinstance(platform, dict) and platform.keys() == {ACTOR_PLATAFORMA},
                    "La sección de plataforma requiere el operador ficticio de la receta.")
            platform_password = platform[ACTOR_PLATAFORMA]
            require(isinstance(platform_password, str) and 8 <= len(platform_password) <= 128,
                    "Falta una credencial ficticia válida de plataforma.")
        identity["server_uuid"] = mysql_identity(connection, SOURCE_DB)
        name = config["db"]["name"]
        if saved is not None:
            require(saved.get("database") == identity, "La base efectiva difiere de la base del manifiesto.")
            connection.close()
            connection.settings_dict["NAME"] = name
            require(mysql_identity(connection, name) == identity["server_uuid"], "Cambió el servidor MySQL.")
            require(saved.get("schema_version") == schema_identity(connection), "Cambió el esquema del perfil.")
            require(saved.get("inventory") == inventory(config, passwords, platform_password=platform_password), "El estado del perfil difiere del manifiesto.")
            return ("reutilizado" if command == "prepare" else "verificado"), saved

        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = %s", [name])
            require(cursor.fetchone() is None, "El destino ya existe sin un manifiesto válido.")
        publish(path, {"version": 1, "state": "preparando", "config": config, "database": identity}, fd)
        create_schema(connection, name)
        require(mysql_identity(connection, name) == identity["server_uuid"], "Cambió el servidor MySQL.")
        schema = schema_identity(connection)
        with transaction.atomic():
            create(config, passwords, platform_password=platform_password)
            data = inventory(config, passwords, initial=True, platform_password=platform_password)
        manifest = {"version": 1, "state": "listo", "config": config, "database": identity,
                    "schema_version": schema, "inventory": data, "initial_access": INITIAL_ACCESS}
        publish(path, manifest, fd)
        return "creado", manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "verify", "template"))
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    try:
        config = load_config(args.config)
        require(args.command != "template" or config["profile"] == PRODUCT_PROFILE,
                "La plantilla anticipada requiere una reserva de producto.")
        result, manifest = run_profile(config, args.command)
    except ProfileError as exc:
        print(f"Perfil QA: {exc}", file=sys.stderr)
        return 2
    except (Exception, SystemExit) as exc:
        # Las excepciones del driver o del entorno pueden incluir material de acceso.
        error = exc.__class__.__name__
        if error in {"OperationalError", "InterfaceError"} and exc.args and type(exc.args[0]) is int:
            error += f" MySQL {exc.args[0]}"
        print(f"Perfil QA: falló {args.command} ({error}). Revisa la base y el estado privado del montaje.",
              file=sys.stderr)
        return 1
    print(json.dumps({"result": result, "manifest": manifest}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
