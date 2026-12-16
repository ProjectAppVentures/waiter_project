"""Contrato previo al montaje y certificación de los nuevos casos de producto."""

import hashlib
import json
import os
import shlex
import socket
import subprocess
import sys
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

from test_lanzador_qa import ROOT, write_private

sys.path.insert(0, str(ROOT / "scripts/calidad"))
import admision_qa as admission
import contrato_admision_qa as contract
import entorno_qa as runtime_environment
import lanzador_qa as launcher
import receta_admision_qa as recipe
import seed_perfil_qa as seed
from contrato_admision_qa import CASES, case_contexts, copy_prefix, digest, windows_route
from devolucion_admision_qa import WINDOWS_UNITS, measurement_id
from entrega_admision_qa import OBSERVED_FIELDS
from seed_perfil_qa import PRODUCT_PROFILE, ProfileError, validate_config

SHA = "a" * 40
RESOURCES_SHA = "b" * 64


def origin_map(namespace, port, api):
    central = f"qa-test.waiter.localhost:{port}"
    return {"central": "http://" + central, "api": f"http://127.0.0.1:{api}",
            "platform": "http://platform." + central, "menu": "http://menu." + central,
            "organizations": {f"{namespace}-{key}": f"http://{namespace}-{key}.{central}" for key in ("a", "b")}}


def product_packet(path, case, *, sha=SHA, mode="frio", engine=None, port=14379, api=18379, mysql=13379):
    state = Path(path)
    namespace = f"qa{case[3:6]}"
    origins = origin_map(namespace, port, api)
    clock = datetime.now(timezone.utc)
    resources = {
        "version": 1, "sha": sha, "motor": engine or {
            "system": "wsl2" if "wsl2" in os.uname().release.lower() else "linux-ci",
            "socket": "unix:///var/run/docker.sock", "engine_id": "engine-QA"},
        "imagen_mysql": "mysql@sha256:" + "e" * 64,
        "dependencias": {"python": sys.executable},
        "preparacion_previa": {"inicio_utc": (clock - timedelta(seconds=2)).isoformat(),
                              "fin_utc": (clock - timedelta(seconds=1)).isoformat(), "fuente": "prueba"},
    }
    packet = {
        "version": 2, "caso": case, "sha": sha, "namespace": namespace, "reparto": "turno-wt127",
        "intento": state.name.removeprefix(".qa-"), "copia": state.name.removeprefix(".qa-"),
        "R": clock.isoformat(), "operational_deadline_utc": (clock + timedelta(minutes=25)).isoformat(),
        "fuente": "fixture", "qa": "QA-CI", "estabilidad": "CI", "pr": "WT-127-ci", "modalidad": mode,
        "guion": "Caso sintético", "criterio": "Compatibilidad previa", "dependencias": "copias aisladas",
        "primer_acto": "cotejo", "devolucion": "recibo de parada propia", "reloj_comparable": True,
        "recursos": {"ruta": str(state.parent / "recursos.json"), "sha": sha, "sha256": RESOURCES_SHA},
        "semilla": {"perfil": PRODUCT_PROFILE, "modo": mode, "directorio": str(state / "semilla")},
        "origenes": origins, "windows": windows_route(origins), "contextos": case_contexts(case, namespace, origins),
        "datos": deepcopy(CASES[case]),
        "reserva": {"raiz_ext4_propuesta": str(state), "socket_privado": resources["motor"]["socket"],
                    "mysql_privado": mysql, "puertos_propuestos": {"FE": port, "API": api, "MySQL": mysql}},
    }
    return packet, resources


@pytest.fixture
def state_root(tmp_path, monkeypatch):
    monkeypatch.setattr(contract, "WINDOWS_QA_ROOT", tmp_path)
    # Los casos de contrato usan un motor ficticio. test_entorno_qa comprueba el ejecutable del entorno.
    monkeypatch.setattr(recipe, "docker_preflight", lambda _config: {})
    return tmp_path


