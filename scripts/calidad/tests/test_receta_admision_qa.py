"""Contratos del arranque y de la entrega privada desde un solo reparto."""
import json
import socket
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from test_lanzador_qa import ROOT, write_private

sys.path.insert(0, str(ROOT / "scripts/calidad"))
import lanzador_qa
import receta_admision_qa as recipe
import recursos_qa
import seed_perfil_qa
from admision_qa import load_resources
from seed_perfil_qa import ProfileError


@pytest.fixture
def recipe_data(tmp_path, monkeypatch):
    root = tmp_path / ".qa-wt124-f01"
    root.mkdir(mode=0o700)
    (root / "owner").write_text("estabilidad", encoding="utf-8")
    ports = {"FE": 14424, "API": 18424, "MySQL": 13424}
    socket = "unix:///run/waiter-wt124-f01/docker.sock"
    base = "qa-f01.waiter.localhost:14424"
    packet = {
        "reparto": "wt124-f01", "intento": "wt124-f01-a01", "copia": "wt124-f01", "sha": "a" * 40,
        "estabilidad": "estabilidad", "qa": "qa-titular", "R": "2026-12-13T22:00:10Z",
        "operational_deadline_utc": "2099-12-13T23:00:00Z",
        "reserva": {"raiz_ext4_propuesta": str(root), "socket_privado": socket, "mysql_privado": 13424,
                    "puertos_propuestos": ports},
        "origenes": {"pos": f"http://wt124-f01-a.{base}", "menu": f"http://menu.{base}", "api": "http://127.0.0.1:18424"},
        "contextos": {"mesero": {"organizacion": "wt124-f01-a"}},
        "semilla": {"perfil": "wt124-admision", "modo": "frio", "directorio": str(root / "semilla")},
    }
    resources = {
        "version": 1, "sha": packet["sha"], "motor": {"system": "wsl2", "socket": socket, "engine_id": "motor-qa"},
        "dependencias": {"python": sys.executable}, "imagen_mysql": "mysql@sha256:" + "b" * 64,
        "preparacion_previa": {"inicio_utc": "2026-12-13T22:00:00Z", "fin_utc": "2026-12-13T22:00:19Z",
                               "fuente": "recibo-bundle"},
    }
    monkeypatch.setattr(recipe, "native_storage", lambda *args: None)
    return root, packet, resources


def test_preparar_solo_lee_recursos_nominados(recipe_data):
    # Falla si basta compartir el SHA del código para sustituir el paquete autorizado.
    root, packet, resources = recipe_data
    path = root / "recursos.json"
    write_private(path, resources)
    digest = recipe.sha_file(path)
    packet["recursos"] = {"ruta": str(path), "sha": packet["sha"], "sha256": digest}
    assert load_resources(packet, None) == (resources, digest)
    assert load_resources(packet, path) == (resources, digest)
    alternate = root / "recursos-distintos.json"
    write_private(alternate, resources)
    with pytest.raises(ProfileError, match="ruta de recursos"):
        load_resources(packet, alternate)
    write_private(path, {**resources, "dependencias": {}})
    with pytest.raises(ProfileError, match="huella del manifiesto"):
        load_resources(packet, path)


