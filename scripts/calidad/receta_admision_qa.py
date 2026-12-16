"""Prepara los recursos propios de WT-124 desde su reparto y su cualificación WSL."""
import hashlib
import json
import os
import secrets
import shutil
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import quote, urlsplit

from admision_qa import instant
from entorno_qa import (
    NODE_PROBE, docker_preflight, probe_node, probe_python, qualified_npm, resolve_runtime, service_environment,
    verify_plugin_source,
)
from lanzador_qa import (
    ADMISSION_SEAL, NODE_RECEIPT, PREPARATION_FAILURE, PREPARATION_RECEIPT, RECEIPT, Mount, load_mount_config, locked,
)
from perfil_caja_cerrada import ACTORS, SITES, validate_passwords
from recursos_qa import native_storage, now, port_occupied
from seed_perfil_qa import (
    ADMISSION_PROFILE, ROOT, SOURCE_DB, ProfileError, capture, docker_command, lock_state, matches,
    mysql_client_environment, private_json, private_path, publish, remaining, require, validate_config,
)


def sha_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def module_directories(directory):
    for entry in sorted(directory.iterdir()):
        if entry.name.startswith("."):
            continue
        require(not entry.is_symlink(), "Los paquetes npm deben pertenecer a la instalación cualificada.")
        if not entry.is_dir():
            continue
        packages = sorted(entry.iterdir()) if entry.name.startswith("@") else (entry,)
        for package in packages:
            require(package.is_dir() and not package.is_symlink(),
                    "Los paquetes npm deben pertenecer a la instalación cualificada.")
            yield package
            children = package / "node_modules"
            if children.exists() or children.is_symlink():
                require(children.is_dir() and not children.is_symlink(),
                        "Las dependencias npm anidadas deben pertenecer a la instalación cualificada.")
                yield from module_directories(children)


def matches_platform(limits, effective):
    allowed = {value for value in limits if not value.startswith("!")}
    return "!" + effective not in limits and (not allowed or effective in allowed or "any" in allowed)


def validate_npm_installation(directory, locked, lock_sha, platform):
    started = time.monotonic_ns()
    require(directory.is_dir() and not directory.is_symlink(), "La instalación npm debe ser un directorio propio.")
    installed_lock = directory / ".package-lock.json"
    require(installed_lock.is_file() and not installed_lock.is_symlink(), "Falta el lock de la instalación npm.")
    content = installed_lock.read_bytes()
    require(hashlib.sha256(content).hexdigest() == lock_sha, "Cambió el lock cualificado de la instalación npm.")
    registered = json.loads(content)["packages"]
    effective = {f"node_modules/{path.relative_to(directory).as_posix()}": path for path in module_directories(directory)}
    require(effective.keys() == registered.keys() and registered.keys() <= locked.keys(),
            "El inventario npm no coincide con los paquetes en disco y el lock del checkout.")
    absent = locked.keys() - registered.keys() - {""}
    require(all(locked[key].get("optional") or locked[key].get("devOptional") for key in absent),
            "Faltan dependencias obligatorias del package-lock.json del checkout.")
    for name, package in effective.items():
        expected = locked[name]
        installed = registered[name]
        metadata = package / "package.json"
        require(metadata.is_file() and not metadata.is_symlink(), f"Falta el manifiesto npm de {name}.")
        actual = json.loads(metadata.read_text(encoding="utf-8"))
        declared_name = f"{package.parent.name}/{package.name}" if package.parent.name.startswith("@") else package.name
        require(all(installed.get(key) == expected.get(key) for key in ("version", "name", "resolved", "integrity"))
                and actual.get("name") == (expected.get("name") or declared_name)
                and actual.get("version") == expected["version"],
                f"La versión o procedencia de {name} difiere del package-lock.json del checkout.")
        require(all(matches_platform(expected.get(key, ()), platform[key]) for key in ("os", "cpu", "libc")),
                f"El paquete {name} no corresponde a la plataforma del montaje.")

    executable = directory / "next" / locked["node_modules/next"]["bin"]["next"]
    require(executable.resolve() == executable and executable.is_file()
            and (directory / ".bin/next").resolve() == executable and os.access(executable, os.X_OK),
            "El ejecutable de Next difiere del paquete cualificado.")
    return {"paquetes": len(effective), "opcionales_ausentes": len(absent), "duracion_ns": time.monotonic_ns() - started}


