"""Entrada ordinaria de Estabilidad para un solo reparto QA sellado."""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from time import monotonic, monotonic_ns
from uuid import uuid4
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
from admision_qa import instant
from contrato_admision_qa import MYSQL_DIGEST, WINDOWS_QA_ROOT, check_owner
from entorno_qa import (
    STOP_ENVIRONMENT, check_available_motor, check_ordinary_network, docker_preflight, file_sha, probe_node, probe_python,
    resolve_runtime,
    service_environment, verify_plugin_source,
)
from receta_admision_qa import (
    qualified_dependencies, qualified_interpreter, validate_npm_installation, verify_frontend_source,
)
from procesos_estabilidad_qa import (
    DATA_MARGIN_CAUSE, DATA_MARGIN_PHASE, MOUNT_DEADLINE_ENV, MOUNT_LIMIT, STOP_LIMIT, ProcessFailure,
    refused_data_margin, run_private,
)
from recursos_qa import native_storage, now
from seed_perfil_qa import (
    PROFILE, ROOT, ProfileError, capture, deadline_utc, docker_command, lock_state, matches, private_json, private_path,
    publish, remaining, require, validate_config, validate_origins,
)


def sealed_ordinary(release, resources, release_sha, resources_sha, *, active=True):
    require(release.get("proyecto") == "Waiter" and release.get("estado") == "REPARTO EFECTIVO"
            and matches(release.get("caso"), r"WT-[0-9]{3}-C[0-9]{2}", 11)
            and matches(release.get("copia"), r"[a-z0-9]+(?:-[a-z0-9]+)*", 32)
            and matches(release.get("intento"), r"[A-Za-z0-9][A-Za-z0-9._-]*", 80)
            and matches(release.get("estabilidad"), r"[A-Za-z0-9][A-Za-z0-9._-]*", 80)
            and matches(release.get("sha"), r"[a-f0-9]{40}", 40)
            and matches(release.get("arbol"), r"[a-f0-9]{40}", 40),
            "Falta el reparto efectivo de Waiter con su caso, intento y versión.")
    timing = deadline_utc(release["R"])
    cutoff = deadline_utc(release["corte_utc"])
    limit = release.get("limite_plan_individual_min")
    if limit is not None:
        require(type(limit) is int and 0 < limit <= 24 * 60, "El presupuesto individual del reparto es inválido.")
        cutoff = min(cutoff, timing + timedelta(minutes=limit))
    current = datetime.now(timezone.utc)
    require(timing <= current and timing < cutoff and (not active or current < cutoff),
            "El reloj original del reparto ordinario está fuera de su ventana.")
    require(type(resources.get("version")) is int and resources["version"] == 1
            and resources.get("sha") == release["sha"] and resources.get("reparto_sha256") == release_sha
            and resources.get("system") in ("linux-ci", "wsl2"),
            "El paquete de Estabilidad acredita otro reparto o SHA.")
    if resources["system"] == "wsl2" and active:
        clock = release.get("revalidacion_inmediatamente_previa", {}).get("clock", {})
        before = instant(clock.get("windows_before_utc"))
        sample = instant(clock.get("wsl_sample_utc"))
        after = instant(clock.get("windows_after_utc"))
        offsets_ns = (sample - after, sample - before)
        measured_ms = clock.get("windows_wsl_offset_ms_interval")
        # Los límites en milisegundos derivan de nanosegundos enteros.
        require(before <= after <= instant(release["R"]) and isinstance(measured_ms, list) and len(measured_ms) == 2
                and all(type(value) in (int, Decimal) and Decimal(value).is_finite()
                        and Decimal(f"{expected - 1000}e-6") <= value <= Decimal(f"{expected + 1000}e-6")
                        for value, expected in zip(measured_ms, offsets_ns, strict=True)),
                "El reloj Windows/WSL del reparto no es comparable con su evidencia.")
    state_parent = (WINDOWS_QA_ROOT if resources["system"] == "wsl2"
                    else private_path(resources["workspace"]))
    reservation = release["reserva"]
    copy = release["copia"]
    state = private_path(reservation["raiz_ext4"])
    require(state == state_parent / f".qa-{copy}" and reservation["checkout"] == str(state / "runtime")
            and reservation["socket_previsto"] == str(state / "engine/docker.sock")
            and reservation["volumen_previsto"] == f"waiter-qa-{copy}"
            and reservation["schema_previsto"] == f"test_waiter_qa_{copy.replace('-', '_')}"
            and matches(reservation.get("imagen_mysql"), MYSQL_DIGEST, 77)
            and resources.get("imagen_mysql") == reservation["imagen_mysql"],
            "La raíz, el motor, la imagen o el destino difieren del mapa sellado.")
    namespace = reservation["namespace"]
    require(matches(namespace, r"[a-z0-9]+(?:-[a-z0-9]+)*", 24), "El namespace ordinario es inválido.")
    origins = reservation["origenes"]
    validate_origins(origins, namespace)
    ports = reservation["puertos"]
    require(ports.keys() == {"frontend", "api", "mysql"}
            and all(type(port) is int and 1024 <= port <= 65535 for port in ports.values())
            and len(set(ports.values())) == 3
            and ports["frontend"] == urlsplit(origins["central"]).port and ports["api"] == urlsplit(origins["api"]).port
            and urlsplit(origins["central"]).scheme == "http", "Los orígenes o puertos difieren del reparto.")
    native_storage({"raíz": state if state.exists() else state_parent}, resources["system"])
    if state.exists():
        check_owner(state, release["estabilidad"])
    binding = {"case": release["caso"], "attempt": release["intento"], "copy": copy, "sha": release["sha"],
               "owner": release["estabilidad"], "R": release["R"], "deadline": cutoff.isoformat(),
               "release_sha256": release_sha, "resources_sha256": resources_sha, "image": reservation["imagen_mysql"]}
    return state, binding


