"""Devuelve una copia de producto al recibir el fin de uso de QA titular."""
from hashlib import sha256
from pathlib import Path

from admision_qa import binding, instant, ledger, record_event
from contrato_admision_qa import check_owner, digest, match_product_mount, product_seal
from lanzador_qa import ADMISSION_SEAL, Mount, locked
from recursos_qa import now
from seed_perfil_qa import ProfileError, matches, private_json, publish, require

CHECKPOINT = "devolucion-en-curso.json"
WINDOWS_UNITS = ("engine", "app", "ingreso-local", "ingreso-interno", "medicion", "presupuesto")
RETURN_RECEIPT = "devolucion-estabilidad.json"


def is_sha(value):
    return matches(value, r"[a-f0-9]{64}", 64)


def measurement_id(packet):
    return sha256(f"waiter|{packet['reparto']}|{packet['intento']}".lower().encode()).hexdigest()


def validate_use(packet, manifest, usage, delivery, checked_at):
    expected = binding(packet)
    require(delivery and all(delivery.get(key) == value for key, value in expected.items())
            and usage.get("admision") == expected and usage.get("R") == packet["R"]
            and usage.get("version") == 1 and usage.get("estado") == "fin_de_uso" and usage.get("qa") == packet["qa"]
            and usage.get("manifiesto_sha256") == manifest["sha256"]
            and usage.get("entrega_sha256") == digest(delivery)
            and isinstance(usage.get("punto_seguro"), str) and usage["punto_seguro"].strip(),
            "La devolución de uso difiere del caso, el titular o la admisión efectiva.")
    end = instant(usage.get("utc"))
    lower = instant(delivery["L"])
    entries = usage.get("contextos")
    require(isinstance(entries, dict) and entries.keys() == packet["contextos"].keys()
            and lower <= end <= instant(checked_at),
            "El fin de uso requiere la devolución de todos los contextos en el reloj de su intento.")
    for key, row in entries.items():
        loaded = delivery["contextos_cargados"][key]
        require(row.get("cerrado") is True and loaded.get("sesion_navegador")
                and row.get("sesion_navegador") == loaded["sesion_navegador"]
                and lower <= instant(row.get("utc")) <= end and is_sha(row.get("evidencia_sha256")),
                f"Falta el cierre acreditado del contexto {key}.")
    effects = usage.get("efectos")
    require(isinstance(effects, dict) and effects.get("estado") in {"conciliados", "pendientes"}
            and is_sha(effects.get("evidencia_sha256")),
            "El fin de uso requiere evidencia del estado de sus efectos.")
    return effects["estado"] == "conciliados"


def active_retentions(config, measurement, checked_at):
    manifest = config["admission"]["manifest"]
    resources = {"copia": config["mount_id"], "puente": manifest["selectores"]["puente_windows"]["unidad"],
                 "motor": config["qualification"]["socket"], "volumen": config["db"]["volume"]}
    retentions = measurement.get("retenciones", [])
    require(isinstance(retentions, list), "Las retenciones necesitan la referencia del alcance autorizado.")
    active = []
    seen = set()
    for entry in retentions:
        resource = entry.get("recurso")
        require(resource in resources and resource not in seen and entry.get("id") == resources[resource]
                and matches(entry.get("custodio"), r"[A-Za-z0-9][A-Za-z0-9._-]*", 80)
                and is_sha(entry.get("autorizacion_sha256")),
                "La retención carece de recurso propio, custodio o autorización.")
        seen.add(resource)
        if instant(checked_at) < instant(entry.get("vence_utc")):
            active.append(entry)
    return active


def verify_windows_balance(packet, manifest, stage, balance, checked_at):
    ports = manifest["puertos"]
    bridge = balance.get("puente", {})
    observed = instant(balance.get("utc"))
    guest = instant(balance.get("wsl_utc"))
    windows = instant(balance.get("windows_utc"))
    require(balance.get("admision") == binding(packet) and balance.get("estabilidad") == packet["estabilidad"]
            and balance.get("manifiesto_sha256") == manifest["sha256"] and balance.get("puertos") == ports
            and balance.get("listeners_windows") == balance.get("listeners_wsl") == []
            and balance.get("cgroup_populated") is False and balance.get("docker_socket_present") is False
            and is_sha(balance.get("evidencia_sha256"))
            and bridge.get("estado") == "detenido" and bridge.get("copia") == packet["copia"]
            and bridge.get("sha") == packet["sha"] and bridge.get("manifiesto_sha256") == manifest["sha256"]
            and bridge.get("puertos") == [ports["frontend"], ports["api"]]
            and instant(stage["utc"]) <= instant(bridge.get("utc")) <= min(guest, windows)
            <= max(guest, windows) <= observed <= instant(checked_at),
            "El saldo Windows/WSL es anterior, incoherente o conserva recursos activos.")
    units = balance.get("unidades", {})
    require(all(units.get(tag, {}).get("Id") == f"waiter-{packet['copia']}-{tag}.service"
                and units[tag].get("ActiveState") in {"inactive", "failed"}
                and str(units[tag].get("MainPID")) == "0" for tag in WINDOWS_UNITS),
            "Falta verificar las unidades reservadas del intento en WSL.")