def test_genera_configuracion_repetible_desde_un_reparto_y_recursos(recipe_data, monkeypatch):
    # Falla si reabrir el mismo reparto vuelve a emitir las credenciales o cambia el motor, la sede o el puerto.
    root, packet, resources = recipe_data
    stamps = iter(f"2026-12-13T22:01:{second:02}Z" for second in range(5))
    monkeypatch.setattr(recipe, "now", lambda: next(stamps))
    monkeypatch.setattr(recipe, "validate_config", lambda config, **kwargs: config)
    monkeypatch.setattr(recipe, "qualified_interpreter", lambda *args: None)
    monkeypatch.setattr(recipe, "docker_command", lambda config: ["docker"])
    monkeypatch.setattr(recipe, "capture", lambda *args, **kwargs: json.dumps([resources["imagen_mysql"]]))
    path, receipt = recipe.prepare_copy(packet, resources, "e" * 64)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    credentials = Path(cfg["credentials_ref"])
    protected = credentials.read_bytes()
    _, second = recipe.prepare_copy(packet, resources, "e" * 64)
    assert credentials.read_bytes() == protected
    assert cfg["qualification"]["socket"] == packet["reserva"]["socket_privado"]
    assert cfg["db"]["port"] == 13424
    assert cfg["origins"]["organizations"]["wt124-f01-a"] == packet["origenes"]["pos"]
    assert cfg["admission"]["intento"] == packet["intento"]
    assert receipt == second and receipt["paquete_previo"] == resources["preparacion_previa"]
    assert receipt["paquete_antes_de_R_ns"] == 10 * 10 ** 9
    assert receipt["paquete_desde_R_ns"] == 9 * 10 ** 9
    assert json.loads(protected)["db_password"] not in json.dumps(receipt)
    with pytest.raises(ProfileError, match="otros recursos"):
        recipe.prepare_copy(packet, resources, "f" * 64)
    assert credentials.read_bytes() == protected
    assert path == root / "montaje-config.json"


@pytest.mark.parametrize(("present", "changed", "disk_version", "installed_lock_version"), [
    (False, "next", "16.0.0", "16.0.0"),
    (True, "next", "16.0.0", "16.0.0"),
    (True, "next", "16.0.0", "16.1.3"),
    (False, "next", "16.0.0", "16.1.3"),
    (True, "react", "19.2.7", "19.2.8"),
    (False, "react", "19.2.7", "19.2.8"),
    (True, "next/node_modules/helper", "2.2.0", "2.2.1"),
    (False, "desconocido", "1.0.0", None),
    (True, "falta", None, None),
    (True, "win", None, None),
    (False, None, None, None),
    (True, None, None, None),
], ids=("next-cache-antigua", "next-local-antigua", "lock-local-enganoso", "lock-cache-enganoso",
        "react-local-antiguo", "react-cache-antiguo", "transitiva-antigua", "paquete-ajeno",
        "dependencia-obligatoria-faltante", "opcional-incompatible-presente", "cache-vigente", "local-vigente"))