def preflight(release, resources, state, binding):
    git = ["git", "--no-optional-locks", "-C", str(ROOT)]
    require(capture([*git, "rev-parse", "HEAD", "HEAD^{tree}"]).splitlines() == [binding["sha"], release["arbol"]],
            "El árbol que ejecuta Estabilidad difiere del reparto.")
    require(not capture([*git, "status", "--porcelain", "--untracked-files=no"]),
            "El código versionado de Estabilidad tiene cambios pendientes.")
    inputs = resources["dependencias"]
    copy_dependencies(state, resources["destino"])
    runtime = resolve_runtime(inputs, named_node=True)
    sources = {"runtime_qa": runtime, "state_dir": str(state), "python": inputs["python"]}
    clients = docker_preflight(sources)
    qualified_interpreter(sources, inputs)
    node = probe_node(sources)
    verify_frontend_source(inputs, node)
    verify_plugin_source(inputs["mysql_plugin"])
    return runtime, clients


def copy_dependencies(state, destination):
    python = Path(destination["python"])
    libraries = [private_path(value) for value in destination["library_dirs"]]
    plugin = private_path(destination["plugin"])
    require(python.is_absolute() and Path(os.path.abspath(python)) == python and state in python.parents
            and all(state in directory.parents for directory in libraries) and state in plugin.parents
            and plugin.name == "caching_sha2_password.so",
            "Los destinos del intérprete y biblioteca deben quedar en la copia privada.")
    return python, [str(directory) for directory in libraries], plugin


def materialized(release, resources, state, binding, runtime, path):
    require(ROOT == state / "runtime", "La operación debe ejecutarse desde el checkout propio del reparto.")
    path = private_path(path)
    require(path.parent == state, "La configuración del lanzador debe pertenecer a la copia.")
    original = private_json(path)
    require("runtime_qa" not in original, "La configuración inicial ya contiene otro entorno de Estabilidad.")
    config = validate_config(original, unassigned_container=True)
    reservation = release["reserva"]
    require(config["profile"] == PROFILE and config["mount_id"] == binding["copy"]
            and config["sha"] == binding["sha"] and config["owner"] == binding["owner"]
            and config["state_dir"] == str(state) and config["namespace"] == reservation["namespace"]
            and config["origins"] == reservation["origenes"] and config["db"]["port"] == reservation["puertos"]["mysql"]
            and config["db"]["volume"] == reservation["volumen_previsto"]
            and config.get("qualification", {}).get("socket") == "unix://" + reservation["socket_previsto"]
            and config["qualification"]["system"] == resources["system"], "La configuración consume otro reparto.")
    python, libraries, plugin = copy_dependencies(state, resources["destino"])
    runtime = {**runtime, "ordinary": binding, "libraries": libraries,
               "client": {"plugin": str(plugin), "sha256": resources["dependencias"]["mysql_plugin"]["sha256"]}}
    config = {**config, "runtime_qa": runtime, "python": str(python)}
    validate_config(config, unassigned_container=True)
    probe_python(config, resources["dependencias"], timeout=remaining(config, 15))
    probe_node(config, timeout=remaining(config, 10))
    return config


