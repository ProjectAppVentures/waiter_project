"""Admisión de producto con MySQL privado y primera carga real en Chromium CI."""

import hashlib
import json
import os
import secrets
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from test_contrato_admision_qa import copy_prefix, digest, product_packet
from devolucion_admision_qa import measurement_id
from seed_perfil_qa import docker_command, qualified_mysql_image
from test_lanzador_qa import Fixture, ROOT, docker, mysql_digest, write_private
from test_semilla_admision_qa import cli


pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or "wsl2" in os.uname().release.lower(),
    reason="La fixture de CI requiere Linux nativo. El ensayo WSL usa la reserva Windows.",
)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def product_copy(tmp_path, case, slot, *, prior=None):
    name = copy_prefix(case) + "-" + secrets.token_hex(4)
    state = tmp_path / (".qa-" + name)
    state.mkdir(mode=0o700)
    mount = Fixture(state, slot=slot)
    mount.mount = name
    mount.volume = "waiter-qa-" + name
    port, api, mysql = mount.ports
    engine = {"system": "linux-ci", "socket": os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock"),
              "engine_id": docker("info", "--format", "{{.ID}}")}
    packet, resources = product_packet(
        state, case, sha=mount.config["sha"], mode="reuso" if prior else "frio",
        engine=engine, port=port, api=api, mysql=mysql,
    )
    resources["imagen_mysql"] = mysql_digest()
    resources["dependencias"] = {
        "python": sys.executable, "python_sha256": sha256(sys.executable),
        "abi_python": sys.implementation.cache_tag,
        "node": subprocess.check_output(["node", "--version"], text=True).strip(),
        "node_modules": str(ROOT / "frontend/node_modules"),
        "lock_instalado": sha256(ROOT / "frontend/node_modules/.package-lock.json"),
        "lock_node": sha256(ROOT / "frontend/package-lock.json"),
        "lock_python": sha256(ROOT / "experience/requirements.txt"),
    }
    if prior:
        template = prior.directory / "semilla"
        packet["semilla"].update(directorio=str(template), manifest_sha256=sha256(template / "semilla.json"))

    resource_path = state / "recursos-ci.json"
    write_private(resource_path, resources)
    packet["recursos"].update(ruta=str(resource_path), sha256=sha256(resource_path))
    (state / "owner").write_text(packet["estabilidad"] + "\n", encoding="utf-8")
    packet_path = state / "reparto-ci.json"
    write_private(packet_path, packet)
    return mount, packet_path, packet