def test_npm_instalado_coincide_con_lock(tmp_path, monkeypatch, present, changed, disk_version, installed_lock_version):
    # Falla si el inventario atestado admite un paquete anterior, ajeno o faltante.
    checkout = tmp_path / "checkout"
    frontend = checkout / "frontend"
    frontend.mkdir(parents=True)
    lock = frontend / "package-lock.json"
    installed = frontend / "node_modules"
    source = installed if present else tmp_path / "cache"
    binary = source / "next/dist/bin/next"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\\n", encoding="utf-8")
    binary.chmod(0o700)
    (source / ".bin").mkdir()
    (source / ".bin/next").symlink_to("../next/dist/bin/next")
    requirements = checkout / "experience/requirements.txt"
    requirements.parent.mkdir()
    requirements.write_text("Django==6.0", encoding="utf-8")

    required = {
        "next": {"version": "16.1.3", "bin": {"next": "dist/bin/next"}},
        "react": {"version": "19.2.8"},
        "next/node_modules/helper": {"version": "2.2.1"},
        "@tipo/alias": {"name": "helper-alias", "version": "2.5.0"},
    }
    linux = {"version": "1.2.0", "optional": True, "os": ["linux"], "cpu": ["x64"], "libc": ["glibc"]}
    windows = {"version": "1.2.0", "optional": True, "os": ["win32"]}
    expected = {**required, "@native/linux": linux, "@native/win": windows}
    entries = {**required, "@native/linux": linux}
    if changed == "falta":
        del entries["react"]
    if changed == "win":
        entries["@native/win"] = windows
    for key, entry in entries.items():
        folder = source / key
        folder.mkdir(parents=True, exist_ok=True)
        name = entry.get("name") or (key if key.startswith("@") else folder.name)
        version = disk_version if changed == key else entry["version"]
        (folder / "package.json").write_text(json.dumps({"name": name, "version": version}), encoding="utf-8")
    if changed == "desconocido":
        extra = source / changed
        extra.mkdir()
        (extra / "package.json").write_text(json.dumps({"name": changed, "version": disk_version}), encoding="utf-8")
    if installed_lock_version is not None:
        entries[changed] = {**entries[changed], "version": installed_lock_version}
    lock.write_text(json.dumps({"packages": {f"node_modules/{key}": entry for key, entry in expected.items()}}),
                    encoding="utf-8")
    installed_lock = source / ".package-lock.json"
    installed_lock.write_text(json.dumps({"packages": {f"node_modules/{key}": entry for key, entry in entries.items()}}),
                              encoding="utf-8")
    python = Path(sys.executable)
    controls = {"python": str(python), "qualification": {"system": "wsl2"}}
    inputs = {"lock_node": recipe.sha_file(lock), "lock_python": recipe.sha_file(requirements),
              "python_sha256": recipe.sha_file(python), "abi_python": sys.implementation.cache_tag,
              "node": "v24.22.2", "node_modules": str(source), "lock_instalado": recipe.sha_file(installed_lock)}
    capture = recipe.capture

    def dependency_command(command, **kwargs):
        if command[0] == "node":
            return json.dumps({"version": inputs["node"], "os": "linux", "cpu": "x64", "libc": "glibc"})
        return capture(command, **kwargs)

    monkeypatch.setattr(recipe, "ROOT", checkout)
    monkeypatch.setattr(recipe, "capture", dependency_command)
    monkeypatch.setattr(recipe, "remaining", lambda _config, timeout: timeout)
    monkeypatch.setattr(recipe, "native_storage", lambda *args: None)
    if changed is None:
        evidence = recipe.qualified_dependencies(controls, inputs)
        assert evidence.keys() == ({"local"} if present else {"origen", "copia"})
        assert all(row["paquetes"] == 5 and row["opcionales_ausentes"] == 1 and row["duracion_ns"] > 0
                   for row in evidence.values())
        assert json.loads((installed / "react/package.json").read_text())["version"] == "19.2.8"
        assert (installed / ".bin/next").resolve() == installed / "next/dist/bin/next"
        assert (installed / "@native/linux/package.json").is_file()
        assert not (installed / "@native/win").exists()
    else:
        with pytest.raises(ProfileError, match="versión|inventario|plataforma|obligatorias"):
            recipe.qualified_dependencies(controls, inputs)
        assert installed.exists() is present
        assert installed_lock.is_file()


@pytest.mark.parametrize(("prepare", "with_admission", "expected"), [
    (True, True, 240),
    (False, True, 120),
    (True, False, 120),
], ids=("frio-admision", "verificacion-admision", "perfil-vigente"))
def test_tope_de_preparacion_del_perfil(recipe_data, monkeypatch, prepare, with_admission, expected):
    # Falla si el plazo propio de WT-124 se corta a 120 s antes de agotarse.
    root, packet, resources = recipe_data
    current = datetime(2026, 12, 13, 22, 0, tzinfo=timezone.utc)
    packet["operational_deadline_utc"] = "2026-12-13T22:04:00Z"

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current

    monkeypatch.setattr(seed_perfil_qa, "datetime", Clock)
    config = recipe.generated_config(packet, resources)
    if not with_admission:
        del config["admission"]
    mount = SimpleNamespace(config=config, admission=config.get("admission"),
                            source=root / "config.json", docker=["docker", resources["motor"]["socket"]])
    receipt = {"config": {key: value for key, value in config.items() if key != "python"}}
    operation = "creado" if prepare else "verificado"

    def profile_command(command, *, timeout, **kwargs):
        assert timeout == expected
        return SimpleNamespace(returncode=0, stdout=json.dumps({"result": operation, "manifest": receipt}))

    monkeypatch.setattr(lanzador_qa.subprocess, "run", profile_command)
    assert lanzador_qa.Mount.profile(mount, config, prepare=prepare, external=True) == receipt
    if with_admission:
        current = datetime(2026, 12, 13, 22, 4, tzinfo=timezone.utc)
        with pytest.raises(ProfileError, match="ventana operativa"):
            lanzador_qa.Mount.profile(mount, config, prepare=prepare, external=True)