class FailedStage(ProcessFailure):
    def __init__(self, stage, status, *, cause, start, limit, observation=None):
        super().__init__(f"Falló {stage} ({cause}, salida {status}). Revisa su diagnóstico en la copia.",
                         phase=stage, cause=cause, start=start, limit=limit, observation=observation, status=status)

    def archive(self, config):
        state = private_path(config["state_dir"])
        if ordinary := (config.get("runtime_qa") or {}).get("ordinary"):
            self.diagnostic["reparto"] = ordinary
        trace = state / f"diagnostico-entorno-{uuid4().hex}.json"
        with lock_state(state, write=True) as fd:
            mount = private_json(state / "montaje-qa.json", missing_ok=True, with_digest=True)
            if mount is not None and mount[0].get("config") == config:
                record, digest = mount
                if self.diagnostic["causa"] == "plazo_lanzador" and record.get("state") == "preparando":
                    self.diagnostic["montaje_anterior_sha256"] = digest
                    record["state"] = "incompleto"
                    publish(state / "montaje-qa.json", record, fd)
                    digest = file_sha(state / "montaje-qa.json")
                self.diagnostic["montaje_sha256"] = digest
                child = next((phase["fallo"] for phase in reversed(record.get("last_operation", []))
                              if phase.get("fallo", {}).get("inicio_utc", "") >= self.diagnostic["inicio_utc"]), None)
                if child is not None:
                    self.diagnostic["fallo_hijo"] = child
            publish(trace, self.diagnostic, fd)
            self.args = (f"{self} Recibo {trace.name} ({file_sha(trace)}).",)


def stage_result(config, script, arguments, stage):
    stopping = arguments[0] == "down"
    mounting = script == "lanzador_qa.py" and arguments[0] == "up"
    python = sys.executable if stopping else config["python"]
    environment = STOP_ENVIRONMENT.copy() if stopping else service_environment(config)
    limit = STOP_LIMIT if stopping else remaining(config, MOUNT_LIMIT if mounting else 300)
    if mounting:
        environment[MOUNT_DEADLINE_ENV] = str(monotonic_ns() + int(limit * 1_000_000_000))
    command = [python, "-B", str(ROOT / "scripts/calidad" / script), *arguments]
    started = now(), monotonic()

    def failure(cause, observation=None, status=2, *, margin=None):
        error = FailedStage(stage, status, cause=cause, start=started, limit=limit, observation=observation)
        if margin is not None:
            error.diagnostic.update(fase_hijo=DATA_MARGIN_PHASE, **margin)
        try:
            error.archive(config)
        except (OSError, ProfileError):
            error.args = (f"{error} No se pudo archivar el recibo del diagnóstico.",)
        return error

    try:
        result = run_private(command, cwd=ROOT, env=environment, timeout=limit)
    except subprocess.TimeoutExpired as error:
        cause = "plazo_lanzador" if mounting else "plazo_devolucion" if stopping else "plazo_lector"
        raise failure(cause, error) from None
    except OSError as error:
        raise failure("hijo_inejecutable", error) from None
    if result.returncode:
        margin = refused_data_margin(result) if mounting else None
        cause = DATA_MARGIN_CAUSE if margin is not None else "salida_hijo"
        raise failure(cause, result, result.returncode, margin=margin)
    if not result.stdout.strip():
        raise failure("recibo_ausente", result)
    try:
        receipt = json.loads(result.stdout)
    except ValueError:
        raise failure("recibo_invalido", result) from None
    if not isinstance(receipt, dict):
        raise failure("recibo_invalido", result)
    return receipt


