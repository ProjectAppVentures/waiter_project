"""Prueba la semilla de admisión contra MySQL 8.4 y el lanzador real."""
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest
from test_lanzador_qa import ROOT, Fixture, docker, write_private
from test_sesion_qa import emitir


def admission_fixture(path, name, *, source=None, incompatible=False):
    copy = f"wt124-{secrets.token_hex(4)}"
    path = path.parent / (".qa-" + copy)
    path.mkdir(mode=0o700)
    fixture = Fixture(path, slot=name)
    fixture.mount = copy
    fixture.volume = "waiter-qa-" + fixture.mount
    config = fixture.config
    config.update(mount_id=fixture.mount, namespace=fixture.mount, profile="wt124-admision")
    config["db"].update(name="test_waiter_qa_" + fixture.mount.replace("-", "_"), volume=fixture.volume)
    origin = urlsplit(config["origins"]["central"])
    config["origins"]["organizations"] = {f"{fixture.mount}-{key}": f"{origin.scheme}://{fixture.mount}-{key}.{origin.netloc}"
                                            for key in ("a", "b")}
    system = "wsl2" if "wsl2" in os.uname().release.lower() else "linux-ci"
    config["qualification"] = {"system": system, "socket": os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock"),
                               "engine_id": docker("info", "--format", "{{.ID}}")}
    seed = {"mode": "frio", "directory": str(path / "semilla")}
    if source is not None:
        seed = {"mode": "reuso", "directory": str(source.parent),
                "manifest_sha256": ("f" * 64 if incompatible else hashlib.sha256(source.read_bytes()).hexdigest())}
    config["admission"] = {"reparto": "wt124-ci", "intento": name, "seed": seed,
                           "operational_deadline_utc": (datetime.now(timezone.utc) + timedelta(minutes=12)).isoformat()}
    write_private(fixture.config_path, config)
    (path / "owner").write_text(config["owner"], encoding="utf-8")
    return fixture


def packet_for(mount, resources=None):
    config = mount.config
    state = mount.directory
    port_fe, port_api, port_db = mount.ports
    org = config["namespace"] + "-a"
    seed = config["admission"]["seed"]
    packet = {
        "reparto": "wt124-ci", "intento": config["admission"]["intento"], "copia": mount.mount,
        "sha": config["sha"], "R": datetime.now(timezone.utc).isoformat(), "fuente": "fixture-automatizada",
        "qa": "QA-CI", "estabilidad": config["owner"], "pr": "WT-124-ci", "modalidad": seed["mode"],
        "guion": "Ingreso POS y QR", "criterio": "El mismo pedido pendiente figura en los dos contextos",
        "datos": "ficticios", "dependencias": "imagen y versiones de CI", "primer_acto": "cotejo de sesión",
        "devolucion": "parar los recursos del montaje de CI",
        "operational_deadline_utc": config["admission"]["operational_deadline_utc"],
        "contextos": {"mesero": {"usuario": "mesero", "rol": "waiter", "organizacion": org, "sede_slug": "sede-uno"},
                      "comensal": {"rol": "comensal", "organizacion": org, "sede_slug": "sede-uno", "mesa_numero": 1}},
        "origenes": {"pos": config["origins"]["organizations"][org], "menu": config["origins"]["menu"],
                     "api": config["origins"]["api"]},
        "reserva": {"raiz_ext4_propuesta": str(state), "socket_privado": config["qualification"]["socket"],
                    "mysql_privado": port_db, "puertos_propuestos": {"FE": port_fe, "API": port_api, "MySQL": port_db}},
        "semilla": {"perfil": "wt124-admision", "modo": seed["mode"], "directorio": seed["directory"]},
    }
    if seed["mode"] == "reuso":
        packet["semilla"]["manifest_sha256"] = seed["manifest_sha256"]
    if resources is not None:
        packet["recursos"] = {"ruta": str(resources), "sha": packet["sha"],
                              "sha256": hashlib.sha256(resources.read_bytes()).hexdigest()}
    path = state / "reparto-ci.json"
    write_private(path, packet)
    return path


