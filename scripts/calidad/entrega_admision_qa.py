"""Entrega los contextos de producto y valida la evidencia del navegador de la copia."""

import time
from datetime import datetime, timezone
from pathlib import Path

from contrato_admision_qa import VERSION, digest, match_product_mount, require_comparable_clock
from seed_perfil_qa import deadline_utc, matches, private_json, private_path, publish, remaining, require
from recursos_qa import now

ACCESS_TTL = 900
TECHNICAL = "qa-recibo-tecnico.json"
OBSERVED_FIELDS = {
    "cajero": ("usuario", "rol", "actor_id", "organizacion", "sede_id", "origen", "vista",
               "pedido_uuid", "estado", "caja_id", "desglose"),
    "opera": ("usuario", "rol", "actor_id", "org_id", "sede_testigo_id", "origen", "vista",
              "inventario", "inventario_origen", "excepcion_a2", "excepcion_a2_modulo", "segundo_factor"),
    "administra": ("usuario", "rol", "actor_id", "org_id", "sede_testigo_id", "origen", "vista",
                   "inventario", "inventario_origen", "excepcion_a2", "excepcion_a2_modulo", "segundo_factor"),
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
    receipt = {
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
    if data.get("seed_recovery"):
        receipt["semilla"].update(modo="frio", recuperacion=data["seed_recovery"])
    if "manifest" in admission:
        receipt["manifiesto_sha256"] = admission["manifest"]["sha256"]
    return receipt


def publication_proof(config, bridge, technical):
    from admision_qa import instant

    manifest = config["admission"].get("manifest")
    if bridge is None:
        return {"modo": "ci"} if manifest and config["qualification"]["system"] == "linux-ci" else None
    require(manifest and config["qualification"]["system"] == "wsl2",
            "La evidencia del puente requiere la copia WSL y su manifiesto.")
    proof, fingerprint = private_json(bridge, with_digest=True)
    ports = manifest["puertos"]
    require(proof.get("estado") == "publicado" and proof.get("copia") == config["mount_id"]
            and proof.get("sha") == config["sha"] and proof.get("manifiesto_sha256") == manifest["sha256"]
            and proof.get("puertos") == [ports["frontend"], ports["api"]]
            and instant(technical["F"]) <= instant(proof.get("utc")) <= instant(technical["entrega_utc"]),
            "La publicación Windows no corresponde al arranque y los puertos de este manifiesto.")
    return {"modo": "windows", "puente_sha256": fingerprint, "puente_utc": proof["utc"]}


def publish_access(packet, config, config_path, *, bridge=None):
    from lanzador_qa import Mount, locked

    match_product_mount(packet, config)
    remaining(config, None)
    state = Path(config["state_dir"])
    technical_path = state / TECHNICAL
    access_path = state / "qa-accesos-producto.json"
    handoff_path = state / "qa-navegador.json"
    with locked(state, write=True) as fd:
        technical = Mount(config, fd, config_path).precondition()
        publication = publication_proof(config, bridge, technical)
        old = private_json(technical_path, missing_ok=True)
        handoff = private_json(handoff_path, missing_ok=True)
        if (old and handoff and same_runtime(technical, old) and old.get("publicacion") == publication
                and handoff.get("titular") == packet["qa"]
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
            if publication is not None:
                technical["publicacion"] = publication
            publish(access_path, protected, fd)
            publish(technical_path, technical, fd)
            _, technical_sha = private_json(technical_path, with_digest=True)
            publish(handoff_path, {
                "version": VERSION, "admision": technical["admision"], "reparto_sha256": digest(packet),
                "entrega_utc": technical["entrega_utc"], "vence_utc": expiry,
                "titular": packet["qa"], "identity": technical["entorno"]["identity"], "contextos": contexts,
                "recibo_tecnico": str(technical_path), "recibo_tecnico_sha256": technical_sha,
                "manifiesto_sha256": technical.get("manifiesto_sha256"), "publicacion": publication,
                "referencia_privada": str(access_path),
            }, fd)
        _, technical_sha = private_json(technical_path, with_digest=True)
        return {"paquete_privado": str(handoff_path), "recibo_tecnico": str(technical_path),
                "sha256_recibo_tecnico": technical_sha, "publicacion": publication,
                "entrega_utc": technical["entrega_utc"], "vence_utc": technical["vence_utc"]}


def same_runtime(live, published):
    return (all(live.get(key) == published.get(key) for key in
                ("admision", "reparto_sha256", "manifiesto_sha256", "windows", "contextos", "semilla", "efectos"))
            and live.get("entorno", {}).get("identity") == published.get("entorno", {}).get("identity"))


def validate_product_receipts(packet, technical, browser, checked_at, *, partial=False):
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
    expected_contexts = set(packet["contextos"])
    require(set(contexts) == expected_contexts and isinstance(loads, dict) and loads.keys() <= expected_contexts
            and loads and (partial or set(loads) == expected_contexts),
            "Falta una primera carga exigida por el caso o llegó un contexto ajeno.")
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
                              "carga_utc": observed["carga_utc"], "sesion_navegador": session,
                              "solicitud_carga_ns": None if requested is None else useful - requested}
    last = max((row["carga_utc"] for row in measurements.values()), key=instant)
    return {**expected, "R": packet["R"], "I": technical["I"], "F": technical["F"],
            "entrega_utc": technical["entrega_utc"], "contextos_cargados": measurements,
            "cargas_utc": {key: row["carga_utc"] for key, row in measurements.items()},
            "ultima_carga_utc": last, "perfil": technical["perfil"], "fases": technical["fases"],
            "origen_evidencia": "ci" if navigator == "chromium-ci" else "navegador_titular",
            "duraciones_ns": {"R_I": i - r, "I_F": f - i, "publicacion_ultima_carga": instant(last) - sent}}


def receive_load(packet, config, config_path, log, receipt_path):
    """Acumula cargas separadas de la publicación vigente y certifica la última."""
    from admision_qa import TERMINALES, certify, events_for, ledger
    from lanzador_qa import Mount, locked

    match_product_mount(packet, config)
    require_comparable_clock(packet)
    receipt, receipt_sha = private_json(private_path(receipt_path), with_digest=True)
    require(isinstance(receipt.get("contextos"), dict) and len(receipt["contextos"]) == 1,
            "Entrega un contexto del navegador por evento.")
    context, row = next(iter(receipt["contextos"].items()))
    state = Path(config["state_dir"])
    with locked(state, write=True) as fd:
        technical, technical_sha = private_json(state / TECHNICAL, with_digest=True)
        require(technical.get("publicacion") and receipt.get("recibo_tecnico_sha256") == technical_sha
                and receipt.get("manifiesto_sha256") == technical.get("manifiesto_sha256"),
                "La carga difiere de la publicación vigente del manifiesto.")
        path = state / f"qa-cargas-{technical_sha}.json"
        saved = private_json(path, missing_ok=True) or {"contextos": {}}
        events = saved["contextos"]
        envelope = {key: receipt[key] for key in ("version", "admision", "titular", "navegador", "reparto_sha256",
                                                  "recibo_tecnico_sha256", "manifiesto_sha256")}
        require(saved.get("recibo", envelope) == envelope,
                "La carga difiere del titular o del cliente de la primera carga.")
        known = events.get(context)
        require(known is None or known["sha256"] == receipt_sha,
                "El contexto ya tiene un recibo diferente.")

        browser = {**envelope, "fuente": "recibos por contexto de QA titular",
                   "contextos": {**{key: event["contexto"] for key, event in events.items()}, context: row}}
        refs = {"tecnico": technical_sha, "navegador": digest(browser)}
        recorded = now()
        history = ledger(log, packet, recorded)
        delivery = history["entrega"]
        if known and delivery and delivery["evidencias"] == refs:
            return {"estado": "dev_listo", "entrega": delivery, "carga": known}

        require(not any(event["evento"] in TERMINALES for event in events_for(history, packet)),
                "La copia ya tiene un fallo, una parada o una devolución.")
        live = Mount(config, fd, config_path).precondition()
        require(same_runtime(live, technical), "La publicación difiere del arranque vigente.")
        validate_product_receipts(packet, technical, browser, now(), partial=True)
        accepted = known or {"sha256": receipt_sha, "registro_utc": recorded, "contexto": row}
        if known is None:
            events[context] = accepted
            publish(path, {"recibo": envelope, "contextos": events}, fd)
        pending = sorted(set(packet["contextos"]) - events.keys())
        if pending:
            return {"estado": "pendiente_de_cargas", "pendientes": pending, "carga": accepted}
        certified = certify(log, packet, technical, browser, refs, live)
        return {"estado": "dev_listo", "entrega": certified, "carga": accepted}