@pytest.mark.parametrize("failure", (None, "npm", "datos", "ambos"),
                         ids=("arranque", "fallo-npm", "fallo-datos", "primer-fallo"))
def test_solapa_npm_y_mysql_y_acredita_ambos_antes_de_servir(recipe_data, monkeypatch, failure):
    # Ambos tramos se necesitan para servir y sus fallos conservan una parada propia.
    root, packet, resources = recipe_data
    config = recipe.generated_config(packet, resources)
    config_path = root / "montaje-config.json"
    write_private(config_path, config)
    scope = {"reparto": packet["reparto"], "intento": packet["intento"], "sha": packet["sha"], "recursos": "e" * 64}
    write_private(root / "preparacion-admision.json", scope)
    write_private(root / "preparacion-recibo.json", scope)
    npm_started, data_started, npm_finished = Event(), Event(), Event()
    npm_recorded = Event()
    events = []
    mount_type = lanzador_qa.Mount
    monkeypatch.setattr(recipe, "prepare_copy", lambda *args: (config_path, {}))
    monkeypatch.setattr(recipe, "load_mount_config", lambda _path: config)
    monkeypatch.setattr(lanzador_qa, "docker_command", lambda _config: ["docker"])
    monkeypatch.setattr(lanzador_qa, "validate_config", lambda config, **kwargs: config)
    publish = recipe.publish

    def npm_report(path, content, fd):
        publish(path, content, fd)
        if path.name == "dependencias-node.json" and content["estado"] != "verificando":
            npm_recorded.set()

    monkeypatch.setattr(recipe, "publish", npm_report)
    for method in ("check_frontend", "check_storage", "ensure_free", "check_new_database", "wait_mysql",
                   "grant_restore_database"):
        monkeypatch.setattr(mount_type, method, lambda *args: None)
    monkeypatch.setattr(mount_type, "credentials", lambda self: "credencial-ficticia")
    monkeypatch.setattr(mount_type, "services", lambda *args: events.append("servicios"))

    def mysql_start(self, password):
        assert npm_started.wait(5)
        events.append("mysql")
        return config, "root-ficticio"

    def profile(self, supplied, **kwargs):
        data_started.set()
        assert npm_finished.wait(5)
        events.append("datos")
        if failure in {"datos", "ambos"}:
            assert npm_recorded.wait(5)
            raise ProfileError("fallo de los datos")

    def npm(config, inputs):
        npm_started.set()
        try:
            assert data_started.wait(5)
            if failure in {"npm", "ambos"}:
                raise ProfileError("fallo de npm")
            return {"local": {"paquetes": 745}}
        finally:
            npm_finished.set()

    def stop(self):
        events.append("parada")
        self.receipt["state"] = "detenido"

    monkeypatch.setattr(mount_type, "create_database", mysql_start)
    monkeypatch.setattr(mount_type, "profile", profile)
    monkeypatch.setattr(recipe, "qualified_dependencies", npm)
    monkeypatch.setattr(mount_type, "down", stop)
    if failure is None:
        result = recipe.start_copy(packet, resources, "e" * 64)
        assert events == ["mysql", "datos", "servicios"]
        phases = [row["phase"] for row in result["fases"]]
        assert phases.count("espera_dependencias_frontend") == 1
        npm_receipt = result["preparacion"]["dependencias_node"]
        assert npm_receipt["estado"] == "listo" and npm_receipt["local"]["paquetes"] == 745
    else:
        with pytest.raises(ProfileError, match="fallo"):
            recipe.start_copy(packet, resources, "e" * 64)
        assert events == ["mysql", "datos", "parada"]
        failure_receipt = json.loads((root / "preparacion-fallo.json").read_text(encoding="utf-8"))
        assert failure_receipt["fase"] == ("preparacion_datos" if failure == "datos" else "dependencias_node")
        runtime = json.loads((root / "montaje-qa.json").read_text(encoding="utf-8"))
        assert runtime["state"] == "detenido" and runtime["fallo_arranque"] == failure_receipt