@pytest.mark.parametrize("fault", ("ninguno", "motor", "volumen"))
def test_devolver_producto_windows_sin_bibliotecas(state_root, monkeypatch, capsys, fault):
    # Falla si devolver v2 usa el runtime de la aplicación o detiene un motor o volumen ajeno.
    state = state_root / ".qa-wt022-c01-parada"
    state.mkdir(mode=0o700)
    socket_path = state_root / "motor.sock"
    engine = {"system": "wsl2", "socket": f"unix://{socket_path}", "engine_id": "motor-propio"}
    packet, resources = product_packet(state, "WT-022-C01", engine=engine)
    (state / "owner").write_text(packet["estabilidad"], encoding="utf-8")
    library = state / "bibliotecas"
    library.mkdir(mode=0o700)
    plugin = library / "caching_sha2_password.so"
    plugin.write_bytes(b"plugin de la prueba de devolucion")
    resources["dependencias"].update(node="v24.20.0", node_path=sys.executable, library_dirs=[str(library)])
    monkeypatch.setattr(recipe, "native_storage", lambda *_: None)
    config = recipe.generated_config(packet, resources, RESOURCES_SHA)
    config["mysql_client"] = {"plugin": str(plugin), "sha256": hashlib.sha256(plugin.read_bytes()).hexdigest()}
    config_path = state / "montaje-config.json"
    write_private(config_path, config)
    release_path = state / "reparto.json"
    write_private(release_path, packet)
    write_private(state / launcher.ADMISSION_SEAL, contract.product_seal(config))
    plugin.unlink()
    library.rmdir()

    manifest = config["admission"]["manifest"]
    ports = manifest["puertos"]
    copy = config["mount_id"]
    volume = {"Name": config["db"]["volume"], "Driver": "local", "CreatedAt": packet["R"],
              "Labels": {seed.MOUNT_LABEL: copy}, "Mountpoint": str(state / "volumen")}
    image = "sha256:" + "d" * 64
    container = {
        "Id": "c" * 64, "Image": image, "State": {"Running": True}, "Config": {"Labels": {seed.MOUNT_LABEL: copy}},
        "HostConfig": {"RestartPolicy": {"Name": "no"}},
        "Mounts": [{"Destination": "/var/lib/mysql", "Type": "volume", "Name": volume["Name"],
                    "Source": volume["Mountpoint"], "RW": True}],
        "NetworkSettings": {"Ports": {"3306/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(ports["mysql"])}]}},
    }
    db = {"container_id": container["Id"], "volume": volume["Name"], "volume_created_at": volume["CreatedAt"]}
    mount_path = state / launcher.RECEIPT
    mount = {"version": 1, "state": "listo", "config": config, "database": db, "services": {}, "ports": ports}
    write_private(mount_path, mount)
    if fault == "volumen":
        volume["CreatedAt"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()

    key = admission.binding(packet)
    recorded = admission.ledger(state / "registro.json", packet, packet["R"])
    contexts = {name: {"sesion_navegador": f"sesion-{name}"} for name in packet["contextos"]}
    delivery = {**key, "L": packet["R"], "contextos_cargados": contexts}
    log = state / "registro.json"
    write_private(log, {**recorded, "entrega": delivery})
    usage = state / "fin-de-uso.json"
    write_private(usage, {
        "version": 1, "estado": "fin_de_uso", "admision": key, "R": packet["R"], "utc": packet["R"], "qa": packet["qa"],
        "manifiesto_sha256": manifest["sha256"], "entrega_sha256": digest(delivery),
        "punto_seguro": "Contextos cerrados en la prueba.", "efectos": {"estado": "conciliados", "evidencia_sha256": "3" * 64},
        "contextos": {name: {**details, "cerrado": True, "utc": packet["R"], "evidencia_sha256": "4" * 64}
                      for name, details in contexts.items()},
    })
    measured = state / "medicion.json"
    write_private(measured, {"admision": key, "estabilidad": packet["estabilidad"], "utc": packet["R"],
                             "medicion_previa_id": measurement_id(packet), "evidencia_sha256": "5" * 64})

    stop_bin = state_root / "parada"
    stop_bin.mkdir()
    docker = stop_bin / "docker"
    docker.touch(mode=0o700)
    monkeypatch.setitem(runtime_environment.STOP_ENVIRONMENT, "PATH", str(stop_bin))
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(launcher, "port_occupied", lambda _: False)
    calls = []

    def docker_capture(command, *, env, timeout=15):
        assert command[0] == str(docker)
        assert env == {"PATH": str(stop_bin)}
        if command[1:] == ["--version"]:
            return "Docker version 29.0.0, build parada"
        assert command[1:3] == ["--host", engine["socket"]]
        action = command[3:]
        calls.append(action[0])
        if action == ["info", "--format", "{{.ID}}"]:
            return "motor-ajeno" if fault == "motor" else engine["engine_id"]
        if action == ["inspect", "--type", "container", container["Id"]]:
            return json.dumps([container])
        if action == ["volume", "inspect", volume["Name"]]:
            return json.dumps([volume])
        if action == ["image", "inspect", image]:
            return json.dumps([{"Id": image, "RepoDigests": [resources["imagen_mysql"]]}])
        if action == ["stop", "--time", "15", container["Id"]]:
            assert json.loads(mount_path.read_text())["state"] == "deteniendo"
            container["State"]["Running"] = False
            return container["Id"]
        pytest.fail(f"Comando Docker inesperado: {action}")

    monkeypatch.setattr(seed, "capture", docker_capture)
    monkeypatch.setattr(launcher, "capture", docker_capture)
    args = ["admision_qa.py", "devolver", "--reparto", str(release_path), "--registro", str(log),
            "--config", str(config_path), "--recibo", str(usage), "--medicion-previa", str(measured)]
    monkeypatch.setattr(sys, "argv", args)
    with socket.socket(socket.AF_UNIX) as endpoint:
        endpoint.bind(str(socket_path))
        status = admission.main()
    socket_path.unlink()
    result = capsys.readouterr()
    if fault == "motor":
        assert status == 2 and not result.out and "motor Docker ajeno" in result.err
        assert calls == ["info"]
        receipt = {"estado": "rechazado", "diagnostico": result.err.strip()}
    elif fault == "volumen":
        assert status == 0
        receipt = json.loads(result.out)
        assert receipt["estado"] == "pendiente" and "volumen" in receipt["detalle"]
        assert "stop" not in calls and "parada" not in receipt
    else:
        assert status == 0 and not result.err
        stage = json.loads(result.out)["parada"]
        assert stage["volumen"] == db and calls.count("stop") == 1
        assert stage["cliente_docker"] == {"ruta": str(docker), "version": "Docker version 29.0.0, build parada",
                                          "socket": engine["socket"], "engine_id": engine["engine_id"]}
        assert json.loads(mount_path.read_text())["cliente_docker_parada"] == stage["cliente_docker"]
        checked = datetime.now(timezone.utc).isoformat()
        balance = state / "saldo-windows.json"
        write_private(balance, {
            "admision": key, "estabilidad": packet["estabilidad"], "manifiesto_sha256": manifest["sha256"],
            "utc": checked, "wsl_utc": checked, "windows_utc": checked, "puertos": ports,
            "listeners_windows": [], "listeners_wsl": [], "cgroup_populated": False, "docker_socket_present": False,
            "evidencia_sha256": "6" * 64,
            "puente": {"estado": "detenido", "copia": copy, "sha": config["sha"], "manifiesto_sha256": manifest["sha256"],
                       "puertos": [ports["frontend"], ports["api"]], "utc": checked},
            "unidades": {unit: {"Id": f"waiter-{copy}-{unit}.service", "ActiveState": "inactive", "MainPID": "0"}
                         for unit in WINDOWS_UNITS},
        })
        monkeypatch.setattr(sys, "argv", [*args, "--saldo", str(balance)])
        assert admission.main() == 0
        receipt = json.loads(capsys.readouterr().out)
        assert receipt["estado"] == "devuelto" and receipt["liberable"] is True
        assert receipt["devolucion"]["cliente_docker"] == stage["cliente_docker"]
        assert receipt["devolucion"]["volumen"] == db
        assert calls.count("stop") == 1
    if fault != "ninguno":
        assert json.loads(mount_path.read_text()) == mount
    if directory := os.getenv("WAITER_QA_PROOF_DIR"):
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        write_private(target / f"wt-127-motor-devolucion-v2-{fault}.json",
                      {"sha": os.getenv("WAITER_QA_PROOF_SHA"), "recibo": receipt, "docker": calls,
                       "bibliotecas_disponibles": library.exists(), "estado_montaje_original": fault != "ninguno"})


@pytest.mark.parametrize("case", ("WT-022-C01", "WT-084-C01"))
def test_el_cotejo_de_producto_no_crea_la_copia(state_root, monkeypatch, case):
    # Falla si validar materializa la copia o acepta un directorio ajeno al caso.
    state = state_root / f".qa-{copy_prefix(case)}-a01"
    packet, resources = product_packet(state, case)
    monkeypatch.setattr(recipe, "validate_config", lambda config, **kwargs: validate_config(
        config, check_checkout=False, **kwargs))
    config = recipe.preflight_config(packet, resources, RESOURCES_SHA)
    assert config["admission"]["reparto_sha256"] == digest(packet)
    assert config["admission"]["windows"] == packet["windows"]
    assert config["admission"]["contextos"] == packet["contextos"]
    assert config["profile"] == PRODUCT_PROFILE
    manifest = config["admission"]["manifest"]
    assert manifest == recipe.preflight_config(packet, resources, RESOURCES_SHA)["admission"]["manifest"]
    assert manifest["R"] == packet["R"] and manifest["qa"] == packet["qa"]
    assert manifest["selectores"]["verificador_imagen"]["imagen"] == resources["imagen_mysql"]
    assert manifest["selectores"]["puente_windows"]["puertos"] == packet["windows"]["puertos"]
    assert manifest["logs"]["api"] == str(state / "logs" / "api.log")
    assert contract.product_seal(config)["manifiesto_sha256"] == manifest["sha256"]
    assert contract.validate_product_state(str(state), packet["copia"], "wsl2") == state
    assert not state.exists()


@pytest.mark.parametrize("mismatch", ("caso", "actor", "puerto", "estado", "sha", "origen", "huella"))
def test_corte_temprano_antes_de_recursos_y_accesos(state_root, monkeypatch, mismatch):
    # Falla si una incompatibilidad alcanza la preparación protegida o crea recursos.
    state = state_root / ".qa-wt022-c01-a01"
    packet, resources = product_packet(state, "WT-022-C01")
    inputs = {
        "caso": (packet, "caso", "WT-005-C02"),
        "actor": (packet["contextos"]["cajero"], "rol", "owner"),
        "puerto": (packet["windows"]["puertos"], "api", 18380),
        "estado": (packet["datos"], "caja", "cerrada"),
        "sha": (resources, "sha", "c" * 40),
        "origen": (packet["contextos"]["cajero"], "origen", packet["origenes"]["platform"]),
        "huella": (packet["recursos"], "sha256", "c" * 64),
    }
    row, key, value = inputs[mismatch]
    row[key] = value
    inspect = Mock(side_effect=AssertionError("La validación intentó usar Docker."))
    publish = Mock(side_effect=AssertionError("La validación escribió en la copia."))
    monkeypatch.setattr(recipe, "capture", inspect)
    monkeypatch.setattr(recipe, "publish", publish)
    with pytest.raises(ProfileError):
        recipe.prepare_copy(packet, resources, RESOURCES_SHA)
    inspect.assert_not_called()
    publish.assert_not_called()
    assert not state.exists()


@pytest.mark.parametrize("action", ("validar", "preparar-copia", "preparar-base"))
def test_reloj_ausente_detiene_reparto_antes_del_registro_y_del_montaje(state_root, capsys, monkeypatch, action):
    # Falla si un reparto sin reloj alcanza el registro I, la lectura de recursos o el montaje.
    state = state_root / ".qa-wt022-c01-a01"
    packet, _ = product_packet(state, "WT-022-C01")
    packet.pop("reloj_comparable")
    request, log = state_root / "reparto.json", state_root / "reloj.json"
    write_private(request, packet)
    args = [sys.argv[0], action, "--reparto", str(request)]
    if action != "validar":
        args.extend(("--registro", str(log)))
    monkeypatch.setattr(sys, "argv", args)

    assert admission.main() == 2
    result = capsys.readouterr()
    assert "reloj_comparable" in result.err and not result.out
    assert not log.exists() and not state.exists()


def test_recuperacion_del_reloj_conserva_r_e_i_del_intento_original(state_root, monkeypatch):
    # Falla si recuperar tras la falta de reloj admite sustituir R o pierde el I de la copia anterior.
    previous_state = state_root / ".qa-wt022-c01-a01"
    previous, resources = product_packet(previous_state, "WT-022-C01")
    release = datetime.now(timezone.utc) - timedelta(minutes=1)
    first_start = (release + timedelta(seconds=1)).isoformat()
    failed_at = (release + timedelta(seconds=8)).isoformat()
    previous.update(R=release.isoformat(), operational_deadline_utc=failed_at)
    previous.pop("reloj_comparable")
    log = state_root / "reloj.json"
    admission.record_event(log, previous, "I", first_start, "arranque histórico")
    admission.record_event(log, previous, "fallo", failed_at, "reloj ausente")
    expired = {**previous, "reloj_comparable": True}
    with pytest.raises(ProfileError, match="ventana"):
        recipe.preflight_config(expired, resources, RESOURCES_SHA)

    new_state = state_root / ".qa-wt022-c01-a02"
    resumed, resources = product_packet(new_state, "WT-022-C01")
    resumed["reintento_de"] = previous["intento"]
    when = admission.now()
    with pytest.raises(ProfileError, match="original|mismo reparto"):
        admission.record_event(log, resumed, "reintento", when, "cotejo del reloj")
    resumed["R"] = previous["R"]
    monkeypatch.setattr(recipe, "validate_config", lambda config, **kwargs: validate_config(
        config, check_checkout=False, **kwargs))
    plan = recipe.preflight_config(resumed, resources, RESOURCES_SHA)
    admission.record_event(log, resumed, "reintento", when, "cotejo del reloj")
    admission.record_event(log, resumed, "I", when, "retoma")
    history = admission.ledger(log, resumed, when)
    assert plan["admission"]["manifest"]["R"] == history["R"] == previous["R"]
    assert [(row["intento"], row["hecho_utc"]) for row in history["eventos"] if row["evento"] == "I"] == [
        (previous["intento"], first_start), (resumed["intento"], when),
    ]
    assert not new_state.exists()


@pytest.mark.parametrize("helper", ("verificador_imagen", "puente_windows", "lanzador"))
def test_un_auxiliar_de_otra_copia_se_rechaza_en_ambas_entradas(state_root, monkeypatch, helper):
    # Falla si un auxiliar cruza el ID anterior con recursos nominalmente válidos.
    state = state_root / ".qa-wt022-c01-a01"
    packet, resources = product_packet(state, "WT-022-C01")
    monkeypatch.setattr(recipe, "validate_config", lambda config, **kwargs: validate_config(
        config, check_checkout=False, **kwargs))
    config = recipe.preflight_config(packet, resources, RESOURCES_SHA)
    selector = config["admission"]["manifest"]["selectores"][helper]
    resources["selectores"] = {helper: {**selector, "copia": "wt022-c01-anterior"}}
    for validate in (recipe.preflight_config, recipe.prepare_copy):
        with pytest.raises(ProfileError, match="selector auxiliar"):
            validate(packet, resources, RESOURCES_SHA)
    assert not state.exists()


def test_el_manifiesto_debe_coincidir_con_la_configuracion_efectiva(state_root, monkeypatch):
    # Falla si se monta con una huella recalculada sobre selectores ajenos.
    state = state_root / ".qa-wt022-c01-a01"
    packet, resources = product_packet(state, "WT-022-C01")
    monkeypatch.setattr(recipe, "validate_config", lambda config, **kwargs: validate_config(
        config, check_checkout=False, **kwargs))
    config = recipe.preflight_config(packet, resources, RESOURCES_SHA)
    manifest = config["admission"]["manifest"]
    manifest["puertos"]["mysql"] += 1
    manifest["sha256"] = digest({key: value for key, value in manifest.items() if key != "sha256"})
    with pytest.raises(ProfileError, match="selectores efectivos"):
        validate_config(config, check_checkout=False, unassigned_container=True)


@pytest.mark.parametrize("action", ("preflight_config", "prepare_copy"))
def test_entorno_nominado_incompleto_detiene_ambas_entradas_de_producto(state_root, monkeypatch, action):
    # Falla si el lector previo o la preparación admiten Node ausente y crean recursos del caso.
    state = state_root / ".qa-wt022-c01-a01"
    packet, resources = product_packet(state, "WT-022-C01")
    resources["dependencias"].update(node="v24.20.0", node_path=str(state_root / "node-ausente"))
    monkeypatch.setattr(recipe, "docker_command", Mock(side_effect=AssertionError("Se invocó Docker.")))
    with pytest.raises(ProfileError, match="Node cualificado"):
        getattr(recipe, action)(packet, resources, RESOURCES_SHA)
    assert not state.exists()


def test_un_puerto_ocupado_detiene_la_preparacion_de_producto(state_root, monkeypatch):
    # Falla si se escriben credenciales o se reclama el volumen al encontrar un listener ajeno.
    state = state_root / ".qa-wt022-c01-a01"
    state.mkdir(mode=0o700)
    packet, resources = product_packet(state, "WT-022-C01")
    (state / "owner").write_text(packet["estabilidad"], encoding="utf-8")
    monkeypatch.setattr(recipe, "validate_config", lambda config, **kwargs: validate_config(
        config, check_checkout=False, **kwargs))
    monkeypatch.setattr(recipe, "docker_command", lambda config: ["docker"])
    monkeypatch.setattr(recipe, "port_occupied", lambda port: port == packet["reserva"]["mysql_privado"])
    publish = Mock(side_effect=AssertionError("Se intentó publicar la preparación."))
    monkeypatch.setattr(recipe, "publish", publish)
    with pytest.raises(ProfileError, match="listener"):
        recipe.prepare_copy(packet, resources, RESOURCES_SHA)
    publish.assert_not_called()


def test_reuso_verifica_la_huella_del_volcado_antes_de_montar(state_root, monkeypatch):
    # Falla si preparar-copia acepta el manifiesto y omite comprobar el volcado antes de Docker.
    state = state_root / ".qa-wt022-c01-a02"
    previous = state_root / ".qa-wt022-c01-a01" / "semilla"
    previous.mkdir(parents=True, mode=0o700)
    packet, resources = product_packet(state, "WT-022-C01", mode="reuso")
    write_private(previous / "semilla.json", {"fixture": True})
    packet["semilla"].update(directorio=str(previous), manifest_sha256=hashlib.sha256(
        (previous / "semilla.json").read_bytes()).hexdigest())
    dump = previous / "snapshot.sql"
    dump.touch(mode=0o600)
    dump.write_text("-- plantilla alterada", encoding="utf-8")
    monkeypatch.setattr(recipe, "validate_config", lambda config, **kwargs: validate_config(
        config, check_checkout=False, **kwargs))
    monkeypatch.setattr("semilla_qa.read_seed", lambda config: {"dump_sha256": "e" * 64})
    with pytest.raises(ProfileError, match="huella"):
        recipe.prepare_copy(packet, resources, RESOURCES_SHA)
    assert not state.exists()


def test_recupera_en_frio_solo_con_alternativa_nominada(state_root, monkeypatch):
    # Falla si el reúso ausente monta sin alternativa o sustituye el R y la receta de otro caso.
    state = state_root / ".qa-wt022-c01-a02"
    source = state_root / ".qa-wt022-c01-a01" / "semilla"
    packet, resources = product_packet(state, "WT-022-C01", mode="reuso")
    packet["semilla"].update(directorio=str(source), manifest_sha256="e" * 64)
    monkeypatch.setattr(recipe, "validate_config", lambda config, **kwargs: validate_config(
        config, check_checkout=False, **kwargs))
    with pytest.raises(FileNotFoundError):
        recipe.preflight_config(packet, resources, RESOURCES_SHA)
    packet["semilla"]["alternativa_frio"] = True
    config = recipe.preflight_config(packet, resources, RESOURCES_SHA)
    assert config["admission"]["cold_fallback"] is True
    assert config["admission"]["manifest"]["R"] == packet["R"]
    assert config["admission"]["seed"]["directory"] == str(source)
    assert not state.exists() and not source.exists()


def observed_receipts(tmp_path):
    packet, _ = product_packet(tmp_path / ".qa-wt084-c01-a01", "WT-084-C01")
    start = datetime.fromisoformat(packet["R"])

    def at(seconds):
        return (start + timedelta(seconds=seconds)).isoformat()

    binding = admission.binding(packet)
    identity = {part: {"component": part, "mount_id": packet["copia"], "sha": packet["sha"],
                       "boot_id": "boot-" + part, "checkout_digest": "tree-fixture"} for part in ("api", "frontend")}
    contexts = {key: {**fields, "actor_id": i + 1, "org_id": "org-test", "sede_testigo_id": 2,
                      "inventario": True, "inventario_origen": "plan", "excepcion_a2": False,
                      "excepcion_a2_modulo": "reservas"}
                for i, (key, fields) in enumerate(packet["contextos"].items())}
    technical = {"version": 2, "admision": binding, "emisor": packet["estabilidad"], "reparto_sha256": digest(packet),
                 "contextos": contexts, "estado": "pendiente_de_lectura_en_cliente",
                 "windows": packet["windows"], "efectos": {"pagos": 0}, "semilla": {},
                 "entorno": {"copia": packet["copia"], "sha": packet["sha"], "identity": identity, "system": "linux-ci"},
                 "I": at(1), "F": at(2), "entrega_utc": at(3), "vence_utc": at(35),
                 "perfil": {"phase": "preparacion_datos", "started_at": at(1), "finished_at": at(2)}, "fases": []}
    browser = {"version": 2, "admision": binding, "titular": packet["qa"], "navegador": "chromium-ci",
               "reparto_sha256": digest(packet), "fuente": "cargas de prueba", "contextos": {}}
    for i, (name, row) in enumerate(contexts.items()):
        browser["contextos"][name] = {"contexto": {field: row[field] for field in OBSERVED_FIELDS[name]},
                                      "identity": deepcopy(identity), "sesion_navegador": f"ventana-{i}",
                                      "solicitud_utc": at(4 + i), "primera_respuesta_utc": at(5 + i),
                                      "carga_utc": at(6 + i), "fuente": "captura saneada"}
    return packet, technical, browser, at


@pytest.mark.parametrize("mismatch", (
    "parcial", "actor", "arranque", "contexto", "vencido", "peticion", "segundo_factor", "modulo_local",
))
def test_no_certificar_una_entrega_de_producto_incompatible(tmp_path, mismatch):
    # Falla si un contexto ausente, cruzado, vencido o anterior al arranque habilita L.
    packet, technical, browser, at = observed_receipts(tmp_path)
    rows = browser["contextos"]
    if mismatch == "parcial":
        rows.pop("administra")
    elif mismatch == "actor":
        rows["administra"]["contexto"]["rol"] = "operator"
    elif mismatch == "arranque":
        rows["opera"]["identity"]["api"]["boot_id"] = "viejo"
    elif mismatch == "contexto":
        rows["administra"]["sesion_navegador"] = rows["opera"]["sesion_navegador"]
    elif mismatch == "peticion":
        rows["administra"]["solicitud_utc"] = at(8)
    elif mismatch == "segundo_factor":
        rows["administra"]["contexto"]["segundo_factor"] = False
    elif mismatch == "modulo_local":
        rows["opera"]["contexto"]["excepcion_a2_modulo"] = "inventario"
    with pytest.raises(ProfileError):
        admission.validate_receipts(packet, technical, browser, at(36 if mismatch == "vencido" else 9))


def test_mide_publicacion_peticion_ultima_carga_y_certificacion(tmp_path):
    # Falla si las marcas por contexto sustituyen el R original o se suman tiempos paralelos.
    packet, technical, browser, at = observed_receipts(tmp_path)
    result = admission.validate_receipts(packet, technical, browser, at(9))
    admission.mark_delivery(result, at(10))
    assert result["R"] == packet["R"]
    assert result["ultima_carga_utc"] == at(7)
    assert result["contextos_cargados"]["opera"]["solicitud_carga_ns"] == 2_000_000_000
    assert result["duraciones_ns"]["publicacion_ultima_carga"] == 4_000_000_000
    assert result["duraciones_ns"]["ultima_carga_L"] == 3_000_000_000
    assert result["origen_evidencia"] == "ci"


@pytest.mark.parametrize("mismatch", ("windows", "wsl", "motor", "unidad", "copia", "previo"))
def test_la_devolucion_windows_exige_saldo_del_mismo_intento(tmp_path, mismatch):
    # Falla si se ofrece el turno con un listener, una unidad activa o evidencia de otra copia.
    from devolucion_admision_qa import WINDOWS_UNITS, verify_windows_balance

    packet, _, _, at = observed_receipts(tmp_path)
    fingerprint = "2" * 64
    ports = {"frontend": 14379, "api": 18379, "mysql": 13379}
    manifest = {"sha256": fingerprint, "puertos": ports}
    unit = "waiter-" + packet["copia"]
    stage = {"utc": at(10)}
    balance = {"admision": admission.binding(packet), "estabilidad": packet["estabilidad"],
               "manifiesto_sha256": fingerprint, "puertos": ports, "utc": at(14), "evidencia_sha256": "3" * 64,
               "wsl_utc": at(12), "windows_utc": at(13), "listeners_windows": [], "listeners_wsl": [],
               "cgroup_populated": False, "docker_socket_present": False,
               "unidades": {name: {"Id": f"{unit}-{name}.service", "ActiveState": "inactive", "MainPID": "0"}
                            for name in WINDOWS_UNITS},
               "puente": {"estado": "detenido", "copia": packet["copia"], "sha": packet["sha"],
                          "manifiesto_sha256": fingerprint, "puertos": [ports["frontend"], ports["api"]],
                          "utc": at(11)}}
    verify_windows_balance(packet, manifest, stage, balance, at(15))
    edits = {"windows": (balance, "listeners_windows", [14379]), "wsl": (balance, "listeners_wsl", [18379]),
             "motor": (balance, "docker_socket_present", True), "copia": (balance["puente"], "copia", "wt-otra"),
             "unidad": (balance["unidades"]["engine"], "MainPID", "785"), "previo": (balance, "windows_utc", at(9))}
    row, key, value = edits[mismatch]
    row[key] = value
    with pytest.raises(ProfileError):
        verify_windows_balance(packet, manifest, stage, balance, at(15))


def test_retencion_identifica_custodia_vigencia_y_recurso_propio(tmp_path):
    # Falla si se adopta un recurso de otra copia o se confunde la vigencia de la reserva.
    from devolucion_admision_qa import active_retentions

    packet, _, _, at = observed_receipts(tmp_path)
    config = {"mount_id": packet["copia"], "qualification": {"socket": "unix:///propio.sock"},
              "admission": {"manifest": {"selectores": {"puente_windows": {"unidad": "waiter-propio"}}}},
              "db": {"volume": "volumen-propio"}}
    entry = {"recurso": "copia", "id": packet["copia"], "custodio": packet["estabilidad"],
             "autorizacion_sha256": "6" * 64, "vence_utc": at(20)}
    measurement = {"retenciones": [entry]}
    assert active_retentions(config, measurement, at(19)) == [entry]
    assert active_retentions(config, measurement, at(20)) == []
    entry["id"] = "wt-otra-copia"
    with pytest.raises(ProfileError, match="recurso propio"):
        active_retentions(config, measurement, at(19))


def test_entrada_windows_usa_el_cotejo_de_id_antes_del_puente(tmp_path):
    # Falla si el adaptador admite el ID pausado o requiere tocar el puente para descartarlo.
    packet, _ = product_packet(tmp_path / ".qa-wt022-c01-a01", "WT-022-C01")
    packet["caso"] = "WT-005-C02"
    path = tmp_path / "reparto-privado.json"
    write_private(path, packet)
    result = subprocess.run(["bash", "scripts/calidad/entrada_windows_qa.sh", "validar", "--reparto", str(path)],
                            cwd=ROOT, capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 2 and not result.stdout
    assert "El ID real requiere" in result.stderr
    assert not Path(packet["reserva"]["raiz_ext4_propuesta"]).exists()


def test_wt127_r01_el_relay_recibe_sus_dependencias_bajo_la_cuenta_privada():
    # Falla si la unidad privilegiada hereda la ruta privada de bibliotecas.
    source = (ROOT / "scripts/calidad/entrada_windows_qa.sh").read_text(encoding="utf-8")
    inner = source.split('systemd-run --quiet --unit "$inside"', 1)[1].split("\ninside_started=true", 1)[0]
    continuation = "\\\n"
    args = shlex.split(inner.replace(continuation, " "))
    nsenter = args.index("/usr/bin/nsenter")
    relay = args.index("/usr/bin/env", nsenter + 1)
    assert "--property=UnsetEnvironment=LD_LIBRARY_PATH LD_PRELOAD LD_AUDIT" in args[:nsenter]
    assert args[nsenter - 2:nsenter] == ["/usr/bin/env", "-i"]
    assert args[nsenter + 1:relay] == [
        "-t", "$pid", "-n", "-m", "--setuid", "$relay_uid", "--setgid", "$relay_gid",
    ]
    assert not any(arg.startswith("--setenv") or "$library" in arg for arg in args[:relay])
    assert args[relay:relay + 5] == ["/usr/bin/env", "-i", "LD_LIBRARY_PATH=$library", "/bin/bash", "-c"]

    outer = source.split('systemd-run --quiet --unit "$outside"', 1)[1].split("\noutside_started=true", 1)[0]
    args = shlex.split(outer.replace(continuation, " "))
    relay = args.index("/usr/bin/env")
    assert {'--uid=$operator', '--gid=$operator'} <= set(args[:relay])
    assert args[relay:relay + 3] == ["/usr/bin/env", "-i", "LD_LIBRARY_PATH=$library"]


def test_wt127_r02_ambas_entradas_rechazan_una_raiz_wsl_ajena(tmp_path):
    # Falla si una reserva con nombre válido llega al montaje desde una raíz ajena a Windows.
    state = tmp_path / ".qa-wt022-c01-a01"
    engine = {"system": "wsl2", "socket": "unix:///var/run/docker.sock", "engine_id": "engine-QA"}
    packet, resources = product_packet(state, "WT-022-C01", engine=engine)
    resource_path = tmp_path / "recursos.json"
    write_private(resource_path, resources)
    packet["recursos"]["sha256"] = hashlib.sha256(resource_path.read_bytes()).hexdigest()
    packet_path = tmp_path / "reparto.json"
    write_private(packet_path, packet)
    log = tmp_path / "reloj.json"
    commands = [
        ["bash", "scripts/calidad/entrada_windows_qa.sh", "validar"],
        ["bash", "scripts/dev.sh", "qa", "admision", "preparar-copia", "--registro", str(log)],
    ]
    for command in commands:
        result = subprocess.run(
            [*command, "--reparto", str(packet_path)], cwd=ROOT, capture_output=True,
            text=True, timeout=20, check=False,
        )
        assert result.returncode == 2 and not result.stdout
        assert "La copia WSL debe estar en la raíz reservada para el acceso de Windows." in result.stderr
        assert not state.exists()
    assert [row["evento"] for row in json.loads(log.read_text(encoding="utf-8"))["eventos"]] == ["R", "I"]


def test_el_perfil_y_el_api_reciben_solo_la_llave_de_la_copia(tmp_path, monkeypatch):
    # Falla si la limpieza del entorno de Django pierde la llave ficticia o hereda un proveedor.
    from types import SimpleNamespace

    import seed_perfil_qa as profiles
    from perfil_caso_qa import platform_credentials

    access = platform_credentials()
    config = {"admission": {"caso": "WT-084-C01"}, "credentials_ref": str(tmp_path / "accesos.json"),
              "state_dir": str(tmp_path),
              "db": {"host": "127.0.0.1", "port": 13379, "name": "test_waiter_qa_producto", "user": "fixture"}}
    observed = {}
    env = {"PAYMENTS_MASTER_KEYS": "fuera-de-la-copia", "PAYMENTS_LIVE_ENABLED": "true", "PROVEEDOR_AJENO": "prueba"}
    monkeypatch.setattr(profiles, "os", SimpleNamespace(environ=env))
    monkeypatch.setattr(profiles, "private_json", lambda path: access)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "django", SimpleNamespace(setup=lambda: observed.update(env)))
    monkeypatch.setitem(sys.modules, "django.conf", SimpleNamespace(settings=SimpleNamespace()))
    profiles.configure_django(config, "local-ficticia", database=config["db"]["name"])
    api_env = profiles.isolated_runtime_environment(config)
    assert observed["PAYMENTS_MASTER_KEYS"] == access["master_key_qa"]
    assert api_env["PAYMENTS_MASTER_KEYS"] == observed["PAYMENTS_MASTER_KEYS"]
    assert observed["PAYMENTS_LIVE_ENABLED"] == api_env["PAYMENTS_LIVE_ENABLED"] == "false"
    assert "PROVEEDOR_AJENO" not in observed