def qualified_interpreter(config, inputs):
    require(inputs.get("lock_node") == sha_file(ROOT / "frontend/package-lock.json")
            and inputs.get("lock_python") == sha_file(ROOT / "experience/requirements.txt"),
            "El paquete cualificado de dependencias difiere de los locks de este SHA.")
    return probe_python(config, inputs, timeout=remaining(config, 15), source_client=True)


def verify_frontend_source(inputs, platform):
    frontend = ROOT / "frontend"
    installed = frontend / "node_modules"
    source = installed if installed.exists() or installed.is_symlink() else None
    cache = inputs.get("node_modules")
    if source is None and cache:
        source = private_path(cache)
    if source is None:
        qualified_npm(inputs)
        if inputs.get("npm_cache"):
            require((private_path(inputs["npm_cache"]) / "_cacache").is_dir(),
                    "Faltan los paquetes offline nominados para npm ci.")
        return
    lock = source / ".package-lock.json"
    require(lock.is_file() and not lock.is_symlink(), "Falta el lock del inventario npm nominado.")
    lock_sha = inputs.get("lock_instalado")
    if not lock_sha and source == installed:
        lock_sha = sha_file(lock)
    expected = json.loads((frontend / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    validate_npm_installation(source, expected, lock_sha, platform)


def qualified_dependencies(config, inputs):
    started = time.monotonic_ns()
    frontend = ROOT / "frontend"
    npm_lock = frontend / "package-lock.json"
    require(inputs.get("lock_node") == sha_file(npm_lock), "Cambió el lock npm del checkout.")
    if config.get("runtime_qa"):
        node = probe_node(config, timeout=remaining(config, 10))
    else:
        node = json.loads(capture(["node", "-p", NODE_PROBE], timeout=remaining(config, 10)))
        require(node["version"] == inputs.get("node"), "Cambió la versión de Node del paquete cualificado.")
    locked = json.loads(npm_lock.read_text(encoding="utf-8"))["packages"]
    installed = frontend / "node_modules"
    lock_sha = inputs.get("lock_instalado")
    cache = inputs.get("node_modules")
    if installed.exists() or installed.is_symlink():
        if not lock_sha and config.get("runtime_qa"):
            lock_sha = sha_file(installed / ".package-lock.json")
        resolution_time = time.monotonic_ns() - started
        report = validate_npm_installation(installed, locked, lock_sha, node)
        return {"local": {**report, "resolucion_ns": resolution_time, "node": node["version"],
                          "materializacion_ns": 0, "verificacion_ns": report["duracion_ns"],
                          "lock_instalado": lock_sha}}

    result = {}
    if cache:
        source = private_path(cache)
        native_storage({"dependencias": source}, config["qualification"]["system"])
        result["origen"] = validate_npm_installation(source, locked, lock_sha, node)
    else:
        npm = qualified_npm(inputs)
        require(config.get("runtime_qa"), "npm ci requiere el Node cualificado del mismo entorno.")
    resolution_time = time.monotonic_ns() - started

    with TemporaryDirectory(prefix=".qa-node-", dir=frontend) as staging:
        staging = Path(staging)
        staged = staging / "node_modules"
        started = time.monotonic_ns()
        if cache:
            capture(["cp", "-a", "--reflink=auto", "--", str(source), str(staged)],
                    timeout=remaining(config, 120))
            mode = "copia"
        else:
            for file in ("package.json", "package-lock.json"):
                shutil.copyfile(frontend / file, staging / file)
            npm_cache = staging / ".npm-cache"
            if inputs.get("npm_cache"):
                source_cache = private_path(inputs["npm_cache"])
                native_storage({"cache_npm": source_cache}, config["qualification"]["system"])
                shutil.copytree(source_cache / "_cacache", npm_cache / "_cacache")
            npm_started = time.monotonic_ns()
            capture([config["runtime_qa"]["node"], str(npm), "--prefix", str(staging),
                     "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund",
                     "--cache", str(npm_cache)], env=service_environment(config), timeout=remaining(config, 180))
            npm_time = time.monotonic_ns() - npm_started
            lock_sha = sha_file(staged / ".package-lock.json")
            mode = "instalacion"
        materialization = time.monotonic_ns() - started
        destination = validate_npm_installation(staged, locked, lock_sha, node)
        result[mode] = {**destination, "resolucion_ns": resolution_time,
                        "materializacion_ns": materialization, "verificacion_ns": destination["duracion_ns"],
                        "node": node["version"], "lock_instalado": lock_sha}
        if mode == "instalacion":
            result[mode]["npm_ci_ns"] = npm_time
        require(not installed.exists() and not installed.is_symlink(),
                "Apareció una instalación npm distinta en el destino.")
        os.rename(staged, installed)
    return result


def private_client(config, reference):
    state = Path(config["state_dir"])
    folder = state / "cliente-mysql"
    folder.mkdir(mode=0o700, exist_ok=True)
    dest = private_path(str(folder / "caching_sha2_password.so"))
    config["mysql_client"] = {"plugin": str(dest), "sha256": reference.get("sha256")}
    require(matches(reference.get("sha256"), r"[a-f0-9]{64}", 64), "Falta la huella cualificada del complemento.")
    if not dest.exists():
        source = private_path(reference["ruta"])
        try:
            code = source.read_bytes()
        except PermissionError:
            raise ProfileError("El usuario de la copia no puede recorrer o leer el complemento cualificado.") from None
        require(hashlib.sha256(code).hexdigest() == reference["sha256"],
                "Cambió la huella del complemento en el paquete de dependencias.")
        with NamedTemporaryFile(dir=folder, delete=False) as output:
            temporary = Path(output.name)
            try:
                output.write(code)
                output.flush()
                os.fsync(output.fileno())
                os.replace(temporary, dest)
            finally:
                temporary.unlink(missing_ok=True)
    mysql_client_environment(config)


def generated_config(packet, resources, resource_sha=None):
    from contrato_admision_qa import digest, product_fields, product_manifest, product_packet
    if product_packet(packet):
        from seed_perfil_qa import PRODUCT_PROFILE
        state, namespace, origins, ports, admission = product_fields(packet, resources, resource_sha)
        native_storage({"estado": state if state.exists() else state.parent}, resources["motor"]["system"])
        config = mount_config(packet, resources, state, namespace, origins, ports, PRODUCT_PROFILE, admission)
        dependencies = resources["dependencias"]
        if any(field in dependencies for field in ("node", "node_path", "npm_cli", "library_dirs")):
            config["runtime_qa"] = resolve_runtime(dependencies)
        manifest = product_manifest(config, release=packet["R"], qa=packet["qa"], image=resources["imagen_mysql"])
        nominated = resources.get("selectores", {})
        require(isinstance(nominated, dict) and all(key in manifest["selectores"]
                and digest(value) == digest(manifest["selectores"][key]) for key, value in nominated.items()),
                "Un selector auxiliar no corresponde a esta copia. Regenera su configuración desde el manifiesto.")
        admission["manifest"] = manifest
        return config
    require(packet.get("caso", "WT-124") == "WT-124", "La receta heredada corresponde al caso WT-124.")
    reserve = packet["reserva"]
    copied = packet["copia"]
    state = private_path(reserve["raiz_ext4_propuesta"])
    require(state.name == ".qa-" + copied, "La reserva no corresponde al directorio del intento.")
    require(resources.get("version") == 1 and resources.get("sha") == packet["sha"],
            "Los recursos no están cualificados para el SHA del reparto.")
    holder = state / "owner"
    fd = os.open(holder, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode) and stream.read(81).strip() == packet["estabilidad"],
                "El titular de la copia difiere del reparto.")

    qualification = resources["motor"]
    native_storage({"checkout": ROOT, "estado": state}, qualification["system"])
    expected = packet["origenes"]
    ports = reserve["puertos_propuestos"]
    namespace = packet["contextos"]["mesero"]["organizacion"].removesuffix("-a")
    menu = urlsplit(expected["menu"])
    central = menu.netloc.removeprefix("menu.")
    orgs = {f"{namespace}-{key}": f"http://{namespace}-{key}.{central}" for key in ("a", "b")}
    require(menu.scheme == "http" and menu.netloc == "menu." + central and menu.port == ports["FE"]
            and expected["pos"] == orgs[f"{namespace}-a"] and expected["api"] == f'http://127.0.0.1:{ports["API"]}'
            and qualification["socket"] == reserve["socket_privado"] and reserve["mysql_privado"] == ports["MySQL"],
            "Los puertos, orígenes o motor no coinciden con la reserva.")
    plan = packet["semilla"]
    require(plan.get("perfil") == ADMISSION_PROFILE and plan.get("modo") in {"frio", "reuso"},
            "La semilla reservada no corresponde a la admisión de WT-124.")
    seed = {"mode": plan["modo"], "directory": plan["directorio"]}
    if seed["mode"] == "reuso":
        seed["manifest_sha256"] = plan["manifest_sha256"]
    origins = {"central": "http://" + central, "platform": "http://platform." + central,
               "menu": expected["menu"], "api": expected["api"], "organizations": orgs}
    admission = {"reparto": packet["reparto"], "intento": packet["intento"], "seed": seed,
                 "operational_deadline_utc": packet["operational_deadline_utc"]}
    return mount_config(packet, resources, state, namespace, origins, ports, ADMISSION_PROFILE, admission)


def mount_config(packet, resources, state, namespace, origins, ports, profile, admission):
    copied = packet["copia"]
    return {
        "version": 1, "environment": "development", "mount_id": copied, "owner": packet["estabilidad"],
        "checkout": str(ROOT), "sha": packet["sha"], "profile": profile,
        "profile_version": 1, "namespace": namespace, "state_dir": str(state),
        "credentials_ref": str(state / "credenciales-montaje.json"), "python": resources["dependencias"]["python"],
        "origins": origins,
        "db": {"host": "127.0.0.1", "port": ports["MySQL"], "source": SOURCE_DB,
               "name": "test_waiter_qa_" + copied.replace("-", "_"), "container_id": None,
               "volume": "waiter-qa-" + copied, "user": "waiter_qa"},
        "qualification": resources["motor"], "admission": admission,
    }


def preflight_config(packet, resources, resource_sha, *, docker_proof=None):
    from contrato_admision_qa import product_packet
    if product_packet(packet):
        config = generated_config(packet, resources, resource_sha)
        validate_config(config, unassigned_container=True)
        if config.get("runtime_qa"):
            inputs = resources["dependencias"]
            qualified_interpreter(config, inputs)
            node = probe_node(config, timeout=remaining(config, 10))
            verify_frontend_source(inputs, node)
        seed = config["admission"]["seed"]
        if seed["mode"] == "reuso":
            from restaurar_qa import verified_dump
            from semilla_qa import read_seed
            try:
                manifest = read_seed(config)
                with verified_dump(Path(seed["directory"]) / "snapshot.sql", manifest["dump_sha256"]):
                    pass
            except (FileNotFoundError, ProfileError):
                if not config["admission"].get("cold_fallback"):
                    raise
        if config["qualification"]["system"] == "wsl2":
            clients = docker_preflight(config)
            if docker_proof is not None:
                docker_proof.update(clients)
    else:
        config = generated_config(packet, resources)
        validate_config(config, unassigned_container=True)
    return config


def prepare_copy(packet, resources, resource_sha):
    started, monotonic = now(), time.monotonic_ns()
    previous = resources.get("preparacion_previa")
    require(isinstance(previous, dict) and previous.get("fuente"),
            "El paquete cualificado requiere el coste previo y su referencia.")
    beginning, completed, release = (instant(value) for value in
                                     (previous.get("inicio_utc"), previous.get("fin_utc"), packet["R"]))
    require(beginning <= completed <= instant(started), "Las marcas de cualificación del paquete son incoherentes.")
    before_release = max(0, min(completed, release) - beginning)
    since_release = completed - beginning - before_release
    from contrato_admision_qa import check_owner, product_packet, product_seal
    docker_proof = {}
    config = preflight_config(packet, resources, resource_sha, docker_proof=docker_proof)
    manifest = config["admission"].get("manifest")
    state = Path(config["state_dir"])
    if manifest and not (state / RECEIPT).exists():
        for name, port in manifest["puertos"].items():
            require(not port_occupied(port), f"El puerto de {name} ya tiene un listener.")
    inputs = resources["dependencias"]
    if not config.get("runtime_qa"):
        qualified_interpreter(config, inputs)
        if product_packet(packet):
            require(inputs.get("node"), "Falta el entorno Node cualificado del producto.")
    plugin = inputs.get("mysql_plugin")
    if plugin is not None:
        verify_plugin_source(plugin)
    if product_packet(packet):
        check_owner(state, config["owner"])
        native_storage({"checkout": ROOT, "estado": state}, config["qualification"]["system"])
    path = state / "montaje-config.json"
    seal = state / ADMISSION_SEAL
    proof = (product_seal(config) if product_packet(packet) else
             {"reparto": packet["reparto"], "intento": packet["intento"], "sha": packet["sha"], "recursos": resource_sha})
    with lock_state(state, write=True) as fd:
        previous_proof = private_json(seal, missing_ok=True)
        if previous_proof is None:
            require(not path.exists() and not Path(config["credentials_ref"]).exists(),
                    "La copia ya tiene configuración o accesos sin el recibo de preparación.")
        else:
            require(previous_proof == proof, "La preparación pertenece a otro intento o a otros recursos.")

        image = resources["imagen_mysql"]
        docker = (docker_command(config, client=docker_proof["arranque"], environment=service_environment(config))
                  if docker_proof else docker_command(config))
        manifest = config["admission"].get("manifest")
        if manifest:
            from seed_perfil_qa import qualified_mysql_image

            if not (state / RECEIPT).exists():
                for component, port in manifest["puertos"].items():
                    require(not port_occupied(port), f"El puerto de {component} ya tiene un listener.")
            qualified_mysql_image(config, docker)
        else:
            require(matches(image, r"mysql@sha256:[a-f0-9]{64}", 77),
                    "Falta el digest de la imagen MySQL verificada.")
            digests = capture([*docker, "image", "inspect", "mysql:8.4", "--format", "{{json .RepoDigests}}"],
                               timeout=remaining(config, 15))
            require(any(item.rsplit("/", 1)[-1] == image for item in json.loads(digests) or []),
                    "El motor privado no tiene la imagen MySQL cualificada en su etiqueta 8.4.")
        if plugin is not None:
            private_client(config, plugin)
        validated = validate_config(config, unassigned_container=True)
        if previous_proof is None:
            publish(seal, proof, fd)
        credentials = Path(config["credentials_ref"])
        if not credentials.exists():
            access = {"db_password": secrets.token_urlsafe(32),
                      "accounts": {actor: secrets.token_urlsafe(20) for actor in ACTORS}}
            if config["admission"].get("caso") == "WT-084-C01":
                from perfil_caso_qa import platform_credentials
                access.update(platform_credentials())
            publish(credentials, access, fd)
        access = private_json(credentials)
        require(isinstance(access.get("db_password"), str) and access["db_password"] and validate_passwords(access.get("accounts")),
                "Las credenciales existentes difieren de la receta privada.")
        existing = private_json(path, missing_ok=True)
        require(existing is None or existing == config, "La copia ya tiene una configuración diferente.")
        if existing is None:
            publish(path, config, fd)
        evidence = {**proof, "inicio_utc": started, "fin_utc": now(), "duracion_ns": time.monotonic_ns() - monotonic,
                    "mysql": image, "motor": validated["qualification"]["engine_id"], "paquete_previo": previous,
                    "paquete_antes_de_R_ns": before_release, "paquete_desde_R_ns": since_release}
        record = state / PREPARATION_RECEIPT
        previous_run = private_json(record, missing_ok=True)
        if previous_run is None:
            publish(record, evidence, fd)
        else:
            require(all(previous_run.get(key) == value for key, value in proof.items()),
                    "El recibo de preparación pertenece a otro intento.")
    return path, previous_run if previous_run is not None else evidence


def prepare_frontend(config, inputs, digest, fd):
    started = time.monotonic_ns()
    path = Path(config["state_dir"]) / NODE_RECEIPT
    admission = config["admission"]
    report = {"sha": config["sha"], "montaje": config["mount_id"], "recursos": digest,
              "reparto": admission["reparto"], "intento": admission["intento"],
              "inicio_utc": now(), "estado": "verificando"}
    publish(path, report, fd)
    try:
        report.update(qualified_dependencies(config, inputs))
    except Exception as error:
        report.update(estado="incompleto", error=type(error).__name__)
        raise
    else:
        report["estado"] = "listo"
    finally:
        report.update(fin_utc=now(), duracion_ns=time.monotonic_ns() - started)
        publish(path, report, fd)
    return report


def start_copy(packet, resources, digest):
    path, preparation = prepare_copy(packet, resources, digest)
    config = load_mount_config(path)
    state = Path(config["state_dir"])
    with locked(state, write=True) as fd, ThreadPoolExecutor(max_workers=1) as worker:
        mount = Mount(config, fd, path)
        scheduled = now()
        frontend = worker.submit(prepare_frontend, config, resources["dependencias"], digest, fd)
        try:
            result = mount.execute("up", True, frontend=frontend)
        except (Exception, KeyboardInterrupt) as error:
            frontend.cancel()
            failed_phase = next((phase for phase in reversed(mount.timings) if phase["phase"] != "total"), None)
            failure = {"tipo": type(error).__name__,
                       "fase": failed_phase["phase"] if failed_phase else "preparacion_montaje",
                       "utc": failed_phase["finished_at"] if failed_phase else now()}
            stop_problem = None
            stop = "servicios_en_custodia" if mount.receipt and mount.receipt["state"] == "listo" else "sin_parada"
            if mount.record_operation and mount.receipt["state"] == "incompleto":
                try:
                    mount.execute("down", False)
                except Exception as stop_error:
                    stop = "incompleta"
                    stop_problem = type(stop_error).__name__
                else:
                    stop = "detenido"
            try:
                frontend.result()
            except Exception:
                # La rama npm conserva su diagnóstico en el recibo propio.
                pass
            node = private_json(state / NODE_RECEIPT, missing_ok=True)
            if (node and node.get("error") and instant(scheduled) <= instant(node["inicio_utc"])
                    and instant(node["fin_utc"]) <= instant(failure["utc"])):
                failure = {"tipo": node["error"], "fase": "dependencias_node", "utc": node["fin_utc"]}
            failure["parada"] = stop
            publish(state / PREPARATION_FAILURE, failure, fd)
            if mount.record_operation or (mount.receipt and failure["fase"] == "dependencias_node"):
                mount.receipt["fallo_arranque"] = failure
                mount.save()
            if stop_problem:
                raise ProfileError(f"Falló el arranque ({failure['tipo']}) y la parada ({stop_problem}). "
                                   "Revisa el recibo privado.") from None
            raise
        preparation["dependencias_node"] = frontend.result()
        return {"preparacion": preparation, "config": str(path), "resultado": result, "fases": mount.timings}


def prepare_template(packet, resources, resource_sha):
    from contrato_admision_qa import product_packet

    require(product_packet(packet) and packet["semilla"]["modo"] == "frio",
            "La base migrada necesita una reserva técnica de producto en frío.")
    path, preparation = prepare_copy(packet, resources, resource_sha)
    config = load_mount_config(path)
    with locked(path.parent, write=True) as fd:
        mount = Mount(config, fd, path)
        receipt = mount.execute("template", False)
        return {"preparacion": preparation, "base_migrada": receipt, "fases": mount.timings}


def access_handoff(packet, config_path, *, bridge=None):
    config = load_mount_config(config_path)
    state = Path(config["state_dir"])
    from contrato_admision_qa import product_packet
    if product_packet(packet):
        from entrega_admision_qa import publish_access
        return publish_access(packet, config, config_path, bridge=bridge)
    require(bridge is None, "El recibo Windows por evento pertenece a la admisión de producto.")
    admission = config.get("admission")
    require(admission and config["owner"] == packet["estabilidad"]
            and (admission["reparto"], admission["intento"], config["mount_id"], config["sha"])
            == (packet["reparto"], packet["intento"], packet["copia"], packet["sha"]),
            "La entrega de accesos requiere la copia exacta del reparto.")
    with locked(state, write=False) as fd:
        mount = Mount(config, fd, config_path)
        technical = mount.precondition()
        resolved = state / "perfil-config.json"
        run = capture([config["python"], str(ROOT / "scripts/calidad/restaurar_qa.py"), "--config", str(resolved)],
                      timeout=remaining(config, 60))
        visits = private_json(private_path(json.loads(run)["archivo"]))
        require(visits.get("identity") == technical["entorno"]["identity"] and visits["expires_at"] > time.time(),
                "Los accesos QR no corresponden al arranque técnico vigente.")
        credentials = private_json(Path(config["credentials_ref"]))
        scenario = technical["escenario"]
        waiter = technical["contextos"]["mesero"]
        reference = state / "qa-pos-acceso.json"
        context = {"usuario": scenario["actor"], "password": credentials["accounts"][scenario["actor"]],
                   "intento": admission["intento"], "expires_at": visits["expires_at"]}
        with lock_state(state, write=True) as receipt_fd:
            publish(reference, context, receipt_fd)
            routes = {}
            for role, table in scenario["tables"].items():
                key = visits["entries"][role]
                qr = config["origins"]["menu"] + "/" + "/".join(
                    quote(str(x), safe="") for x in (table["organization"], table["site"], "t", key["qr"]))
                routes[role] = {"qr": qr, "visita": key["visit"], "mesa": table["table_id"]}
            principal = routes["principal"]
            principal["entrada"] = principal["qr"] + "/carta"
            principal["estado"] = principal["qr"] + "/estado/" + quote(scenario["order"], safe="")
            attestation = state / "qa-recibo-tecnico.json"
            handoff = state / "qa-navegador.json"
            publish(attestation, technical, receipt_fd)
            publish(handoff, {"admision": technical["admision"], "identity": technical["entorno"]["identity"],
                              "titular": packet["qa"], "expires_at": visits["expires_at"],
                              "mesero": {"login": config["origins"]["central"] + "/login", "salon": waiter["origen"] + "/salon",
                                         "actor": scenario["actor"], "referencia_privada": str(reference)},
                              "comensal": principal, "testigos": {key: val for key, val in routes.items() if key != "principal"},
                              "recibo_tecnico": str(attestation)}, receipt_fd)
        return {"paquete_privado": str(handoff), "recibo_tecnico": str(attestation),
                "sha256_recibo_tecnico": sha_file(attestation), "expires_at": visits["expires_at"]}