def test_sonda_de_puerto_distingue_autoconexion_de_listener(monkeypatch):
    # Un probe al mismo puerto local puede conectarse consigo mismo sin que exista un listener.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        assert not recursos_qa.listening(port)
        monkeypatch.setattr(recursos_qa.socket, "socket", lambda: probe)
        assert not recursos_qa.port_occupied(port)


def test_parada_acredita_pid_socket_y_puerto_liberado(tmp_path, monkeypatch):
    # El lanzador espera el cierre de un listener acreditado que tarda en responder a SIGTERM.
    monkeypatch.setattr(recursos_qa, "STOP_TIMEOUT", 2)
    child_code = """
import signal
import socket
import time

def stop(signum, frame):
    time.sleep(0.1)
    raise SystemExit(0)

signal.signal(signal.SIGTERM, stop)
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    print(listener.getsockname()[1], flush=True)
    signal.pause()
"""
    with subprocess.Popen([sys.executable, "-c", child_code], cwd=tmp_path, stdout=subprocess.PIPE,
                          text=True, start_new_session=True) as child:
        try:
            port = int(child.stdout.readline())
            registered = {"port": port, "cwd": str(tmp_path), "host_boot": recursos_qa.host_boot(),
                          "runtime": {"component": "api"}, "leader": recursos_qa.process(child.pid)}
            listener, inode = recursos_qa.service_listener(registered)
            registered.update(listener=listener, socket_inode=inode)
            proof = recursos_qa.stop_service(registered)
            assert proof == {"puerto": port, "pid_registrado": child.pid, "socket_inode": inode, "estado": "libre"}
            assert child.wait(timeout=3) == 0
            assert not recursos_qa.port_occupied(port)
        finally:
            if child.poll() is None:
                child.kill()


def test_parada_espera_brevemente_la_liberacion_del_puerto(monkeypatch):
    registered = {"port": 14424, "host_boot": recursos_qa.host_boot(),
                  "runtime": {"component": "api"}, "leader": None}
    probes = iter((True, False))
    monkeypatch.setattr(recursos_qa, "STOP_TIMEOUT", 1)
    monkeypatch.setattr(recursos_qa, "port_occupied", lambda port: next(probes))
    assert recursos_qa.stop_service(registered)["estado"] == "libre"


def test_parada_no_envia_senales_a_un_listener_ajeno(monkeypatch):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as foreign:
        foreign.bind(("127.0.0.1", 0))
        foreign.listen()
        port = foreign.getsockname()[1]
        registered = {"port": port, "host_boot": recursos_qa.host_boot(), "runtime": {"component": "api"}, "leader": None}
        monkeypatch.setattr(recursos_qa, "STOP_TIMEOUT", 0.05)
        monkeypatch.setattr(recursos_qa.signal, "pidfd_send_signal",
                            lambda *args: pytest.fail("Se intentó señalizar un proceso ajeno."))
        with pytest.raises(ProfileError, match=f"puerto {port}.*listener ajeno"):
            recursos_qa.stop_service(registered)
        assert recursos_qa.port_occupied(port)


