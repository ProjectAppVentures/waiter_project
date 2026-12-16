"""Contrato de preparación de casos de producto para el lanzador QA privado."""

import hashlib
import json
import os
import stat
from pathlib import Path
from urllib.parse import urlsplit

from seed_perfil_qa import (PRODUCT_PROFILE, SLUG, deadline_utc, matches, private_path, remaining, require,
                            validate_origins)

VERSION = 2
WINDOWS_QA_ROOT = Path("/home/dev-env/webapps/.wt/waiter_project")
MYSQL_DIGEST = r"mysql@sha256:[a-f0-9]{64}"
PRODUCT_IO = {
    "PAYMENTS_LIVE_ENABLED": "false", "DINER_EMAIL_ENABLED": "false", "DINER_DEMO_ENABLED": "false",
    "EMAIL_BACKEND": "django.core.mail.backends.filebased.EmailBackend",
}
CASES = {
    "WT-022-C01": {"perfil": "historial-pagado", "caja": "abierta", "pedido": "pagado", "salidas": "simuladas"},
    "WT-084-C01": {"perfil": "modulos-plataforma", "inventario": True, "excepcion_a2": False, "salidas": "simuladas"},
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def product_packet(packet):
    return type(packet.get("version")) is int and packet["version"] == VERSION


def require_comparable_clock(packet):
    require(packet.get("reloj_comparable") is True,
            "N/D: falta cotejar el reloj del cliente y WSL (reloj_comparable).")


def copy_prefix(case):
    return case.lower().replace("wt-", "wt", 1)


def case_contexts(case, namespace, origins):
    organization = f"{namespace}-a"
    login = origins["central"] + "/login"
    if case == "WT-022-C01":
        return {"cajero": {
            "usuario": "cajero", "rol": "cashier", "organizacion": organization, "sede_slug": "sede-uno",
            "origen": origins["organizations"][organization], "vista": "/historial", "ingreso": login,
        }}
    require(case == "WT-084-C01", "El ID no tiene una receta de producto acreditada.")
    view = f"/platform/clientes/{organization}"
    return {
        key: {"usuario": f"{key}.qa", "rol": role, "organizacion": organization,
              "origen": origins["platform"], "vista": view, "ingreso": login, "segundo_factor": role == "admin"}
        for key, role in (("opera", "operator"), ("administra", "admin"))
    }


def windows_route(origins):
    return {"transporte": "loopback", "puertos": {
        "frontend": urlsplit(origins["central"]).port, "api": urlsplit(origins["api"]).port,
    }}


def validate_case(case, namespace, origins, contexts, data):
    require(matches(namespace, SLUG, 24), "El namespace no corresponde a una copia QA.")
    require(case in CASES, "El ID no tiene una receta de producto acreditada.")
    validate_origins(origins, namespace)
    require(origins["central"].startswith("http://"), "La entrada Windows requiere HTTP local.")
    require(isinstance(data, dict) and digest(data) == digest(CASES[case]),
            "El perfil o estado inicial del corpus difiere de la receta del caso.")
    require(contexts == case_contexts(case, namespace, origins),
            "El actor, rol, sede, vista u origen difiere de los contextos del caso.")


def validate_product_state(value, mount, system):
    state = private_path(value)
    name = ".qa-" + mount
    require(state.name == name, "El directorio de estado no corresponde al ID de la copia.")
    require(system != "wsl2" or state == WINDOWS_QA_ROOT / name,
            "La copia WSL debe estar en la raíz reservada para el acceso de Windows.")
    return state


def product_manifest(config, *, release, qa, image):
    """Proyección única de los selectores de esta copia, sin credenciales."""
    admission = config["admission"]
    state = Path(config["state_dir"])
    copy = config["mount_id"]
    route = admission["windows"]
    require(deadline_utc(release) <= deadline_utc(admission["operational_deadline_utc"])
            and matches(qa, r"[A-Za-z0-9][A-Za-z0-9._-]*", 80)
            and matches(image, MYSQL_DIGEST, 77), "El manifiesto requiere R, titular QA e imagen nominada.")
    selectors = {
        "lanzador": {"copia": copy, "sha": config["sha"], "checkout": config["checkout"], "estado": str(state)},
        "verificador_imagen": {"copia": copy, "imagen": image, **config["qualification"]},
        "puente_windows": {"copia": copy, "unidad": f"waiter-{copy}", "estado": str(state),
                           "central": config["origins"]["central"], **route},
    }
    body = {
        "version": 1, "proyecto": "Waiter", "R": release, "qa": qa, "titular": config["owner"],
        "admision": {**{key: admission[key] for key in ("caso", "reparto", "intento")},
                     "copia": copy, "sha": config["sha"]},
        "reparto_sha256": admission["reparto_sha256"], "recursos_sha256": admission["recursos_sha256"],
        "vence_utc": admission["operational_deadline_utc"], "namespace": config["namespace"],
        "perfil": {"nombre": config["profile"], "version": config["profile_version"], "datos": admission["datos"]},
        "origenes": config["origins"], "contextos": admission["contextos"], "semilla": admission["seed"],
        "alternativa_frio": admission.get("cold_fallback", False),
        "puertos": {**route["puertos"], "mysql": config["db"]["port"]},
        "mysql": {key: value for key, value in config["db"].items() if key != "container_id"},
        "logs": {key: str(state / "logs" / f"{key}.log") for key in ("api", "frontend")},
        "destinos": {"entorno": PRODUCT_IO, "mail": str(state / "mail"), "media": str(state / "media")},
        "selectores": selectors,
    }
    if config.get("runtime_qa"):
        body["entorno_sha256"] = digest(config["runtime_qa"])
    return {**body, "sha256": digest(body)}


def validate_product_config(config):
    admission = config.get("admission")
    require(isinstance(admission, dict) and admission.keys() - {"manifest", "cold_fallback"} == {
        "reparto", "intento", "seed", "operational_deadline_utc", "caso", "contextos", "datos",
        "windows", "reparto_sha256", "recursos_sha256",
    }, "Falta el contrato de admisión de producto.")
    require("cold_fallback" not in admission or
            (admission["cold_fallback"] is True and admission["seed"].get("mode") == "reuso"),
            "La alternativa en frío requiere una reserva que la autorice para el reúso.")
    case = admission["caso"]
    validate_case(case, config["namespace"], config["origins"], admission["contextos"], admission["datos"])
    require(config["mount_id"].startswith(copy_prefix(case) + "-")
            and config["db"]["volume"] == "waiter-qa-" + config["mount_id"],
            "La copia o el volumen no corresponden al caso.")
    validate_product_state(config["state_dir"], config["mount_id"], config["qualification"]["system"])
    route = admission["windows"]
    require(isinstance(route, dict) and digest(route) == digest(windows_route(config["origins"])),
            "La ruta que consume Windows no coincide con la reserva.")
    require(all(matches(admission[key], r"[a-f0-9]{64}", 64) for key in ("reparto_sha256", "recursos_sha256")),
            "Faltan las huellas de reparto y recursos.")
    if "manifest" in admission:
        manifest = admission["manifest"]
        require(isinstance(manifest, dict), "Falta el manifiesto propio de la copia.")
        expected = product_manifest(config, release=manifest["R"], qa=manifest["qa"],
                                    image=manifest["selectores"]["verificador_imagen"]["imagen"])
        require(digest(manifest) == digest(expected), "El manifiesto difiere de los selectores efectivos de la copia.")


def check_owner(state, owner):
    fd = os.open(state / "owner", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as marker:
        info = os.fstat(marker.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not (info.st_mode & 0o022)
                and marker.read(81).strip() == owner, "El marcador de titularidad difiere de la copia reservada.")


def product_fields(packet, resources, resource_sha):
    """Coteja asignación y ruta en lectura antes de materializar la copia."""
    case, mount = packet.get("caso"), packet["copia"]
    require(product_packet(packet) and case in CASES, "El ID real no tiene una receta de producto acreditada.")
    require_comparable_clock(packet)
    reserve = packet["reserva"]
    require(matches(mount, SLUG, 32) and mount.startswith(copy_prefix(case) + "-"),
            "El ID de la copia no corresponde al caso real.")
    state = validate_product_state(reserve["raiz_ext4_propuesta"], mount, resources["motor"]["system"])
    if state.exists():
        require(state.is_dir(), "El estado de la copia debe ser un directorio.")
        check_owner(state, packet["estabilidad"])

    origins, namespace = packet["origenes"], packet.get("namespace")
    validate_case(case, namespace, origins, packet["contextos"], packet["datos"])
    route = windows_route(origins)
    require(isinstance(packet.get("windows"), dict) and digest(packet["windows"]) == digest(route),
            "La entrada de Windows no publica los puertos y orígenes nominados.")
    ports = reserve["puertos_propuestos"]
    require(isinstance(ports, dict) and set(ports) == {"FE", "API", "MySQL"}
            and all(type(port) is int and 1 <= port <= 65535 for port in ports.values())
            and len(set(ports.values())) == 3 and ports["FE"] == route["puertos"]["frontend"]
            and ports["API"] == route["puertos"]["api"] and reserve["mysql_privado"] == ports["MySQL"],
            "Los puertos FE, API y MySQL no coinciden con la reserva de la copia.")
    require(resources.get("version") == 1 and resources.get("sha") == packet["sha"]
            and packet["recursos"]["sha256"] == resource_sha
            and matches(resources.get("imagen_mysql"), MYSQL_DIGEST, 77)
            and reserve["socket_privado"] == resources["motor"]["socket"],
            "La imagen, el SHA o el motor no corresponden a los recursos nominados.")
    plan = packet["semilla"]
    mode = plan.get("modo")
    fallback, migration = (plan.get(name, False) for name in ("alternativa_frio", "requiere_migracion"))
    require(type(fallback) is bool and type(migration) is bool and (not fallback or mode == "reuso")
            and (not migration or mode == "frio"),
            "La reserva de semilla exige su modalidad real de migración o la alternativa en frío.")
    require(plan.get("perfil") == PRODUCT_PROFILE and mode in {"frio", "reuso"}
            and mode == ("reuso" if packet["modalidad"] == "reuso" else "frio"),
            "La semilla no corresponde al perfil o al modo de preparación del caso.")
    seed = {"mode": mode, "directory": plan["directorio"]}
    if mode == "reuso":
        seed["manifest_sha256"] = plan["manifest_sha256"]
        prior = private_path(seed["directory"])
        require(prior.name == "semilla" and prior.parent.parent == state.parent
                and prior.parent.name.startswith(".qa-" + copy_prefix(case) + "-") and prior.parent != state,
                "El reúso requiere una plantilla privada acreditada de otra copia del mismo caso.")
    admission = {
        "reparto": packet["reparto"], "intento": packet["intento"], "seed": seed,
        "operational_deadline_utc": packet["operational_deadline_utc"],
        "caso": case, "contextos": packet["contextos"], "datos": packet["datos"], "windows": route,
        "reparto_sha256": digest(packet), "recursos_sha256": resource_sha,
    }
    if fallback:
        admission["cold_fallback"] = True
    remaining({"admission": admission}, None)
    return state, namespace, origins, ports, admission


def match_product_mount(packet, config):
    admission = config.get("admission") or {}
    require(product_packet(packet) and config["profile"] == PRODUCT_PROFILE
            and packet["sha"] == config["sha"] and packet["copia"] == config["mount_id"]
            and packet["estabilidad"] == config["owner"] and admission.get("reparto_sha256") == digest(packet),
            "La copia o el SHA no corresponden al reparto de producto acreditado.")
    manifest = admission.get("manifest")
    require(not manifest or (manifest["R"], manifest["qa"]) == (packet["R"], packet["qa"]),
            "El manifiesto no corresponde al R o QA titular del reparto.")


def product_seal(config):
    admission = config["admission"]
    proof = {**{key: admission[key] for key in ("reparto", "intento", "caso", "reparto_sha256")},
             "sha": config["sha"], "recursos": admission["recursos_sha256"]}
    if "manifest" in admission:
        proof["manifiesto_sha256"] = admission["manifest"]["sha256"]
    return proof