def docker_receipt(config, result):
    proof = result.get("cliente_docker")
    qualification = config["qualification"]
    require(isinstance(proof, dict) and isinstance(proof.get("ruta"), str) and Path(proof["ruta"]).is_absolute()
            and matches(proof.get("version"), r"Docker version [^\r\n]+", 160)
            and proof.get("socket") == qualification["socket"] and proof.get("engine_id") == qualification["engine_id"],
            "El lanzador no acreditó el cliente y el motor Docker propios.")
    return proof


def start_and_verify(config, path):
    network = check_ordinary_network(config)
    mount = stage_result(config, "lanzador_qa.py", ["up", "--prepare", "--config", str(path)], "lanzador")
    receipt = mount.get("receipt")
    require(mount.get("result") in ("creado", "reutilizado") and isinstance(receipt, dict)
            and receipt.get("state") == "listo" and receipt.get("config") == config
            and isinstance(receipt.get("services"), dict) and set(receipt["services"]) == {"api", "frontend"},
            "El lanzador volvió sin la identidad de los servicios de la copia.")
    client = docker_receipt(config, mount)
    identity = receipt.get("database")
    require(isinstance(identity, dict) and matches(identity.get("container_id"), r"[a-f0-9]{64}", 64)
            and identity.get("volume") == config["db"]["volume"], "El lanzador no acreditó el MySQL propio.")
    for name, service in receipt["services"].items():
        expected = service["runtime"]
        require(expected.get("component") == name and expected.get("sha") == config["sha"]
                and expected.get("mount_id") == config["mount_id"] and expected.get("boot_id")
                and isinstance(service.get("ejecucion"), dict) and service["ejecucion"].get("ejecutable"),
                "El lanzador acreditó un proceso de otro montaje.")
    resolved = path.parent / "perfil-config.json"
    require(receipt.get("profile_config") == str(resolved), "El lanzador devolvió un lector de otra copia.")
    result = stage_result(config, "seed_perfil_qa.py", ["verify", "--config", str(resolved)], "lector MySQL")
    manifest = result.get("manifest")
    require(result.get("result") == "verificado" and isinstance(manifest, dict) and manifest.get("state") == "listo"
            and isinstance(manifest.get("config"), dict) and isinstance(manifest.get("database"), dict)
            and manifest["config"].get("runtime_qa") == config["runtime_qa"]
            and manifest["config"].get("sha") == config["sha"]
            and manifest["config"].get("mount_id") == config["mount_id"]
            and manifest["database"].get("container_id") == identity["container_id"]
            and manifest["database"].get("volume") == identity["volume"]
            and manifest["database"].get("server_uuid"), "El lector no acreditó el perfil y MySQL de la copia.")
    if network:
        require(all(service["ejecucion"].get("namespace_red") == network for service in receipt["services"].values())
                and check_ordinary_network(config) == network,
                "Los procesos acreditados o el lector perdieron la red del motor nominado.")
    return {"estado": "perfil_verificado", "verificado_utc": now(), "reparto": config["runtime_qa"]["ordinary"],
            "namespace_motor": network, "cliente_docker": client,
            "servicios": {name: {**service["runtime"], "ejecucion": service["ejecucion"]}
                          for name, service in receipt["services"].items()},
            "mysql": {**identity, "server_uuid": manifest["database"]["server_uuid"]}, "tramos": mount["timings"]}


def npm_result(proof):
    reports = [row for row in proof.get("npm", {}).values() if isinstance(row, dict) and "lock_instalado" in row]
    require(len(reports) == 1, "Falta el inventario npm instalado del reparto.")
    return reports[0]