def test_reintento_npm_fallido_exige_verificacion_antes_de_certificar(recipe_data, monkeypatch):
    # Falla si la comprobación técnica acepta un montaje vivo tras rechazar su npm.
    root, packet, resources = recipe_data
    config = recipe.generated_config(packet, resources)
    source = root / "montaje-config.json"
    write_private(source, config)
    mount_type = lanzador_qa.Mount
    digest = "e" * 64
    scope = {"reparto": packet["reparto"], "intento": packet["intento"], "sha": packet["sha"], "recursos": digest}
    write_private(root / "preparacion-admision.json", scope)
    write_private(root / "preparacion-recibo.json", scope)
    write_private(root / "dependencias-node.json", {**scope, "montaje": packet["copia"], "estado": "listo"})
    write_private(root / "montaje-qa.json", {"version": 1, "config": config, "state": "listo"})
    ledger = root / "registro.json"
    issued = {"entrega": {"L": "2026-12-13T22:04:00Z", "sha": packet["sha"]}}
    write_private(ledger, issued)
    monkeypatch.setattr(recipe, "prepare_copy", lambda *args: (source, {}))
    monkeypatch.setattr(recipe, "load_mount_config", lambda _path: config)
    monkeypatch.setattr(lanzador_qa, "docker_command", lambda _config: ["docker"])
    for method in ("check_frontend", "check_storage", "verify_running"):
        monkeypatch.setattr(mount_type, method, lambda *args: None)

    def status():
        with lanzador_qa.locked(root, write=False) as fd:
            return mount_type(config, fd, source).status()

    def incompatible(config, inputs):
        raise ProfileError("npm incompatible")

    monkeypatch.setattr(recipe, "qualified_dependencies", incompatible)
    with pytest.raises(ProfileError, match="npm incompatible"):
        recipe.start_copy(packet, resources, digest)
    with pytest.raises(ProfileError, match="nueva comprobación"):
        status()
    with lanzador_qa.locked(root, write=True) as fd:
        with pytest.raises(ProfileError, match="nueva comprobación"):
            mount_type(config, fd, source).execute("up", False)
    failure = json.loads((root / "preparacion-fallo.json").read_text(encoding="utf-8"))
    assert failure["fase"] == "dependencias_node" and failure["parada"] == "servicios_en_custodia"
    monkeypatch.setattr(recipe, "qualified_dependencies", lambda *args: {"local": {"paquetes": 745}})
    assert recipe.start_copy(packet, resources, digest)["resultado"] == "reutilizado"
    assert status() == "listo"
    assert json.loads(ledger.read_text(encoding="utf-8")) == issued
    assert json.loads((root / "preparacion-fallo.json").read_text(encoding="utf-8")) == failure


@pytest.mark.parametrize("partial", ("dependencias-node.json", "preparacion-recibo.json",
                                     "preparacion-fallo.json", "marca-del-montaje"))
def test_no_adopta_una_copia_con_evidencia_de_preparacion_parcial(recipe_data, monkeypatch, partial):
    root, packet, resources = recipe_data
    config = recipe.generated_config(packet, resources)
    source = root / "config.json"
    write_private(source, config)
    path = root / "montaje-qa.json"
    receipt = {"version": 1, "config": config, "state": "listo"}
    write_private(path, receipt)
    monkeypatch.setattr(lanzador_qa, "docker_command", lambda _config: ["docker"])
    monkeypatch.setattr(lanzador_qa.Mount, "check_frontend", lambda self: None)
    monkeypatch.setattr(lanzador_qa.Mount, "verify_running", lambda self: None)
    with lanzador_qa.locked(root, write=True) as fd:
        assert lanzador_qa.Mount(config, fd, source).status() == "listo"
    if partial == "marca-del-montaje":
        write_private(path, {**receipt, "preparacion_nominada": True})
    else:
        write_private(root / partial, {"estado": "incompleto"})
    with lanzador_qa.locked(root, write=False) as fd:
        with pytest.raises(ProfileError, match="nueva comprobación"):
            lanzador_qa.Mount(config, fd, source).status()