def cli(*args):
    result = subprocess.run(["bash", "scripts/dev.sh", "qa", "admision", *map(str, args)],
                            cwd=ROOT, text=True, capture_output=True, timeout=480, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def start_from_packet(mount):
    beginning = datetime.now(timezone.utc).isoformat()
    cfg = mount.config
    store = mount.directory / "recursos-ci.json"
    image = next(d for d in json.loads(docker("image", "inspect", "mysql:8.4", "--format", "{{json .RepoDigests}}"))
                 if d.rsplit("/", 1)[-1].startswith("mysql@sha256:"))
    dependencies = {
        "python": sys.executable, "python_sha256": hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest(),
        "abi_python": sys.implementation.cache_tag,
        "node": subprocess.check_output(["node", "--version"], text=True).strip(),
        "node_modules": str(ROOT / "frontend/node_modules"),
        "lock_instalado": hashlib.sha256((ROOT / "frontend/node_modules/.package-lock.json").read_bytes()).hexdigest(),
        "lock_node": hashlib.sha256((ROOT / "frontend/package-lock.json").read_bytes()).hexdigest(),
        "lock_python": hashlib.sha256((ROOT / "experience/requirements.txt").read_bytes()).hexdigest(),
    }
    completed = datetime.now(timezone.utc).isoformat()
    write_private(store, {
        "version": 1, "sha": cfg["sha"], "motor": cfg["qualification"], "imagen_mysql": image,
        "dependencias": dependencies,
        "preparacion_previa": {"inicio_utc": beginning, "fin_utc": completed, "fuente": "inventario-técnico-del-runner"},
    })
    packet = packet_for(mount, store)
    generated_config = mount.directory / "montaje-config.json"
    trace = mount.directory / "migraciones-qa.log"
    try:
        started = cli("preparar-copia", "--reparto", packet, "--registro", mount.directory / "reloj-ci.json")
    finally:
        if generated_config.is_file():
            mount.config_path = generated_config
        if os.environ.get("CI") and trace.is_file():
            results = ROOT / "test-results"
            results.mkdir(exist_ok=True)
            shutil.copyfile(trace, results / "wt-124-migraciones.log")
    assert started["resultado"] == "creado"
    assert started["preparacion"]["paquete_antes_de_R_ns"] > 0
    assert started["preparacion"]["paquete_desde_R_ns"] == 0
    frontend = started["preparacion"]["dependencias_node"]
    assert frontend["estado"] == "listo" and frontend["local"]["paquetes"] > 0
    assert frontend["local"]["duracion_ns"] > 0
    assert sum(row["phase"] == "espera_dependencias_frontend" for row in started["fases"]) == 1
    assert Path(started["config"]) == generated_config
    mount.config = json.loads(generated_config.read_text(encoding="utf-8"))
    return packet, started


def browser_receipt(mount, before, path, packet):
    from test_retoma_qa import receipt_from_chromium

    handed = cli("entregar-accesos", "--reparto", packet, "--config", mount.config_path)
    access = mount.directory / "retoma-accesos.json"
    assert access.is_file()
    pos_site = str(before["contextos"]["mesero"]["sede"])
    mesero = emitir(mount, "WT-124", "preparacion", "/salon", "--actor", before["escenario"]["actor"],
                    "--sede", pos_site, attempt=before["admision"]["intento"])
    evidence, = receipt_from_chromium("admision", {"recibo": before, "accesos": str(access), "mesero": mesero,
                                                  "handoff": handed["paquete_privado"]}, path, "wt-124-navegador.json")
    return evidence


@pytest.mark.skipif(os.name != "posix", reason="La admisión usa un motor Docker en Linux")
def test_semilla_fria_reuso_privado_e_incompatibilidad_con_recuperacion(tmp_path):
    # Falla si el reúso mueve datos entre copias, la entrada ajena se importa o ambos accesos difieren.
    cold = admission_fixture(tmp_path / "frio", "frio")
    other = None
    try:
        cold_packet, cold_start = start_from_packet(cold)
        cold_trace = (cold.directory / "migraciones-qa.log").read_text(encoding="utf-8")
        assert "inicio de migraciones" in cold_trace and "Applying " in cold_trace and "fin de migraciones" in cold_trace
        before = cold.result("precondition", "precondicion_tecnica")
        evidence_cold = browser_receipt(cold, before, tmp_path, cold_packet)
        cold_after = cold.result("precondition", "precondicion_tecnica")
        assert cold_after["escenario"] == before["escenario"]
        assert cold_after["efectos"] == before["efectos"] == dict.fromkeys(before["efectos"], 0)
        services = json.loads(cold.receipt_path.read_text(encoding="utf-8"))["services"]
        stopped = cold.result("down", "detenido")
        for component, service in services.items():
            assert stopped["parada_servicios"][component] == {
                "puerto": service["port"], "pid_registrado": service["listener"]["pid"],
                "socket_inode": service["socket_inode"], "estado": "libre",
            }
        cold.result("status", "detenido")
        template = cold.directory / "semilla" / "semilla.json"
        data = json.loads(template.read_text(encoding="utf-8"))
        assert data["copy"] == cold.mount
        assert not (cold.directory / "semilla").joinpath("accesos.json").exists()

        other = admission_fixture(tmp_path / "reuso", "reuso", source=template, incompatible=True)
        rejected = other.invoke("up", "--prepare")
        assert rejected.returncode == 2 and "huella del manifiesto" in rejected.stderr
        assert other.resources() == []
        assert not other.data_path.exists()
        other.config["admission"]["seed"]["manifest_sha256"] = hashlib.sha256(template.read_bytes()).hexdigest()
        write_private(other.config_path, other.config)
        other.result("up", "creado", "--prepare")
        assert not (other.directory / "migraciones-qa.log").exists()
        reused = other.result("precondition", "precondicion_tecnica")
        evidence_reused = browser_receipt(other, reused, tmp_path, packet_for(other))
        assert reused["semilla"] == {**before["semilla"], "modo": "reuso"}
        assert reused["contextos"]["comensal"]["pedido"] != before["contextos"]["comensal"]["pedido"]
        assert reused["contextos"]["mesero"]["organizacion"] != before["contextos"]["mesero"]["organizacion"]
        assert reused["escenario"]["visitas"] != before["escenario"]["visitas"]
        assert other.result("precondition", "precondicion_tecnica")["efectos"] == cold_after["efectos"]
        other.result("up", "reutilizado")
        state = other.result("precondition", "precondicion_tecnica")
        assert state["escenario"] == reused["escenario"]
        other.result("down", "detenido")
        other.result("status", "detenido")

        recovery = admission_fixture(tmp_path / "recuperacion", "recuperacion", source=template, incompatible=True)
        try:
            denied = recovery.invoke("up", "--prepare")
            assert denied.returncode == 2 and not recovery.receipt_path.exists()
            recovery.config["admission"].update(intento="recuperacion-fria",
                                               seed={"mode": "frio", "directory": str(recovery.directory / "semilla")})
            write_private(recovery.config_path, recovery.config)
            recovery.result("up", "creado", "--prepare")
            restored = recovery.result("precondition", "precondicion_tecnica")
            assert restored["semilla"]["modo"] == "frio"
            assert restored["contextos"]["comensal"]["estado"] == "pendiente_pago"
            assert restored["efectos"] == cold_after["efectos"]
            recovery.result("down", "detenido")
            recovery.result("status", "detenido")
        finally:
            recovery.close()

        cold.result("up", "reutilizado")
        assert cold.result("precondition", "precondicion_tecnica")["escenario"] == before["escenario"]
        cold.result("down", "detenido")
        if os.environ.get("CI"):
            results = ROOT / "test-results"
            results.mkdir(exist_ok=True)
            (results / "wt-124-admision.json").write_text(json.dumps({
                "frio": {"tecnico": before, "navegador": evidence_cold,
                         "preparacion": cold_start["preparacion"], "fases": cold_start["fases"],
                         "parada": stopped["parada_servicios"]},
                "reuso": {"tecnico": reused, "navegador": evidence_reused},
                "recuperacion": restored, "incompatible_rechazado": True,
                "copia_testigo_preservada": True, "estado_parada": "detenido",
            }, ensure_ascii=False) + "\n", encoding="utf-8")
    finally:
        if other is not None:
            other.close()
        cold.close()