def return_product(packet, config, config_path, log, usage_path, *, measurement_path=None, balance_path=None):
    match_product_mount(packet, config)
    manifest = config["admission"].get("manifest")
    require(manifest, "La devolución por evento exige el manifiesto propio de la copia.")
    state = Path(config["state_dir"])
    check_owner(state, config["owner"])
    proof = product_seal(config)
    usage, usage_sha = private_json(usage_path, with_digest=True)
    final_path = state / RETURN_RECEIPT
    progress_path = state / CHECKPOINT
    with locked(state, write=True) as fd:
        require(private_json(state / ADMISSION_SEAL) == proof, "El recibo de preparación pertenece a otra copia.")
        finished = private_json(final_path, missing_ok=True)
        if finished:
            require(finished["devolucion_qa_sha256"] == usage_sha, "La devolución ya conserva su primer recibo QA.")
            record_event(log, packet, "devolucion", finished["D"], digest(finished))
            return finished

        checked = now()
        original = ledger(log, packet, checked)["entrega"]
        effects_clear = validate_use(packet, manifest, usage, original, checked)
        record_event(log, packet, "fin_uso", usage["utc"], usage_sha)
        base = {"version": 1, "proyecto": "Waiter", **binding(packet), "R": packet["R"],
                "L": original["L"], "estabilidad": packet["estabilidad"], "qa": packet["qa"],
                "devolucion_qa_sha256": usage_sha, "manifiesto_sha256": manifest["sha256"],
                "punto_seguro": usage["punto_seguro"]}
        if "ronda" in packet:
            base["ronda"] = packet["ronda"]
        progress = private_json(progress_path, missing_ok=True)
        pending = {**base, "estado": "pendiente", "liberable": False}
        outstanding = active_retentions(config, progress or {}, checked)
        if any(item["recurso"] != "volumen" for item in outstanding):
            return {**pending, "pendiente": "Retención autorizada vigente.", "retenciones": outstanding}

        block = None
        if not effects_clear:
            block = "Efectos pendientes de conciliación."
        elif progress is None and measurement_path is None:
            block = "Falta la medición previa de la copia."
        if block:
            require(progress is None or "parada" not in progress, "La parada ya conserva la evidencia efectiva.")
            result = {**pending, "pendiente": block}
            if progress != result:
                publish(progress_path, result, fd)
            return result

        if progress and "parada" in progress:
            require(progress["devolucion_qa_sha256"] == usage_sha
                    and progress["manifiesto_sha256"] == manifest["sha256"],
                    "La parada conserva su recibo QA y manifiesto originales.")
            stage = progress["parada"]
        else:
            measurement, measured_sha = private_json(measurement_path, with_digest=True)
            require(measurement.get("admision") == binding(packet) and measurement.get("estabilidad") == packet["estabilidad"]
                    and measurement.get("medicion_previa_id") == measurement_id(packet)
                    and is_sha(measurement.get("evidencia_sha256"))
                    and instant(original["L"]) <= instant(measurement.get("utc")) <= instant(checked),
                    "La medición previa difiere de la copia o de la autoridad técnica.")
            retentions = active_retentions(config, measurement, checked)
            if any(item["recurso"] != "volumen" for item in retentions):
                result = {**pending, "pendiente": "Retención autorizada vigente.", "retenciones": retentions}
                if progress != result:
                    publish(progress_path, result, fd)
                return result
            mount = Mount(config, fd, config_path, stopping=True)
            require(mount.receipt and mount.receipt.get("database"), "Falta el recibo de pertenencia de la pila.")
            try:
                if mount.receipt["state"] != "detenido":
                    mount.execute("down", False)
                require(mount.status() == "detenido", "Quedan recursos de la pila activos.")
            except (OSError, ProfileError) as exc:
                detail = str(exc) if isinstance(exc, ProfileError) else "Falta una referencia del montaje."
                result = {**pending, "pendiente": "Parada WSL incompleta. Coteja el recibo del montaje y reintenta.",
                          "detalle": detail, "medicion_previa_sha256": measured_sha}
                publish(progress_path, result, fd)
                return result
            stage = {"utc": mount.receipt["stopped_at"], "puertos": mount.receipt["ports"],
                     "servicios": mount.receipt["parada_servicios"], "volumen": mount.receipt["database"],
                     "medicion_previa_sha256": measured_sha, "retenciones": retentions}
            if client := mount.receipt.get("cliente_docker_parada") or mount.docker_identity():
                stage["cliente_docker"] = client
            publish(progress_path, {**pending, "parada": stage}, fd)

        release = {**stage, "volumen_en_custodia": True, "parada_canonica_utc": stage["utc"]}
        if config["qualification"]["system"] == "wsl2":
            if balance_path is None:
                return {**pending, "parada": stage, "pendiente": "Falta la retirada del puente y el saldo Windows/WSL."}
            balance, balance_sha = private_json(balance_path, with_digest=True)
            verify_windows_balance(packet, manifest, stage, balance, now())
            balance_ref = {"modo": "windows-wsl", "sha256": balance_sha, "utc": balance["utc"]}
            release.update(
                motor_y_puertos_wsl_libres_utc=balance["wsl_utc"], puertos_windows_libres_utc=balance["windows_utc"],
                listeners_wsl=balance["listeners_wsl"], listeners_windows=balance["listeners_windows"],
                incidencias_de_parada=[], unidades=balance["unidades"], cgroup_populated=False,
                docker_socket_present=False, puertos_por_componente=stage["puertos"],
                puertos=sorted(stage["puertos"].values()),
            )
        else:
            balance_ref = {"modo": "linux-ci", "utc": stage["utc"]}

        completed = now()
        receipt = {**base, "estado": "devuelto", "D": completed, "origen_evidencia": balance_ref["modo"],
                   "desde_fin_uso_ns": instant(completed) - instant(usage["utc"]),
                   "devolucion": {**release, "saldo": balance_ref},
                   "liberable": True}
        publish(final_path, receipt, fd)
        record_event(log, packet, "devolucion", completed, digest(receipt))
        return receipt