def test_migraciones_de_django_preservan_recibo_json(tmp_path):
    # Falla si post_migrate mezcla mensajes directos con el protocolo JSON del lanzador.
    django_probe = """
import json
import sys
import django
from django.conf import settings
from semilla_qa import migrate_cold

settings.configure(
    SECRET_KEY="qa-in-memory",
    INSTALLED_APPS=["django.contrib.contenttypes", "django.contrib.auth"],
    DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
)
django.setup()
migrate_cold({"state_dir": sys.argv[1]})
print(json.dumps({"result": "creado"}))
"""
    execution = subprocess.run([sys.executable, "-c", django_probe, str(tmp_path)], cwd=ROOT / "scripts/calidad",
                               capture_output=True, text=True, check=True, timeout=15)
    assert json.loads(execution.stdout) == {"result": "creado"}
    trace = (tmp_path / "migraciones-qa.log").read_text(encoding="utf-8")
    assert "Adding permission" in trace and "Adding content type" in trace and "fin de migraciones" in trace


def test_rechaza_una_reserva_con_puerto_ajeno(recipe_data):
    # Falla si el lanzador toma un puerto distinto del que autorizó el reparto.
    _, packet, resources = recipe_data
    packet["reserva"]["puertos_propuestos"]["API"] = 18425
    with pytest.raises(ProfileError, match="puertos, orígenes o motor"):
        recipe.generated_config(packet, resources)


def test_entrega_accesos_privados_y_recibo_saneado_en_la_misma_copia(recipe_data, monkeypatch):
    # Falla si QA recibe credenciales ajenas a su actor o falta la carta normal del QR exacto.
    root, packet, resources = recipe_data
    cfg = recipe.generated_config(packet, resources)
    config_path = root / "montaje-config.json"
    write_private(config_path, cfg)
    write_private(Path(cfg["credentials_ref"]), {"db_password": "mysql-privado", "accounts": {"mesero": "qa-mesero"}})
    fake = root / "retoma-accesos.json"
    identity = {"frontend": {"boot_id": "fe"}, "api": {"boot_id": "api"}}
    roles = ("principal", "otra_mesa", "otra_sede", "otra_organizacion")
    entries = {key: {"qr": f"qr-{key}", "visit": f"visit-{key}", "cookie": "cookie-privada"} for key in roles}
    write_private(fake, {"identity": identity, "expires_at": 4_000_000_000, "entries": entries})
    technical = {"admision": {"copia": packet["copia"], "sha": packet["sha"], "intento": packet["intento"]},
                 "entorno": {"identity": identity},
                 "contextos": {"mesero": {"origen": packet["origenes"]["pos"]}},
                 "escenario": {"actor": "mesero", "order": "pedido-pendiente",
                               "tables": {key: {"organization": "wt124-f01-a", "site": "sede-uno", "table_id": i}
                                          for i, key in enumerate(roles, start=1)}}}

    @contextmanager
    def fake_lock(*args, **kwargs):
        yield None

    class FakeMount:
        def __init__(self, *args):
            pass

        def precondition(self):
            return technical

    monkeypatch.setattr(recipe, "load_mount_config", lambda _path: cfg)
    monkeypatch.setattr(recipe, "locked", fake_lock)
    monkeypatch.setattr(recipe, "Mount", FakeMount)
    monkeypatch.setattr(recipe, "capture", lambda *args, **kwargs: json.dumps({"archivo": str(fake)}))
    output = recipe.access_handoff(packet, config_path)
    content = Path(output["paquete_privado"]).read_text(encoding="utf-8")
    handoff = json.loads(content)
    assert handoff["titular"] == packet["qa"]
    assert handoff["mesero"]["login"] == cfg["origins"]["central"] + "/login"
    assert handoff["comensal"]["entrada"].endswith("/t/qr-principal/carta")
    assert handoff["comensal"]["estado"].endswith("/estado/pedido-pendiente")
    assert set(handoff["testigos"]) == set(roles) - {"principal"}
    assert json.loads(Path(handoff["mesero"]["referencia_privada"]).read_text(encoding="utf-8"))["password"] == "qa-mesero"
    assert all(value not in content for value in ("mysql-privado", "qa-mesero", "cookie-privada"))
    assert output["sha256_recibo_tecnico"] == recipe.sha_file(Path(output["recibo_tecnico"]))
