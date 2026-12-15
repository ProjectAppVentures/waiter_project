"""Entrega los contextos de producto y valida la evidencia del navegador de la copia."""

import hashlib
import time
from datetime import datetime, timezone
from pathlib import Path

from contrato_admision_qa import VERSION, digest, match_product_mount
from seed_perfil_qa import deadline_utc, matches, private_json, publish, remaining, require
from recursos_qa import now

ACCESS_TTL = 900
OBSERVED_FIELDS = {
    "cajero": ("usuario", "rol", "actor_id", "organizacion", "sede_id", "origen", "vista",
               "pedido_uuid", "estado", "caja_id"),
    "opera": ("usuario", "rol", "actor_id", "org_id", "sede_testigo_id", "origen", "vista",
              "inventario", "excepcion_a2", "segundo_factor"),
    "administra": ("usuario", "rol", "actor_id", "org_id", "sede_testigo_id", "origen", "vista",
                   "inventario", "excepcion_a2", "segundo_factor"),
}


def product_technical(mount, qualification, data):
    admission, config = mount.admission, mount.config
    phases = mount.receipt["last_operation"]
    verified = next((phase for phase in phases
                     if phase["phase"] in {"preparacion_datos", "verificacion_datos"}), None)
    require(verified is not None, "Falta el hito de datos del arranque del caso.")
    inventory = data["inventory"]
    require(set(inventory["contextos"]) == set(admission["contextos"])
            and all(all(row.get(key) == value for key, value in selectors.items())
                    for name, selectors in admission["contextos"].items()
                    for row in (inventory["contextos"][name],)),
            "El inventario servido difiere de los contextos nominados.")
    return {
        "version": VERSION, "estado": "pendiente_de_lectura_en_cliente",
        "admision": {"caso": admission["caso"], "reparto": admission["reparto"], "intento": admission["intento"],
                     "copia": config["mount_id"], "sha": config["sha"]},
        "reparto_sha256": admission["reparto_sha256"], "emisor": config["owner"],
        "entorno": qualification, "windows": admission["windows"],
        "semilla": {"huella": data["seed_sha256"], "modo": admission["seed"]["mode"],
                    "origen": data["seed"]["copy"], "esquema": data["schema_version"]},
        "perfil": verified, "fases": phases, "I": mount.receipt["admission_started_utc"], "F": verified["finished_at"],
        "entrega_utc": now(), **inventory,
    }


def publish_access(packet, config, config_path):
    from lanzador_qa import Mount, locked

    match_product_mount(packet, config)
    remaining(config, None)
    state = Path(config["state_dir"])
    technical_path = state / "qa-recibo-tecnico.json"
    access_path = state / "qa-accesos-producto.json"
    handoff_path = state / "qa-navegador.json"
    with locked(state, write=True) as fd:
        technical = Mount(config, fd, config_path).precondition()
        old = private_json(technical_path, missing_ok=True)
        handoff = private_json(handoff_path, missing_ok=True)
        if (old and handoff and same_runtime(technical, old) and handoff.get("titular") == packet["qa"]
                and handoff.get("vence_utc") == old.get("vence_utc")
                and deadline_utc(handoff["vence_utc"]).timestamp() > time.time()
                and private_json(access_path, missing_ok=True)):
            technical = old
        else:
            expiry = datetime.fromtimestamp(min(time.time() + ACCESS_TTL, deadline_utc(
                config["admission"]["operational_deadline_utc"]).timestamp()), timezone.utc).isoformat()
            source = private_json(Path(config["credentials_ref"]))
            protected = {}
            contexts = {}
            for name, row in technical["contextos"].items():
                section = "accounts" if name == "cajero" else "platform"
                user = row["usuario"]
                password = source.get(section, {}).get(user)
                require(isinstance(password, str) and 8 <= len(password) <= 128,
                        "Falta el acceso privado del actor nominado.")
                protected.setdefault(section, {})[user] = password
                if row.get("segundo_factor"):
                    seed = source.get("totp", {}).get(user)
                    require(matches(seed, r"[A-Z2-7]{32}", 32), "Falta el factor ficticio del actor nominado.")
                    protected.setdefault("totp", {})[user] = seed
                contexts[name] = {key: row[key] for key in ("usuario", "rol", "origen", "vista", "ingreso")}
                if "segundo_factor" in row:
                    contexts[name]["segundo_factor"] = row["segundo_factor"]
            technical.update(entrega_utc=now(), vence_utc=expiry)
            publish(access_path, protected, fd)
            publish(technical_path, technical, fd)
            publish(handoff_path, {
                "version": VERSION, "admision": technical["admision"], "reparto_sha256": digest(packet),
                "entrega_utc": technical["entrega_utc"], "vence_utc": expiry,
                "titular": packet["qa"], "identity": technical["entorno"]["identity"], "contextos": contexts,
                "recibo_tecnico": str(technical_path), "referencia_privada": str(access_path),
            }, fd)
        return {"paquete_privado": str(handoff_path), "recibo_tecnico": str(technical_path),
                "sha256_recibo_tecnico": hashlib.sha256(technical_path.read_bytes()).hexdigest(),
                "entrega_utc": technical["entrega_utc"], "vence_utc": technical["vence_utc"]}