def apply_ordinary(args):
    require(os.geteuid() != 0, "La preparación del entorno se ejecuta bajo la cuenta operativa de Estabilidad.")
    for digest in (args.reparto_sha256, args.recursos_sha256):
        require(matches(digest, r"[a-f0-9]{64}", 64), "Se requieren las huellas de reparto y recursos.")
    active = args.action != "devolver"
    release = private_json(private_path(args.reparto), expected_sha256=args.reparto_sha256,
                           parse_float=Decimal if active else None)
    resources = private_json(private_path(args.recursos), expected_sha256=args.recursos_sha256)
    state, binding = sealed_ordinary(release, resources, args.reparto_sha256, args.recursos_sha256, active=active)
    configuration = state / "montaje-entorno.json"
    if not active:
        saved = private_json(configuration)
        require(saved.get("runtime_qa", {}).get("ordinary") == binding,
                "La devolución debe usar la configuración y el reparto originales.")
        stopped = stage_result(saved, "lanzador_qa.py", ["down", "--config", str(configuration)], "devolución")
        receipt = stopped.get("receipt")
        require(stopped.get("result") == "detenido" and isinstance(receipt, dict)
                and receipt.get("state") == "detenido" and receipt.get("config") == saved,
                "La parada no acreditó la devolución de la copia propia.")
        docker_receipt(saved, stopped)
        return stopped

    started = monotonic_ns()
    runtime, clients = preflight(release, resources, state, binding)
    validation = {"estado": "entorno_compatible", "reparto": binding, "raiz": str(state),
                  "puertos": release["reserva"]["puertos"], "socket": release["reserva"]["socket_previsto"],
                  "node": runtime["node"], "version_node": runtime["version"], "cliente_docker": clients,
                  "resolucion_ns": monotonic_ns() - started}
    if args.action == "validar":
        return validation
    require(args.config is not None, "Las operaciones del montaje requieren su configuración privada.")
    config = materialized(release, resources, state, binding, runtime, args.config)
    npm_proof = state / "dependencias-entorno.json"
    if args.action == "dependencias":
        with lock_state(state, write=True) as fd:
            existing = private_json(npm_proof, missing_ok=True)
            require(existing is None or existing.get("reparto") == binding,
                    "Las dependencias existentes pertenecen a otro reparto.")
            if motor := check_available_motor(config, clients["arranque"], service_environment(config)):
                validation["motor"] = motor
            inputs = resources["dependencias"].copy()
            if existing is not None:
                inputs["lock_instalado"] = npm_result(existing)["lock_instalado"]
            validation["npm"] = qualified_dependencies(config, inputs)
            publish(npm_proof, validation, fd)
        return validation
    check_ordinary_network(config)
    docker_command(config, client=clients["arranque"], environment=service_environment(config))
    proof = private_json(npm_proof)
    require(proof.get("estado") == "entorno_compatible" and proof.get("reparto") == binding,
            "Falta el recibo de dependencias del mismo reparto.")
    locked = json.loads((ROOT / "frontend/package-lock.json").read_text(encoding="utf-8"))["packages"]
    validate_npm_installation(ROOT / "frontend/node_modules", locked, npm_result(proof)["lock_instalado"],
                              probe_node(config, timeout=remaining(config, 10)))
    require(file_sha(args.reparto) == args.reparto_sha256 and file_sha(args.recursos) == args.recursos_sha256,
            "El reparto o sus recursos cambiaron antes de lanzar.")
    with lock_state(state, write=True) as fd:
        saved = private_json(configuration, missing_ok=True)
        require(saved is None or saved == config, "El entorno ya pertenece a otra configuración.")
        if saved is None:
            publish(configuration, config, fd)
    return start_and_verify(config, configuration)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("validar", "dependencias", "arrancar", "devolver"))
    parser.add_argument("--reparto", type=Path, required=True)
    parser.add_argument("--reparto-sha256", required=True)
    parser.add_argument("--recursos", type=Path, required=True)
    parser.add_argument("--recursos-sha256", required=True)
    parser.add_argument("--config", type=Path)
    try:
        output = apply_ordinary(parser.parse_args())
    except FailedStage as error:
        print(f"Estabilidad QA: {error}", file=sys.stderr)
        return error.status
    except (ProfileError, OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as error:
        detail = str(error) if isinstance(error, ProfileError) else f"No se pudo validar la fase ({type(error).__name__})."
        print(f"Estabilidad QA: {detail}", file=sys.stderr)
        return 2
    print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
