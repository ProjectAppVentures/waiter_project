"""Arranca, verifica y detiene una copia QA con recibo de pertenencia."""

import argparse
import fcntl
import hashlib
import json
import os
import secrets
import signal
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
from perfil_caja_cerrada import validate_passwords
from entorno_qa import STOP_ENVIRONMENT, check_service_runtime, service_environment
from procesos_estabilidad_qa import DataBudgetFailure, GRANT_LIMIT, ProcessFailure, ordinary_data_budget, run_private
from recursos_qa import (
    assert_identity,
    await_service,
    expected_identity,
    http_json,
    launch,
    native_mysql_storage,
    native_storage,
    now,
    port_occupied,
    service_execution,
    stop_service,
    verify_service,
)
from seed_perfil_qa import (
    ADMISSION_PROFILE,
    ISOLATED_SCHEMA_PROFILES,
    MANIFEST,
    MOUNT_LABEL,
    PRODUCT_PROFILE,
    RESTORE_PROFILE,
    ROOT,
    ProfileError,
    capture,
    check_mysql_binding,
    docker_client,
    docker_command,
    inspect_mysql,
    isolated_runtime_environment,
    mysql_container,
    private_json,
    publish,
    qualified_mysql_image,
    remaining,
    require,
    validate_config,
)

RECEIPT = "montaje-qa.json"
RESOLVED = "perfil-config.json"
ADMISSION_SEAL = "preparacion-admision.json"
PREPARATION_RECEIPT = "preparacion-recibo.json"
PREPARATION_FAILURE = "preparacion-fallo.json"
NODE_RECEIPT = "dependencias-node.json"
PROVISION_LABEL = "io.waiter.qa.provision"


@contextmanager
def locked(directory, *, write):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "El directorio del montaje debe ser privado y del titular.")
        flags = (os.O_RDWR | os.O_CREAT) if write else os.O_RDONLY
        try:
            lock = os.open(directory / "lanzador.lock", flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        except FileNotFoundError:
            raise ProfileError("El montaje aún no tiene un recibo de arranque.") from None
        try:
            info = os.fstat(lock)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                    "El bloqueo del montaje debe ser privado y del titular.")
            try:
                fcntl.flock(lock, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ProfileError("Otra operación tiene bloqueado el montaje.") from None
            yield fd
        finally:
            os.close(lock)
    finally:
        os.close(fd)


def private_storage(path):
    require(path.resolve() == path, "El almacenamiento del montaje no admite enlaces.")
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
            "Los logs, medios y correo deben estar en directorios privados del montaje.")