def same_runtime(live, published):
    return (all(live.get(key) == published.get(key) for key in
                ("admision", "reparto_sha256", "windows", "contextos", "semilla", "efectos"))
            and live.get("entorno", {}).get("identity") == published.get("entorno", {}).get("identity"))


def validate_product_receipts(packet, technical, browser, checked_at):
    from admision_qa import binding, instant

    expected = binding(packet)
    require(technical.get("version") == browser.get("version") == VERSION
            and technical.get("admision") == browser.get("admision") == expected
            and technical.get("reparto_sha256") == browser.get("reparto_sha256") == digest(packet)
            and technical.get("estado") == "pendiente_de_lectura_en_cliente"
            and technical.get("emisor") == packet["estabilidad"] and browser.get("titular") == packet["qa"]
            and browser.get("fuente"), "Los recibos no corresponden al reparto y los titulares del caso.")
    environment = technical["entorno"]
    navigator = browser.get("navegador")
    require(navigator in {"integrado", "chrome-qa"} or
            (navigator == "chromium-ci" and environment.get("system") == "linux-ci"),
            "La primera carga requiere el navegador titular del intento.")
    identity = environment["identity"]
    require(environment.get("copia") == expected["copia"] and environment.get("sha") == expected["sha"]
            and set(identity) == {"frontend", "api"}
            and all(row.get("component") == part and row.get("mount_id") == expected["copia"]
                    and row.get("sha") == expected["sha"] and row.get("boot_id") and row.get("checkout_digest")
                    for part, row in identity.items()),
            "La identidad servida difiere de la versión y copia del caso.")

    contexts, loads = technical["contextos"], browser.get("contextos", {})
    require(set(contexts) == set(loads) == set(packet["contextos"]),
            "Falta una primera carga exigida por el caso.")
    r, i, f, sent, end, expiry = map(instant, (
        packet["R"], technical["I"], technical["F"], technical["entrega_utc"], checked_at, technical["vence_utc"],
    ))
    require(r <= i <= f <= sent <= end <= expiry and expiry <= instant(packet["operational_deadline_utc"]),
            "Las marcas del intento no son coherentes o el acceso venció.")
    measurements = {}
    sessions = set()
    for name, observed in loads.items():
        wanted = contexts[name]
        planned = packet["contextos"][name]
        require(all(wanted.get(k) == v for k, v in planned.items()),
                "El recibo técnico difiere del actor, perfil u origen del reparto.")
        identity_matches = observed.get("identity") == identity
        selection = {field: wanted[field] for field in OBSERVED_FIELDS[name]}
        session = observed.get("sesion_navegador")
        require(identity_matches and observed.get("contexto") == selection
                and all(value is not None for value in selection.values()) and observed.get("fuente")
                and matches(session, r"[A-Za-z0-9][A-Za-z0-9._-]*", 80) and session not in sessions,
                "Una carga pertenece a otro actor, contexto o arranque de navegador.")
        sessions.add(session)
        useful = instant(observed.get("carga_utc"))
        start = observed.get("solicitud_utc")
        first = observed.get("primera_respuesta_utc")
        requested = instant(start) if start else None
        first_ns = instant(first) if first else None
        require(sent <= useful <= end
                and (requested is None or sent <= requested <= useful)
                and (first_ns is None or (sent if requested is None else requested) <= first_ns <= useful),
                "Las marcas de petición y carga del navegador difieren de la entrega.")
        measurements[name] = {"solicitud_utc": start, "primera_respuesta_utc": first,
                              "carga_utc": observed["carga_utc"],
                              "solicitud_carga_ns": None if requested is None else useful - requested}
    last = max((row["carga_utc"] for row in measurements.values()), key=instant)
    return {**expected, "R": packet["R"], "I": technical["I"], "F": technical["F"],
            "entrega_utc": technical["entrega_utc"], "contextos_cargados": measurements,
            "cargas_utc": {key: row["carga_utc"] for key, row in measurements.items()},
            "ultima_carga_utc": last, "perfil": technical["perfil"], "fases": technical["fases"],
            "origen_evidencia": "ci" if navigator == "chromium-ci" else "navegador_titular",
            "duraciones_ns": {"R_I": i - r, "I_F": f - i, "publicacion_ultima_carga": instant(last) - sent}}