def prepare_and_exercise(mount, packet_path, packet, *, run_browser):
    # Usa el punto de entrada que cotejará Estabilidad antes del puente Windows.
    preview = subprocess.run(
        ["bash", "scripts/calidad/entrada_windows_qa.sh", "validar", "--reparto", str(packet_path)],
        cwd=ROOT, text=True, capture_output=True, timeout=50, check=False,
    )
    assert preview.returncode == 0, preview.stderr
    preflight = json.loads(preview.stdout)
    assert preflight["estado"] == "compatible"
    manifest = preflight["manifiesto"]
    assert not mount.resources() and not mount.receipt_path.exists()
    log = mount.directory / "reloj-ci.json"
    try:
        runtime = cli("preparar-copia", "--reparto", packet_path, "--registro", log)
    finally:
        config = mount.directory / "montaje-config.json"
        if config.is_file():
            mount.config_path = config
    assert runtime["resultado"] == "creado"
    config = json.loads(mount.config_path.read_text(encoding="utf-8"))
    assert config["admission"]["manifest"] == manifest
    # Falla si la referencia nominal y la inspección del contenedor acreditan imágenes distintas.
    canonical = manifest["selectores"]["verificador_imagen"]["imagen"]
    assert canonical == mysql_digest()
    command = docker_command(config)
    selected = qualified_mysql_image(config, command)
    container = json.loads(mount.receipt_path.read_text(encoding="utf-8"))["database"]["container_id"]
    actual = docker("inspect", "--type", "container", "--format", "{{.Image}}", container)
    alias = docker("image", "inspect", "--format", "{{.Id}}", "mysql:8.4")
    assert selected == actual == alias
    assert qualified_mysql_image(config, command, actual=actual) == selected
    assert json.loads((mount.directory / "preparacion-admision.json").read_text(
        encoding="utf-8"))["manifiesto_sha256"] == manifest["sha256"]
    delivered = cli("entregar-accesos", "--reparto", packet_path, "--config", mount.config_path)
    path = Path(delivered["recibo_tecnico"])
    technical = json.loads(path.read_text(encoding="utf-8"))
    assert technical["admision"]["caso"] == packet["caso"]
    assert technical["semilla"]["modo"] == packet["modalidad"]
    assert delivered["sha256_recibo_tecnico"] == sha256(path)
    assert "password" not in path.read_text(encoding="utf-8")

    # Falla si POS o Plataforma muestran otra identidad desde la entrada de producto.
    origins = packet["origenes"]
    product_origins = {"pos": origins["organizations"][packet["namespace"] + "-a"], "plataforma": origins["platform"]}
    verified_origins = {}
    for role, origin in product_origins.items():
        front_status, _, front = mount.get(origin, "/__waiter_qa/identity")
        api_status, _, api = mount.get(origin, "/experience/api/health/")
        assert (front_status, api_status) == (200, 200)
        identity = {"frontend": json.loads(front), "api": json.loads(api)["qa"]}
        assert identity == technical["entorno"]["identity"]
        verified_origins[role] = {"origen": origin, "identity": identity,
                                  "checked_at_utc": datetime.now(timezone.utc).isoformat()}

    if run_browser:
        from test_retoma_qa import receipt_from_chromium

        receipt, = receipt_from_chromium(
            "producto", {"recibo": technical, "handoff": delivered["paquete_privado"]},
            mount.directory, "wt-127-navegador.json",
        )
        # Falla si una carga parcial adelanta L o mezclar huellas permite completar el caso.
        assert technical["publicacion"] == {"modo": "ci"}
        common = ["--reparto", packet_path, "--registro", log, "--config", mount.config_path]
        names = list(receipt["contextos"])
        result = None
        for index, name in enumerate(names):
            browser = mount.directory / f"navegador-ci-{name}.json"
            context_event = {**receipt, "contextos": {name: receipt["contextos"][name]},
                             "recibo_tecnico_sha256": sha256(path),
                             "manifiesto_sha256": manifest["sha256"]}
            write_private(browser, {**context_event, "recibo_tecnico_sha256": "1" * 64})
            refused = subprocess.run(
                ["bash", "scripts/dev.sh", "qa", "admision", "recibir-carga",
                 *(str(value) for value in common), "--recibo", str(browser)], cwd=ROOT,
                text=True, capture_output=True, timeout=35, check=False,
            )
            assert refused.returncode == 2 and "publicación vigente" in refused.stderr
            write_private(browser, context_event)
            result = cli("recibir-carga", *common, "--recibo", browser)
            assert cli("recibir-carga", *common, "--recibo", browser) == result
            ledger = json.loads(log.read_text(encoding="utf-8"))
            if index < len(names) - 1:
                assert result["estado"] == "pendiente_de_cargas" and set(result["pendientes"]) == set(names[index + 1:])
                assert not ledger["entrega"]
            else:
                assert [row["evento"] for row in ledger["eventos"]].count("L") == 1
                assert result["estado"] == "dev_listo"
        certified = result["entrega"]
        assert certified["origen_evidencia"] == "ci"
        assert set(certified["cargas_utc"]) == set(packet["contextos"])
        assert certified["R"] == packet["R"] and certified["sha"] == packet["sha"]
        assert certified["duraciones_ns"]["ultima_carga_L"] >= 0

        usage = mount.directory / "fin-uso-ci.json"
        returned_at = datetime.now(timezone.utc)
        used = {"version": 1, "estado": "fin_de_uso", "admision": technical["admision"],
                "qa": packet["qa"], "R": packet["R"], "utc": returned_at.isoformat(),
                "manifiesto_sha256": manifest["sha256"], "entrega_sha256": digest(certified),
                "punto_seguro": "Chromium CI cerró los contextos de la prueba dirigida.",
                "efectos": {"estado": "conciliados", "evidencia_sha256": "3" * 64},
                "contextos": {name: {"utc": returned_at.isoformat(), "cerrado": True, "evidencia_sha256": "4" * 64,
                                     "sesion_navegador": row["sesion_navegador"]}
                              for name, row in certified["contextos_cargados"].items()}}
        write_private(usage, used)
        args = ["devolver", *common, "--recibo", usage]
        pending = cli(*args)
        assert pending["estado"] == "pendiente" and "medición" in pending["pendiente"]
        assert mount.result("status", "listo")["state"] == "listo"
        measurement = mount.directory / "medicion-ci.json"
        before = {"admision": technical["admision"], "estabilidad": packet["estabilidad"],
                  "medicion_previa_id": measurement_id(packet), "evidencia_sha256": "5" * 64,
                  "utc": datetime.now(timezone.utc).isoformat()}
        volume_hold = {"recurso": "volumen", "id": mount.volume, "custodio": packet["estabilidad"],
                       "autorizacion_sha256": "6" * 64, "vence_utc": (returned_at + timedelta(minutes=5)).isoformat()}
        write_private(measurement, {**before, "retenciones": [volume_hold]})
        returned = cli(*args, "--medicion-previa", measurement)
        assert returned["estado"] == "devuelto" and returned["devolucion"]["volumen_en_custodia"] is True
        assert returned["devolucion"]["retenciones"] == [volume_hold]
        assert cli(*args) == returned
        assert cli("recibir-carga", *common, "--recibo", browser) == result
        stopped = mount.result("status", "detenido")
    else:
        stopped = mount.result("down", "detenido")
    assert stopped["state"] == "detenido" and not stopped["stop_issues"]
    assert docker("inspect", "--format", "{{.State.Running}}", stopped["database"]["container_id"]) == "false"
    assert docker("volume", "inspect", "--format", "{{.Name}}", mount.volume) == mount.volume
    mount.result("status", "detenido")
    if run_browser:
        events = json.loads(log.read_text(encoding="utf-8"))["eventos"]
        event, = (row for row in events if row["evento"] == "devolucion")
    else:
        event = cli("anotar", "--reparto", packet_path, "--registro", log, "--evento", "devolucion",
                    "--utc", stopped["stopped_at"], "--fuente", "recibo-propio-de-parada-ci")
    assert event["evento"] == "devolucion"
    if os.environ.get("CI"):
        results = ROOT / "test-results"
        results.mkdir(exist_ok=True)
        evidence = {"caso": packet["caso"], "sha": packet["sha"], "modo": packet["modalidad"],
                    "copia": packet["copia"], "validacion_entrada": "compatible",
                    "imagen_mysql": {"referencia": canonical, "id_resuelto": selected, "id_contenedor": actual},
                    "origenes_verificados": verified_origins,
                    "recibo_tecnico_sha256": sha256(path), "navegador": receipt if run_browser else None,
                    "certificacion": certified if run_browser else None,
                    "recibo_devolucion": returned if run_browser else None,
                    "devolucion": {"evento": event["evento"], "utc": event["hecho_utc"],
                                   "puertos": stopped["ports"], "volumen_en_custodia": True}}
        (results / f'wt-127-{packet["caso"].lower()}-{packet["modalidad"]}.json').write_text(
            json.dumps(evidence, ensure_ascii=False) + "\n", encoding="utf-8")
    return technical