class Mount:
    def __init__(self, config, directory_fd, source, *, stopping=False):
        self.config = config
        self.source = source
        self.directory = Path(config["state_dir"])
        self.directory_fd = directory_fd
        self.qualification = config.get("qualification")
        self.admission = config.get("admission")
        self.manifest = (self.admission or {}).get("manifest")
        ordinary = (config.get("runtime_qa") or {}).get("ordinary")
        product_windows = self.manifest and self.qualification and self.qualification["system"] == "wsl2"
        self.docker_client = None
        self.docker_env = None
        if ordinary or product_windows:
            self.docker_env = STOP_ENVIRONMENT if stopping else None
            environment = self.docker_env if stopping else service_environment(config)
            self.docker_client = docker_client(environment)
            self.docker = docker_command(config, client=self.docker_client, environment=environment)
        else:
            self.docker = docker_command(config)
        self.filesystems = {}
        self.front = ROOT / "frontend"
        self.api = ROOT / "experience"
        self.ports = self.manifest["puertos"] if self.manifest else {
            "frontend": urlsplit(config["origins"]["central"]).port,
            "api": urlsplit(config["origins"]["api"]).port, "mysql": config["db"]["port"],
        }
        require(len(set(self.ports.values())) == 3, "Next, API y MySQL requieren puertos distintos.")
        self.container_name = f"waiter-qa-{config['mount_id']}"
        self.receipt = private_json(self.directory / RECEIPT, missing_ok=True)
        self.timings = []
        self.record_operation = False
        if self.receipt is not None:
            require(self.receipt.get("version") == 1 and self.receipt.get("config") == config,
                    "El recibo pertenece a otra configuración o montaje.")

    def docker_identity(self):
        if self.docker_client is None:
            return None
        return {**self.docker_client, "socket": self.qualification["socket"],
                "engine_id": self.qualification["engine_id"]}

    def save(self):
        publish(self.directory / RECEIPT, self.receipt, self.directory_fd)

    def execute(self, action, prepare, *, frontend=None):
        try:
            with self.phase("total"):
                return self.up(prepare, frontend=frontend) if action == "up" else getattr(self, action)()
        finally:
            if self.record_operation:
                self.receipt["last_operation"] = self.timings.copy()
                if self.admission and action == "up":
                    self.receipt.setdefault("admission_started_utc", self.timings[-1]["started_at"])
                self.save()

    @contextmanager
    def phase(self, name):
        started_at, started = now(), time.monotonic()
        failure = {}
        try:
            yield
        except ProcessFailure as error:
            if name != "total":
                failure["fallo"] = error.diagnostic
            raise
        finally:
            self.timings.append({"phase": name, "started_at": started_at, "finished_at": now(),
                                 "seconds": round(time.monotonic() - started, 3), **failure})

    def new_receipt(self, *, template=False):
        self.receipt = {
            "version": 1, "state": "preparando", "config": self.config,
            "branch": capture(["git", "-C", str(ROOT), "rev-parse", "--abbrev-ref", "HEAD"]).strip(),
            "ports": self.ports, "database": None, "services": {},
            "profile_config": str(self.directory / RESOLVED), "profile_manifest": str(self.directory / MANIFEST),
            "storage": {"logs": str(self.directory / "logs"), "media": str(self.directory / "media"),
                        "mail": str(self.directory / "mail"), "api_cache": "locmem",
                        "next_cache": str(self.front / ".next")},
        }
        if template:
            self.receipt["solo_plantilla"] = True
        self.save()

    def ensure_free(self, keys):
        for key in keys:
            require(not port_occupied(self.ports[key]), f"El puerto de {key} ya tiene un listener.")

    def check_storage(self, container=None):
        if not self.qualification:
            return
        paths = {"checkout": ROOT, "estado": self.directory}
        for name in ("logs", "media", "mail"):
            path = self.directory / name
            if path.exists():
                paths[name] = path
        if (self.front / ".next").exists():
            paths["next_cache"] = self.front / ".next"
        if self.admission:
            seed = Path(self.admission["seed"]["directory"])
            if seed.exists() or (self.admission["seed"]["mode"] == "reuso" and not self.admission.get("cold_fallback")):
                paths["semilla"] = seed
        self.filesystems = native_storage(paths, self.qualification["system"])
        if container is not None:
            self.filesystems["mysql"] = native_mysql_storage(self.docker, container)

    def check_frontend(self):
        for name in (".env", ".env.local", ".env.development", ".env.development.local"):
            path = self.front / name
            require(not path.exists() and not path.is_symlink(), "El frontend QA requiere un checkout sin .env heredado.")
        require(not (self.front / ".next").is_symlink(), "La caché de Next debe pertenecer a la copia.")

    def credentials(self):
        data = private_json(Path(self.config["credentials_ref"]))
        require(isinstance(data.get("db_password"), str) and data["db_password"],
                "Falta la referencia válida de acceso a MySQL.")
        if self.config["profile"] == RESTORE_PROFILE:
            from restaurar_qa import snapshot_manifest
            scenario = snapshot_manifest(self.config)["scenario"]
            accounts = data.get("accounts")
            require(isinstance(accounts, dict) and isinstance(accounts.get(scenario["actor"]), str),
                    "Falta la referencia protegida del mesero del respaldo.")
        else:
            require(validate_passwords(data.get("accounts")), "Faltan credenciales ficticias del perfil.")
        return data["db_password"]

    def check_new_database(self):
        volume = self.config["db"]["volume"]
        containers = capture([*self.docker, "ps", "-a", "--format", "{{.Names}}"], env=self.docker_env).splitlines()
        volumes = capture([*self.docker, "volume", "ls", "--format", "{{.Name}}"], env=self.docker_env).splitlines()
        require(self.container_name not in containers and volume not in volumes,
                "El nombre de contenedor o volumen ya está en uso. Se conserva el recurso existente.")

    def resolve_config(self, container_id):
        return {**self.config, "db": {**self.config["db"], "container_id": container_id}}

    def register_db(self, config):
        container, volume = mysql_container(config, docker=self.docker)
        require(container["HostConfig"]["RestartPolicy"]["Name"] == "no",
                "El MySQL de QA debe estar configurado sin reinicio automático.")
        self.receipt["database"] = {"container_id": container["Id"], "volume": volume["Name"],
                                    "volume_created_at": volume["CreatedAt"]}
        self.save()

    def database(self):
        require(self.receipt.get("database"), "Falta el recibo de pertenencia de MySQL.")
        saved = self.receipt["database"]
        config = self.resolve_config(saved["container_id"])
        container, volume = mysql_container(config, docker=self.docker, env=self.docker_env)
        require(volume["CreatedAt"] == saved["volume_created_at"] and volume["Name"] == saved["volume"]
                and container["HostConfig"]["RestartPolicy"]["Name"] == "no",
                "El volumen o la política de reinicio difiere del montaje acreditado.")
        if container["State"]["Running"]:
            check_mysql_binding(config, container)
        return config, container

    def wait_mysql(self, container_id):
        command = [*self.docker, "exec", container_id, "mysqladmin", "--protocol=tcp",
                   "--host=127.0.0.1", "ping", "--silent"]
        deadline = time.monotonic() + remaining(self.config, 90)
        while time.monotonic() < deadline:
            try:
                result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        timeout=min(5, max(0.001, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                pass
            else:
                if result.returncode == 0:
                    return
            time.sleep(min(0.5, max(0, deadline - time.monotonic())))
        raise ProfileError("Se agotó la espera de disponibilidad de MySQL.")

    def create_database(self, password):
        db = self.config["db"]
        image = ["mysql:8.4"]
        if self.manifest or (self.config.get("runtime_qa") or {}).get("ordinary"):
            image = ["--pull=never", qualified_mysql_image(self.config, self.docker)]
        label = f"{MOUNT_LABEL}={self.config['mount_id']}"
        provision = secrets.token_hex(16)
        reservation = f"{PROVISION_LABEL}={provision}"
        capture([*self.docker, "volume", "create", "--label", label, "--label", reservation, db["volume"]])
        volume, = json.loads(capture([*self.docker, "volume", "inspect", db["volume"]]))
        require((volume["Labels"] or {}).get(PROVISION_LABEL) == provision,
                "Otro proceso reservó el volumen. Se conserva intacto.")
        self.ensure_free(("mysql",))
        root_password = password if db["user"] == "root" else secrets.token_urlsafe(32)
        restoring = self.config["profile"] in ISOLATED_SCHEMA_PROFILES
        database = db["name"] if restoring else db["source"]
        variables = {"MYSQL_DATABASE": database, "MYSQL_ROOT_PASSWORD": root_password}
        if restoring:
            variables["MYSQL_ROOT_HOST"] = "localhost"
        elif db["user"] == "root":
            variables["MYSQL_ROOT_HOST"] = "%"
        else:
            variables.update({"MYSQL_USER": db["user"], "MYSQL_PASSWORD": password})
        env_args = [flag for key in variables for flag in ("--env", key)]
        container_id = capture([
            *self.docker, "run", "--detach", "--restart=no", "--name", self.container_name,
            "--label", label, "--label", reservation,
            "--mount", f"type=volume,source={db['volume']},target=/var/lib/mysql",
            "--publish", f"127.0.0.1:{db['port']}:3306", *env_args,
            *image, "--character-set-server=utf8mb4", "--collation-server=utf8mb4_0900_ai_ci",
            *(["--partial-revokes=ON"] if restoring else []),
        ], env={**os.environ, **variables}, timeout=remaining(self.config, 180)).strip()
        config = self.resolve_config(container_id)
        self.register_db(config)
        return config, root_password

    def grant_profile_database(self, config, root_password):
        db = config["db"]
        if db["user"] != "root":
            schema = db["name"].replace("_", "\\_")
            grant = f"GRANT ALL ON `{schema}`.* TO '{db['user']}'@'%'"
            capture([*self.docker, "exec", "--env", "MYSQL_PWD", db["container_id"],
                     "mysql", "--user=root", "--execute", grant],
                    env={**os.environ, "MYSQL_PWD": root_password})

    def grant_restore_database(self, config, root_password, password):
        db = config["db"]
        writer = f"'{db['user']}'@'%'"
        secret = password.replace("'", "''")
        # Con partial_revokes activo el nombre se concede sin el escape de guiones bajos del entrypoint.
        sql = ("SET SESSION sql_mode = 'NO_BACKSLASH_ESCAPES';\n"
               f"CREATE USER {writer} IDENTIFIED BY '{secret}';\n"
               f"GRANT ALL PRIVILEGES ON `{db['name']}`.* TO {writer};\n")
        command = [*self.docker, "exec", "-i", "--env", "MYSQL_PWD", db["container_id"], "mysql",
                   "--no-defaults", "--binary-mode=1", "--protocol=socket", "--user=root"]
        result = subprocess.run(command, input=sql, text=True, env={**os.environ, "MYSQL_PWD": root_password},
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=remaining(config, 30), check=False)
        require(result.returncode == 0, "MySQL no pudo preparar el permiso literal del esquema de restauración.")

    def data_config(self, config, *, register=False):
        data = {key: value for key, value in config.items() if key != "python"}
        path = self.directory / RESOLVED
        existing = private_json(path, missing_ok=True)
        if existing is None and register:
            publish(path, data, self.directory_fd)
        else:
            require(existing == data, "La referencia del perfil difiere del montaje acreditado.")
        return path

    def profile(self, config, *, prepare=False, register=False, external=False, template=False):
        ordinary = (self.config.get("runtime_qa") or {}).get("ordinary")
        command = "template" if template else "prepare" if prepare else "verify"
        expected = {"template": "plantilla", "prepare": "creado", "verify": "verificado"}[command]
        limit = None if (prepare or template) and self.admission else 120
        budget = ordinary_data_budget(self.config) if ordinary and prepare else remaining(self.config, limit)
        path = self.source if external else self.data_config(config, register=register)
        arguments = [config["python"], str(ROOT / "scripts/calidad/seed_perfil_qa.py"), command, "--config", str(path)]
        environment = {**service_environment(config), "DOCKER_HOST": self.docker[-1]}
        started = now(), time.monotonic()

        def failure(message, cause, observation=None):
            return ProcessFailure(message, phase="perfil_datos", cause=cause, start=started, limit=budget,
                                  observation=observation)

        try:
            if ordinary:
                execution = run_private(arguments, cwd=ROOT, env=environment, timeout=budget)
            else:
                execution = subprocess.run(arguments, cwd=ROOT, env=environment, timeout=budget,
                                           capture_output=True, text=True)
        except subprocess.TimeoutExpired as error:
            raise failure("Venció el plazo del proceso de datos.", "plazo_perfil", error) from None
        except InterruptedError as error:
            raise failure("La operación de datos fue interrumpida.", "perfil_interrumpido", error) from None
        except OSError as error:
            raise failure("No se pudo ejecutar el proceso de datos.", "perfil_inejecutable", error) from None
        if execution.returncode:
            diagnostic = next((line for line in execution.stderr.splitlines() if line.startswith("Perfil QA: ")), "")
            raise failure(diagnostic or "El perfil de datos devolvió un conflicto.", "salida_hijo", execution)
        if not execution.stdout.strip():
            raise failure("El perfil de datos terminó sin recibo JSON.", "recibo_ausente", execution)
        try:
            data = json.loads(execution.stdout)
        except json.JSONDecodeError:
            raise failure("El perfil de datos no devolvió un recibo JSON válido.", "recibo_invalido", execution) from None
        manifest = data.get("manifest") if isinstance(data, dict) else None
        if (not isinstance(manifest, dict) or data.get("result") != expected
                or manifest.get("config") != {key: value for key, value in config.items() if key != "python"}):
            raise failure("El manifiesto de datos no acredita el perfil esperado.", "recibo_invalido", execution)
        return manifest

    def services(self, config, password):
        origins = config["origins"]
        manifest = (config.get("admission") or {}).get("manifest")
        public = [origins[key] for key in ("central", "platform", "menu")] + list(origins["organizations"].values())
        db = config["db"]
        system = service_environment(config)
        node = (config.get("runtime_qa") or {}).get("node")
        next_command = [str(self.front / "node_modules/.bin/next")]
        if node:
            next_command.insert(0, node)
        api_env = {
            **system, **isolated_runtime_environment(config), "DJANGO_SETTINGS_MODULE": "experience_project.settings", "DJANGO_ENV": "development",
            "DJANGO_DEBUG": "false", "PYTHON_DOTENV_DISABLED": "1", "WAITER_QA_STATE_DIR": str(self.directory),
            "WAITER_QA_MOUNT_CONFIG": str(self.source), "DOCKER_HOST": self.docker[-1],
            "DJANGO_DB_ENGINE": "django.db.backends.mysql", "DJANGO_DB_NAME": db["name"],
            "DB_HOST": db["host"], "DB_PORT": str(db["port"]), "DB_USER": db["user"], "DB_PASSWORD": password,
            "POS_URL": origins["central"], "PLATFORM_URL": origins["platform"], "DINER_PUBLIC_URL": origins["menu"],
            "DJANGO_CORS_ALLOWED_ORIGINS": ",".join(public),
            "DJANGO_ALLOWED_HOSTS": ",".join(["127.0.0.1", "localhost", *[urlsplit(url).hostname for url in public]]),
            "EMAIL_BACKEND": "django.core.mail.backends.filebased.EmailBackend",
            "DINER_DEMO_ENABLED": "false", "DINER_EMAIL_ENABLED": "false",
        }
        if manifest:
            api_env.update(manifest["destinos"]["entorno"])
        front_env = {
            **{key: value for key, value in system.items() if key in ("PATH", "HOME", "LANG", "TZ")},
            "NODE_ENV": "development", "NEXT_TELEMETRY_DISABLED": "1",
            "NEXT_PUBLIC_WAITER_QA_CENTRAL_HOST": urlsplit(origins["central"]).hostname,
            "WAITER_QA_ACCESS_HOSTS": ",".join(urlsplit(url).netloc for url in public if url != origins["menu"]),
            "EXPERIENCE_ORIGIN": origins["api"],
        }
        versions = (
            ("api", [config["python"], "manage.py", "runserver", f"127.0.0.1:{self.ports['api']}", "--noreload"],
             self.api, api_env),
            ("frontend", [*next_command, "dev", "--hostname", "127.0.0.1",
                          "--port", str(self.ports["frontend"])], self.front, front_env),
        )
        for name, argv, cwd, env in versions:
            with self.phase(f"arranque_{name}"):
                remaining(config, 120)
                log = Path(manifest["logs"][name]) if manifest else self.directory / "logs" / f"{name}.log"
                service = launch(config, name, self.ports[name], argv, cwd, log, env)
                self.receipt["services"][name] = service
                self.save()
            if not config.get("admission"):
                self.wait_component(name, origins, config=config)
        if config.get("admission"):
            for name, *_ in versions:
                self.wait_component(name, origins, config=config)
        with self.phase("disponibilidad"):
            self.check_proxy()

    def wait_component(self, name, origins, **budget):
        with self.phase(f"espera_{name}"):
            service = self.receipt["services"][name]
            await_service(service, origins, **budget)
            config = budget.get("config")
            if config and config.get("runtime_qa"):
                service["ejecucion"] = service_execution(service, config)
            self.save()

    def check_proxy(self):
        origins = self.config["origins"]
        port = self.ports["frontend"]
        api = self.receipt["services"]["api"]
        for path, origin in (("/experience/api/health/", origins["central"]), ("/api/health/", origins["menu"])):
            payload, cache = http_json(port, path, origin=origin, timeout=remaining(self.config, 10))
            assert_identity(payload.get("qa"), cache, api)
        org_path = "/experience/api/pos/v1/org"
        for slug, origin in origins["organizations"].items():
            for path, headers in ((org_path, {"X-Waiter-Org": slug}), (f"{org_path}?org={slug}", None)):
                payload, _ = http_json(port, path, origin=origin, headers=headers, timeout=remaining(self.config, 10))
                require(payload.get("organization", {}).get("slug") == slug,
                        "El proxy no resolvió la organización del perfil.")

    def registered_service(self, name):
        service = self.receipt["services"][name]
        runtime = service["runtime"]
        cwd = self.front if name == "frontend" else self.api
        require(runtime.get("component") == name and service["cwd"] == str(cwd)
                and service["port"] == self.ports[name]
                and all(runtime.get(key) == self.config[key] for key in ("sha", "checkout", "mount_id")),
                f"El recibo de {name} acredita otro SHA, arranque o montaje.")
        return service

    def verify_running(self):
        config, container = self.database()
        require(container["State"]["Running"] and self.receipt["services"].keys() == {"api", "frontend"},
                "El recibo tiene servicios incompletos. Conserva el montaje para su diagnóstico.")
        self.check_storage(config["db"]["container_id"])
        with self.phase("verificacion_datos"):
            self.profile(config)
        with self.phase("disponibilidad"):
            for name in ("api", "frontend"):
                service = self.registered_service(name)
                verify_service(service, config["origins"], config)
                if config.get("runtime_qa"):
                    require(service.get("ejecucion") == service_execution(service, config),
                            "El entorno efectivo del servicio cambió desde su acreditación.")
            if (self.config.get("runtime_qa") or {}).get("ordinary"):
                qualified_mysql_image(self.config, self.docker, actual=container["Image"])
            self.check_proxy()
        validate_config(self.config, unassigned_container=True)

    def check_frontend_proof(self):
        seal = private_json(self.directory / ADMISSION_SEAL, missing_ok=True)
        prepared = private_json(self.directory / PREPARATION_RECEIPT, missing_ok=True)
        report = private_json(self.directory / NODE_RECEIPT, missing_ok=True)
        failure = self.directory / PREPARATION_FAILURE
        nominated = self.receipt and self.receipt.get("preparacion_nominada")
        if (seal is None and prepared is None and report is None and not nominated
                and not failure.exists() and not failure.is_symlink()):
            return
        admission = self.admission or {}
        require(seal and prepared and report and report.get("estado") == "listo"
                and report.get("montaje") == self.config["mount_id"] and report.get("sha") == self.config["sha"]
                and all(report.get(key) == admission.get(key) for key in ("reparto", "intento"))
                and all(seal.get(key) and report.get(key) == prepared.get(key) == seal[key]
                        for key in ("reparto", "intento", "sha", "recursos")),
                "La instalación npm exige una nueva comprobación válida con preparar-copia.")

    def wait_frontend(self, frontend):
        if frontend is not None:
            with self.phase("espera_dependencias_frontend"):
                frontend.result()
        self.check_frontend_proof()

    def product_preparation(self):
        from contrato_admision_qa import check_owner, product_seal

        check_owner(self.directory, self.config["owner"])
        require(private_json(self.directory / ADMISSION_SEAL) == product_seal(self.config),
                "La preparación no corresponde al reparto de producto aprobado.")
        remaining(self.config, None)

    def template(self):
        require(self.manifest and self.admission["seed"]["mode"] == "frio",
                "La preparación de una base migrada requiere el manifiesto técnico en frío.")
        self.product_preparation()
        self.check_storage()
        path = self.directory / "base-migrada.json"
        saved = private_json(path, missing_ok=True)
        if self.receipt:
            require(self.receipt.get("solo_plantilla"), "El destino ya pertenece a un intento de uso.")
            config, _ = self.database()
            expected = {key: value for key, value in config.items() if key != "python"}
            profile = private_json(self.directory / MANIFEST, missing_ok=True)
            require(profile and profile.get("state") == "plantilla" and profile.get("config") == expected,
                    "Hay una base migrada parcial. Conserva su recibo para la devolución técnica.")
        else:
            self.ensure_free(self.ports)
            self.check_new_database()
            password = self.credentials()
            self.new_receipt(template=True)
            try:
                with self.phase("preparacion_base_migrada"):
                    config, root_password = self.create_database(password)
                    self.wait_mysql(config["db"]["container_id"])
                    self.check_storage(config["db"]["container_id"])
                    self.grant_restore_database(config, root_password, password)
                    profile = self.profile(config, register=True, template=True)
            except (Exception, KeyboardInterrupt):
                if self.receipt["database"]:
                    self.down()
                raise
        if self.receipt["state"] != "detenido":
            self.down()
        require(self.status() == "detenido", "La base migrada necesita saldo efectivo del destino técnico.")
        directory = Path(self.admission["seed"]["directory"])
        _, actual = private_json(directory / "semilla.json", expected_sha256=profile["seed_sha256"], with_digest=True)
        record = {"manifiesto_sha256": self.manifest["sha256"], "semilla_sha256": actual,
                  "directorio": str(directory), "semilla": profile["seed"],
                  "base": profile["database"], "detenido_utc": self.receipt["stopped_at"]}
        if saved is not None:
            require(saved == record, "El recibo de base migrada cambió durante la custodia.")
            return saved
        publish(path, record, self.directory_fd)
        return record

    def up(self, prepare, *, frontend=None):
        if self.config["profile"] == PRODUCT_PROFILE:
            self.product_preparation()
            require(not self.receipt or not self.receipt.get("solo_plantilla"),
                    "Una base de preparación se reutiliza en una copia de uso distinta.")
        check_service_runtime(self.config)
        self.check_frontend()
        self.check_storage()
        if self.receipt and self.receipt["state"] == "listo":
            self.wait_frontend(frontend)
            self.verify_running()
            self.record_operation = bool(self.admission)
            return "reutilizado"
        deferred = self.receipt is not None
        require(not deferred or self.receipt["state"] == "detenido",
                "La copia tiene una operación parcial. Se conservan los recursos y el corpus.")
        self.ensure_free(("api", "frontend"))
        if frontend is None:
            self.check_frontend_proof()
        require(os.access(self.config["python"], os.X_OK)
                and (frontend is not None or (self.front / "node_modules/.bin/next").is_file()),
                "Faltan las dependencias de Python o Next de la copia.")
        password = self.credentials()
        new_profile = not deferred and self.config["db"]["container_id"] is None
        ordinary = (self.config.get("runtime_qa") or {}).get("ordinary")
        if new_profile:
            if ordinary:
                ordinary_data_budget(self.config, reserve=GRANT_LIMIT)
            if self.admission and self.admission["seed"]["mode"] == "reuso" and not self.admission.get("cold_fallback"):
                from semilla_qa import read_seed
                read_seed(self.config)
            require(prepare, "El perfil aún no existe. Se requiere una preparación explícita.")
            require(not (self.directory / MANIFEST).exists() and not (self.directory / RESOLVED).exists(),
                    "Ya hay archivos de perfil. Se conservan para su diagnóstico.")
            self.check_new_database()
            self.ensure_free(("mysql",))
        elif deferred:
            config, container = self.database()
            require(not container["State"]["Running"], "El MySQL del montaje ya está activo fuera de su recibo.")
            self.ensure_free(("mysql",))
        else:
            config = self.resolve_config(self.config["db"]["container_id"])
            inspect_mysql(config)
            self.check_storage(config["db"]["container_id"])
            with self.phase("verificacion_datos"):
                self.profile(config, external=True)
        for name in ("logs", "media", "mail"):
            private_storage(self.directory / name)
        if deferred:
            self.receipt.update(state="preparando", services={})
            self.save()
        else:
            self.new_receipt()
        if frontend is not None:
            self.receipt["preparacion_nominada"] = True
        self.record_operation = True
        try:
            with self.phase("arranque_mysql"):
                if new_profile:
                    config, root_password = self.create_database(password)
                elif deferred:
                    capture([*self.docker, "start", config["db"]["container_id"]], timeout=remaining(config, 60))
                else:
                    self.register_db(config)
            if new_profile or deferred:
                with self.phase("espera_mysql"):
                    self.wait_mysql(config["db"]["container_id"])
                self.check_storage(config["db"]["container_id"])
                if frontend is not None and frontend.done() and frontend.exception() is not None:
                    self.wait_frontend(frontend)
                with self.phase("preparacion_datos" if new_profile else "verificacion_datos"):
                    if new_profile:
                        if ordinary:
                            ordinary_data_budget(self.config, reserve=GRANT_LIMIT)
                        if config["profile"] in ISOLATED_SCHEMA_PROFILES:
                            self.grant_restore_database(config, root_password, password)
                        else:
                            self.grant_profile_database(config, root_password)
                    self.profile(config, prepare=new_profile, register=new_profile)
            else:
                self.data_config(config, register=True)
            self.wait_frontend(frontend)
            self.services(config, password)
            validate_config(self.config, unassigned_container=True)
        except (Exception, KeyboardInterrupt):
            self.receipt["state"] = "incompleto"
            raise
        self.receipt["state"] = "listo"
        return "creado" if not deferred else "reutilizado"

    def status(self):
        require(self.receipt is not None, "El montaje aún no tiene un recibo operativo.")
        if self.receipt["state"] == "detenido":
            _, container = self.database()
            require(not container["State"]["Running"], "El MySQL del montaje está activo fuera de su recibo.")
            self.ensure_free(self.ports)
            return "detenido"
        require(self.receipt["state"] == "listo", "El montaje está incompleto. Se conserva su último recibo.")
        self.check_frontend()
        self.check_frontend_proof()
        self.verify_running()
        return "listo"

    def qualify(self):
        require(self.qualification, "La copia carece de la configuración explícita de cualificación.")
        require(self.status() == "listo", "La cualificación requiere una copia disponible.")
        return {
            "version": 1, "estado": "pendiente_de_lectura_en_cliente", "copia": self.config["mount_id"],
            "sha": self.config["sha"], "origins": self.config["origins"], "filesystems": self.filesystems,
            "system": self.qualification["system"],
            "engine_digest": hashlib.sha256(self.qualification["engine_id"].encode()).hexdigest(),
            "identity": {name: expected_identity(self.registered_service(name)) for name in ("frontend", "api")},
        }

    def precondition(self):
        require(self.config["profile"] in ISOLATED_SCHEMA_PROFILES, "Se requiere el perfil aislado del caso.")
        qualification = self.qualify()
        data = private_json(self.directory / MANIFEST)
        if self.config["profile"] == PRODUCT_PROFILE:
            from entrega_admision_qa import product_technical
            return product_technical(self, qualification, data)
        if self.config["profile"] == ADMISSION_PROFILE:
            return self.admission_receipt(qualification, data)
        return {"version": 1, "estado": "pendiente_de_lectura_en_cliente", "caso": data["snapshot"]["case"],
                "origen": data["snapshot"]["source"], "dump_sha256": data["snapshot"]["dump_sha256"],
                "manifest_sha256": self.config["snapshot_sha256"],
                "schema": data["schema_version"], "compatibilidad": data["compatibility"],
                "importacion": data["restoration"], "entorno": qualification,
                "escenario": data["inventory"]["retoma"], "efectos": data["inventory"]["business"]}

    def admission_receipt(self, qualification, data):
        phases = {row["phase"]: row for row in self.receipt["last_operation"]}
        verified = phases.get("preparacion_datos") or phases.get("verificacion_datos")
        require(verified is not None, "Falta el hito de datos del arranque del intento.")
        inventory = data["inventory"]
        scenario = inventory["retoma"]
        home = scenario["tables"]["principal"]
        org, site = home["organization"], home["site_id"]
        origins = self.config["origins"]
        return {
            "version": 1, "estado": "pendiente_de_lectura_en_cliente", "caso": "WT-124",
            "admision": {"reparto": self.admission["reparto"], "intento": self.admission["intento"],
                         "copia": self.config["mount_id"], "sha": self.config["sha"]},
            "emisor": self.config["owner"], "entorno": qualification, "puertos": self.ports,
            "cliente_mysql": data.get("mysql_client"),
            "semilla": {"huella": data["seed_sha256"], "modo": self.admission["seed"]["mode"],
                        "origen": data["seed"]["copy"], "esquema": data["schema_version"]},
            "I": self.receipt["admission_started_utc"], "F": verified["finished_at"], "entrega_utc": now(),
            "escenario": {**scenario, "visitas": data["scenario"]["visits"]}, "efectos": inventory["business"],
            "contextos": {
                "mesero": {"actor": scenario["actor_id"], "rol": "waiter", "organizacion": org, "sede": site,
                           "origen": origins["organizations"][org], "turno": scenario["shift"], "permiso": "serve_orders",
                           "usuario": scenario["actor"], "sede_slug": home["site"],
                           "mesa": home["table_id"], "pos_id": scenario["pos_id"], "pedido": scenario["order"]},
                "comensal": {"visita": scenario["principal_visit"], "rol": "comensal", "organizacion": org,
                             "sede": site, "mesa": home["table_id"], "origen": origins["menu"],
                             "sede_slug": home["site"], "mesa_numero": home["number"],
                             "pedido": scenario["order"], "estado": scenario["state"]},
            },
        }

    def down(self):
        require(self.receipt is not None, "El montaje aún no tiene un recibo operativo.")
        owned_database = None
        if self.receipt.get("database"):
            owned_database = self.database()
        else:
            self.check_new_database()
        self.receipt["state"] = "deteniendo"
        self.save()
        self.record_operation = True
        errors = []
        stopped_services = {}
        for name in ("frontend", "api"):
            try:
                with self.phase(f"parada_{name}"):
                    if name in self.receipt["services"]:
                        stopped_services[name] = stop_service(self.registered_service(name))
                    else:
                        self.ensure_free((name,))
            except ProfileError as exc:
                errors.append(str(exc))
        try:
            with self.phase("parada_mysql"):
                if owned_database is not None:
                    config, container = owned_database
                    if container["State"]["Running"]:
                        capture([*self.docker, "stop", "--time", "15", config["db"]["container_id"]],
                                env=self.docker_env, timeout=30)
                    _, stopped = self.database()
                    require(not stopped["State"]["Running"], "El MySQL propio sigue activo.")
                self.ensure_free(("mysql",))
        except ProfileError as exc:
            errors.append(str(exc))
        self.receipt.update(state="incompleto" if errors else "detenido", stopped_at=now(),
                            stop_issues=errors, parada_servicios=stopped_services)
        require(not errors, "Parada incompleta. " + " ".join(errors))
        if client := self.docker_identity():
            self.receipt["cliente_docker_parada"] = client
        return "detenido"


def load_mount_config(path, *, check_runtime=True):
    raw = private_json(path)
    config = validate_config(raw, check_checkout=check_runtime, check_runtime=check_runtime,
                             unassigned_container=True)
    if check_runtime:
        require(urlsplit(config["origins"]["central"]).scheme == "http",
                "El lanzador QA local sólo sirve HTTP. Un origen HTTPS requiere terminación TLS.")
    python = Path(raw.get("python", str(ROOT / "experience/venv/bin/python")))
    require(python.is_absolute() and Path(os.path.abspath(python)) == python,
            "Se requiere una ruta absoluta para el intérprete Python de la copia.")
    # Invocar el venv por su enlace de entrada conserva su instalación aislada.
    return {**config, "python": str(python)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "status", "qualify", "precondition", "down"))
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    try:
        require(not args.prepare or args.action == "up", "Sólo up admite --prepare.")
        config = load_mount_config(args.config, check_runtime=args.action != "down")
        if args.action == "up":
            check_service_runtime(config)
        with locked(Path(config["state_dir"]), write=args.action in ("up", "down")) as fd:
            mount = Mount(config, fd, args.config.absolute(), stopping=args.action == 'down')
            result = mount.execute(args.action, args.prepare)
        receipt = mount.receipt
        if args.action in ("qualify", "precondition"):
            result, receipt = "entorno_verificado" if args.action == "qualify" else "precondicion_tecnica", result
        output = {"result": result, "receipt": receipt, "timings": mount.timings}
        if client := mount.docker_identity():
            output["cliente_docker"] = client
        print(json.dumps(output, ensure_ascii=False))
        return 0
    except DataBudgetFailure as exc:
        print(f"Montaje QA: {exc}", file=sys.stderr)
        print(exc.report(), file=sys.stderr)
        return exc.status
    except ProfileError as exc:
        print(f"Montaje QA: {exc}", file=sys.stderr)
        return 2
    except (Exception, KeyboardInterrupt) as exc:
        print(f"Montaje QA: falló {args.action} ({type(exc).__name__}). Revisa el recibo y los logs privados.",
              file=sys.stderr)
        return 1


def interrupt_mount(_signum, _frame):
    raise InterruptedError("El proceso que coordina la copia agotó su plazo.")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt_mount)
    raise SystemExit(main())