def test_producto_pagado_frio_y_reuso_mantienen_el_corpus(tmp_path):
    # Falla si la base crea servicios, si comparte un UUID o si el caso paga fuera de su copia.
    staged, staged_packet, _ = product_copy(tmp_path, "WT-022-C01", "previa")
    cold, packet, release = product_copy(tmp_path, "WT-022-C01", "cold")
    reuse = None
    try:
        staged_log = staged.directory / "reloj-base-ci.json"
        stage = cli("preparar-base", "--reparto", staged_packet, "--registro", staged_log)
        staged.config_path = staged.directory / "montaje-config.json"
        create_receipt = stage["base_migrada"]
        assert create_receipt["semilla"]["prepared_in_advance"] is True
        stopped = json.loads(staged.receipt_path.read_text(encoding="utf-8"))
        assert stopped["state"] == "detenido" and stopped["services"] == {}
        repeated = cli("preparar-base", "--reparto", staged_packet, "--registro", staged_log)
        assert repeated["base_migrada"] == create_receipt

        initial = prepare_and_exercise(cold, packet, release, run_browser=True)
        reuse, packet, release = product_copy(tmp_path, "WT-022-C01", "reuso", prior=staged)
        reused = prepare_and_exercise(reuse, packet, release, run_browser=True)
        expected = {"subtotal": 20000, "tax": 2280, "tip": 2000, "total": 24280}
        assert initial["contextos"]["cajero"]["desglose"] == reused["contextos"]["cajero"]["desglose"] == expected
        assert initial["contextos"]["cajero"]["estado"] == reused["contextos"]["cajero"]["estado"] == "paid"
        assert initial["contextos"]["cajero"]["pedido_uuid"] != reused["contextos"]["cajero"]["pedido_uuid"]
        assert reused["semilla"]["origen"] == staged.mount
        assert reused["semilla"]["huella"] == create_receipt["semilla_sha256"]
        bases = [json.loads((mount.directory / "perfil-datos.json").read_text(encoding="utf-8"))["database"]
                 for mount in (staged, cold, reuse)]
        assert all(len({row[key] for row in bases}) == 3 for key in ("server_uuid", "volume"))
        assert sha256(staged.directory / "semilla" / "semilla.json") == create_receipt["semilla_sha256"]
    finally:
        if reuse:
            reuse.close()
        cold.close()
        staged.close()


def test_producto_modulos_carga_dos_actores_en_una_copia(tmp_path):
    # Falla si un único actor acredita el caso abierto para Opera y Administra.
    mount, packet, release = product_copy(tmp_path, "WT-084-C01", "modulos")
    try:
        technical = prepare_and_exercise(mount, packet, release, run_browser=True)
        assert {row["rol"] for row in technical["contextos"].values()} == {"operator", "admin"}
        assert {(row["inventario"], row["inventario_origen"], row["excepcion_a2_modulo"], row["excepcion_a2"])
                for row in technical["contextos"].values()} == {(True, "plan", "reservas", False)}
    finally:
        mount.close()
