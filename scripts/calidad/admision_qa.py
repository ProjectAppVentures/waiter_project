"""Coteja los recibos del reparto técnico de Waiter y registra su primera entrega válida."""
import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True
from lanzador_qa import Mount, load_mount_config, locked
from recursos_qa import now
from seed_perfil_qa import (ADMISSION_PROFILE, PRODUCT_PROFILE, ProfileError, lock_state, matches, private_json,
                            private_path, publish, require)

CONTEXTS = ("mesero", "comensal")
TESTIGOS = ("otra_mesa", "otra_sede", "otra_organizacion")
EFECTOS = {"calls", "payments", "payment_attempts", "courses", "mail"}
EVENTOS = ("D", "I", "F", "preparacion_inicio", "preparacion_fin", "fallo", "reintento",
           "primer_acto_tecnico", "fin_uso", "parada", "devolucion")
ATTACHMENTS = ("tecnico", "navegador")
TERMINALES = {"fallo", "parada", "devolucion"}
CONTEXT_FIELDS = {"mesero": ("usuario", "rol", "organizacion", "sede_slug"),
                  "comensal": ("rol", "organizacion", "sede_slug", "mesa_numero")}
NANO = 10 ** 9


def instant(value):
    stamp = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(?:Z|\+00:00)",
                         value or "") if isinstance(value, str) else None
    require(stamp, "Falta una marca UTC verificable.")
    seconds, fraction = stamp.groups()
    try:
        offset = datetime.fromisoformat(seconds + "+00:00") - datetime(1970, 1, 1, tzinfo=timezone.utc)
    except ValueError:
        raise ProfileError("La hora UTC declarada no existe.") from None
    return offset // timedelta(seconds=1) * NANO + int((fraction or "").ljust(9, "0"))


def binding(packet):
    from contrato_admision_qa import product_packet

    keys = ("reparto", "intento", "copia", "sha")
    if product_packet(packet):
        keys += ("caso",)
    return {key: packet[key] for key in keys}


def validate_receipts(packet, technical, browser, checked_at):
    from contrato_admision_qa import product_packet
    if product_packet(packet):
        from entrega_admision_qa import validate_product_receipts
        return validate_product_receipts(packet, technical, browser, checked_at)
    expected = binding(packet)
    require(technical.get("admision") == expected and browser.get("admision") == expected,
            "Las evidencias pertenecen a otro reparto, intento, copia o SHA.")
    require(technical.get("estado") == "pendiente_de_lectura_en_cliente"
            and technical.get("emisor") == packet["estabilidad"] and browser.get("titular") == packet["qa"]
            and browser.get("navegador") in {"integrado", "chrome-qa"} and browser.get("fuente"),
            "Se requiere el recibo de Estabilidad y el del navegador titular de QA.")
    runtime = technical.get("entorno", {})
    identity = runtime.get("identity", {})
    require(runtime.get("copia") == expected["copia"] and runtime.get("sha") == expected["sha"]
            and set(identity) == {"frontend", "api"} and browser.get("identity") == identity
            and all(row.get("component") == name and row.get("mount_id") == expected["copia"]
                    and row.get("sha") == expected["sha"] and row.get("boot_id") and row.get("checkout_digest")
                    for name, row in identity.items()),
            "La identidad servida o el arranque de FE/API difiere de la copia.")
    contexts = technical.get("contextos", {})
    readings = browser.get("contextos", {})
    require(set(contexts) == set(readings) == set(CONTEXTS),
            "Falta la primera carga de Salón o de la visita QR.")
    waiter, diner = (contexts[key] for key in CONTEXTS)
    require(waiter.get("rol") == "waiter" and waiter.get("permiso") == "serve_orders" and waiter.get("turno")
            and diner.get("rol") == "comensal" and diner.get("visita") and diner.get("mesa")
            and diner.get("pedido") and diner.get("estado") == "pendiente_pago"
            and waiter.get("actor") and waiter.get("organizacion") and waiter.get("sede") and waiter.get("pos_id")
            and (waiter.get("mesa"), waiter.get("pedido")) == (diner["mesa"], diner["pedido"])
            and (waiter["organizacion"], waiter["sede"]) == (diner.get("organizacion"), diner.get("sede"))
            and waiter.get("origen") and diner.get("origen") and waiter["origen"] != diner["origen"],
            "Ambos contextos deben acreditar el mismo pedido y mesa del mesero y la visita de su sede.")
    planned = {key: {field: contexts[key].get(field) for field in fields}
               for key, fields in CONTEXT_FIELDS.items()}
    require(packet.get("contextos") == planned and all(value for row in planned.values() for value in row.values())
            and packet.get("origenes") == {"pos": waiter["origen"], "menu": diner["origen"],
                                          "api": runtime.get("origins", {}).get("api")}
            and packet["origenes"]["api"],
            "Los actores, las sedes o los orígenes del paquete difieren de los servidos.")
    require(all(readings[key].get("contexto") == contexts[key] for key in CONTEXTS),
            "El actor, rol, origen, sede, turno, visita o pedido del navegador difiere del recibo técnico.")
    require(browser.get("testigos") == dict.fromkeys(TESTIGOS, 404),
            "Falta el rechazo esperado para otra mesa, sede u organización.")
    for effects in (technical.get("efectos", {}), browser.get("efectos", {})):
        require(set(effects) == EFECTOS and all(type(n) is int and n == 0 for n in effects.values()),
                "Los controles requieren cero llamadas, cobros, comandas y salidas.")

    marks = {key: (packet if key == "R" else technical).get(key) for key in ("R", "I", "F")}
    r, i, f = (instant(marks[key]) for key in ("R", "I", "F"))
    last = instant(checked_at)
    offered = instant(technical.get("entrega_utc"))
    loads = {key: readings[key].get("carga_utc") for key in CONTEXTS}
    require(r <= i <= f <= offered <= last and all(f <= instant(t) <= last for t in loads.values()),
            "La secuencia de entrega, datos y primera carga tiene marcas incoherentes.")
    return {
        **expected, **marks, "entrega_utc": technical["entrega_utc"], "cargas_utc": loads,
        "duraciones_ns": {"R_I": i - r, "I_F": f - i},
    }


def mark_delivery(result, issued_at):
    end = instant(issued_at)
    elapsed = end - instant(result["R"])
    result["duraciones_ns"]["F_L"] = end - instant(result["F"])
    if "ultima_carga_utc" in result:
        result["duraciones_ns"]["ultima_carga_L"] = end - instant(result["ultima_carga_utc"])
    threshold = 300
    if "origen_evidencia" in result:
        threshold = 360
        result["bajo_300_s"] = elapsed < 300 * NANO
    result.update(L=issued_at, duracion_ns=elapsed,
                  resultado="cumplido" if elapsed < threshold * NANO else "fuera_de_meta")


def event(packet, name, when, source, recorded):
    return {**binding(packet), "evento": name, "hecho_utc": when, "fuente": source, "registro_utc": recorded}


def ledger(path, packet, recorded):
    require(instant(packet.get("R")) <= instant(recorded) and packet.get("fuente"),
            "El reparto requiere su sello nativo efectivo.")
    from contrato_admision_qa import product_packet

    case = packet.get("caso") if product_packet(packet) else None
    state = private_json(path, missing_ok=True)
    if state is None:
        require(not packet.get("reintento_de"), "El reintento requiere el registro del intento anterior.")
        return {"version": 1, "reparto": packet["reparto"], "R": packet["R"],
                "eventos": [event(packet, "R", packet["R"], packet["fuente"], recorded)], "entrega": None,
                **({"caso": case} if case else {})}
    require(state.get("version") == 1 and state.get("reparto") == packet["reparto"] and state.get("R") == packet["R"]
            and state.get("caso") == case
            and state["eventos"][0]["fuente"] == packet["fuente"],
            "El registro conserva el reparto y el sello R originales.")
    return state


def events_for(state, packet):
    keys = binding(packet)
    return [row for row in state["eventos"] if all(row[key] == value for key, value in keys.items())]


def initial_timing(state, result):
    first_attempt = state["eventos"][0]["intento"]
    known = [row["hecho_utc"] for row in state["eventos"]
             if row["evento"] == "I" and row["intento"] == first_attempt]
    result["I_del_intento_admitido"] = result["I"]
    if result["intento"] == first_attempt:
        known.append(result["I"])
    else:
        require(all(instant(t) <= instant(result["I"]) for t in known),
                "La primera acción del reparto debe anteceder al inicio del intento admitido.")
    result["I"] = min(known, key=instant) if known else None
    first = instant(result["I"]) if result["I"] else None
    result["duraciones_ns"].update(
        R_I=first - instant(result["R"]) if first is not None else None,
        I_F=instant(result["F"]) - first if first is not None else None,
    )


def record_event(path, packet, name, when, source):
    require(name in EVENTOS and isinstance(source, str) and 0 < len(source) <= 512,
            "Falta el tipo de evento o su referencia verificable.")
    recorded = now()
    require(instant(when) <= instant(recorded), "El evento todavía no ocurrió.")
    relation = instant(when) - instant(packet["R"])
    require(relation <= 0 if name in {"D", "preparacion_inicio", "preparacion_fin"} else relation >= 0,
            "El evento no corresponde a su tramo del reloj del reparto.")
    with lock_state(path.parent, write=True) as fd:
        state = ledger(path, packet, recorded)
        previous = packet.get("reintento_de")
        if not events_for(state, packet):
            require(name == "reintento" and previous and previous != packet["intento"]
                    and not any(row["intento"] == packet["intento"] for row in state["eventos"])
                    and any(row["intento"] == previous and row["evento"] == "fallo" for row in state["eventos"]),
                    "Un nuevo intento requiere el fallo y la referencia del intento anterior.")
        row = event(packet, name, when, source, recorded)
        if previous and name == "reintento":
            require(any(old["intento"] == previous and old["evento"] == "fallo"
                        and instant(old["hecho_utc"]) <= instant(when) for old in state["eventos"]),
                    "El reintento debe seguir al fallo documentado.")
            row["reintento_de"] = previous
        if name == "primer_acto_tecnico":
            delivery = state["entrega"]
            require(delivery and all(delivery[key] == value for key, value in binding(packet).items())
                    and instant(when) >= instant(delivery["L"])
                    and not any(old["evento"] in TERMINALES and instant(old["hecho_utc"]) <= instant(when)
                                for old in events_for(state, packet)),
                    "El primer acto requiere una entrega válida y una copia vigente en su hora real.")
            row["desde_reparto_ns"] = instant(when) - instant(packet["R"])
            row["desde_dev_listo_ns"] = instant(when) - instant(delivery["L"])
        facts = {key: value for key, value in row.items() if key != "registro_utc"}
        existing = next((old for old in state["eventos"] if all(old.get(k) == v for k, v in facts.items())), None)
        if existing is not None:
            return existing
        if name == "primer_acto_tecnico":
            require(not any(old["evento"] == name for old in events_for(state, packet)),
                    "El primer acto técnico ya tiene una hora acreditada.")
        state["eventos"].append(row)
        publish(path, state, fd)
        return row


def certify(path, packet, technical, browser, refs, live):
    require(set(refs) == set(ATTACHMENTS) and all(matches(v, r"[a-f0-9]{64}", 64) for v in refs.values()),
            "Se requieren las huellas de ambas evidencias.")
    with lock_state(path.parent, write=True) as fd:
        recorded = now()
        state = ledger(path, packet, recorded)
        require(events_for(state, packet), "Falta registrar el reintento con el reparto original.")
        current = events_for(state, packet)
        require(not any(row["evento"] in TERMINALES for row in current),
                "El intento ya tiene un fallo, parada o devolución. Se requiere un intento vigente.")
        require(live.get("admision") == binding(packet) and
                all(live.get(k) == technical.get(k) for k in ("contextos", "semilla", "efectos"))
                and live.get("entorno", {}).get("identity") == technical.get("entorno", {}).get("identity")
                and live.get("reparto_sha256") == technical.get("reparto_sha256")
                and live.get("manifiesto_sha256") == technical.get("manifiesto_sha256")
                and live.get("windows") == technical.get("windows")
                and instant(technical.get("entrega_utc")) <= instant(live.get("entrega_utc")) <= instant(recorded),
                "Los recibos no pertenecen al arranque vigente o cambió su contexto.")
        previous = state["entrega"]
        if previous is not None:
            expected = binding(packet)
            if all(previous.get(key) == value for key, value in expected.items()):
                require(previous["evidencias"] == refs, "La primera entrega conserva sus propias evidencias.")
                return previous
            require("caso" in expected and any(row["evento"] == "reintento" for row in current)
                    and any(row["evento"] == "devolucion" and row["intento"] == previous["intento"]
                            for row in state["eventos"]),
                    "La primera entrega sólo se sustituye por un reintento acreditado tras la devolución.")
            state.setdefault("entregas_anteriores", []).append(previous)
        result = validate_receipts(packet, technical, browser, recorded)
        result["vigencia_utc"] = live["entrega_utc"]
        for phase in ("I", "F"):
            if not any(row["evento"] == phase and row["hecho_utc"] == result[phase] for row in current):
                state["eventos"].append(event(packet, phase, result[phase], refs["tecnico"], recorded))
        initial_timing(state, result)
        for context, when in result["cargas_utc"].items():
            state["eventos"].append({**event(packet, "carga_titular", when, refs["navegador"], recorded),
                                    "contexto": context})
        issued_at = now()
        require(instant(issued_at) >= instant(recorded), "El reloj retrocedió durante la comprobación de la entrega.")
        if "vence_utc" in technical and "origen_evidencia" in result:
            require(instant(issued_at) <= instant(technical["vence_utc"]), "El acceso venció antes de certificar L.")
        mark_delivery(result, issued_at)
        state["eventos"].append(event(packet, "L", issued_at, refs, issued_at))
        state["entrega"] = {**result, "evidencias": refs}
        publish(path, state, fd)
        return state["entrega"]


def load_packet(path):
    from contrato_admision_qa import CASES, VERSION, product_packet

    packet = private_json(private_path(path))
    require(("version" not in packet and packet.get("caso", "WT-124") == "WT-124")
            or (type(packet.get("version")) is int and packet["version"] == 1 and packet.get("caso", "WT-124") == "WT-124")
            or (product_packet(packet) and isinstance(packet.get("caso"), str) and packet["caso"] in CASES),
            f"El ID real requiere la receta WT-124 o un contrato de producto versión {VERSION}.")
    fields = ("reparto", "intento", "copia", "sha", "R", "fuente", "qa", "estabilidad", "pr",
              "modalidad", "guion", "criterio", "contextos", "datos", "origenes", "reserva",
              "dependencias", "primer_acto", "devolucion")
    require(all(packet.get(key) for key in fields) and matches(packet.get("sha"), r"[a-f0-9]{40}", 40)
            and packet["modalidad"] in {"frio", "reuso", "recuperacion"},
            "El reparto único carece de campos concretos del ensayo.")
    for key in ("reparto", "intento", "copia", "qa", "estabilidad"):
        require(matches(packet[key], r"[A-Za-z0-9][A-Za-z0-9._-]*", 80),
                "El reparto requiere identificadores de copia, intento y titulares.")
    return packet


def load_resources(packet, requested):
    reference = packet.get("recursos")
    require(isinstance(reference, dict) and reference.get("ruta") and reference.get("sha") == packet["sha"]
            and matches(reference.get("sha256"), r"[a-f0-9]{64}", 64),
            "El reparto debe nominar la ruta, huella y SHA de los recursos.")
    nominated = private_path(reference["ruta"])
    if requested is not None:
        require(private_path(requested.absolute()) == nominated, "La ruta de recursos difiere de la nominada.")
    return private_json(nominated, expected_sha256=reference["sha256"], with_digest=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("anotar", "certificar", "devolver", "preparar-copia", "preparar-base", "entregar-accesos",
                   "recibir-carga", "validar"):
        sub = commands.add_parser(action)
        sub.add_argument("--reparto", required=True, type=Path)
        if action not in {"entregar-accesos", "validar"}:
            sub.add_argument("--registro", required=True, type=Path)
        if action in {"preparar-copia", "preparar-base", "validar"}:
            sub.add_argument("--recursos", type=Path)
        elif action == "entregar-accesos":
            sub.add_argument("--config", required=True, type=Path)
            sub.add_argument("--puente", type=Path)
        elif action in {"devolver", "recibir-carga"}:
            sub.add_argument("--config", required=True, type=Path)
            sub.add_argument("--recibo", required=True, type=Path)
            if action == "devolver":
                sub.add_argument("--medicion-previa", type=Path)
                sub.add_argument("--saldo", type=Path)
        elif action == "anotar":
            sub.add_argument("--evento", choices=EVENTOS, required=True)
            sub.add_argument("--utc", required=True)
            sub.add_argument("--fuente", required=True)
        else:
            sub.add_argument("--config", required=True, type=Path)
            sub.add_argument("--tecnico", required=True, type=Path)
            sub.add_argument("--navegador", required=True, type=Path)
    args = parser.parse_args()
    try:
        from contrato_admision_qa import product_packet, require_comparable_clock

        packet = load_packet(args.reparto.absolute())
        if product_packet(packet) and args.action in {"validar", "preparar-copia", "preparar-base"}:
            require_comparable_clock(packet)
        log = private_path(args.registro.absolute()) if hasattr(args, "registro") else None
        if args.action == "validar":
            from contrato_admision_qa import digest
            from receta_admision_qa import preflight_config

            resources, resources_sha = load_resources(packet, args.recursos)
            docker_proof = {}
            config = preflight_config(packet, resources, resources_sha, docker_proof=docker_proof)
            result = {"estado": "compatible", "admision": binding(packet), "perfil": config["profile"],
                      "reparto_sha256": digest(packet), "recursos_sha256": resources_sha,
                      "estado_copia": config["state_dir"], "titular": config["owner"],
                      "sistema": config["qualification"]["system"],
                      "origen_central": config["origins"]["central"], "windows": config["admission"].get("windows")}
            if docker_proof:
                result["cliente_docker"] = docker_proof
            if "manifest" in config["admission"]:
                result["manifiesto"] = config["admission"]["manifest"]
        elif args.action in {"preparar-copia", "preparar-base"}:
            from receta_admision_qa import prepare_template, start_copy

            source = f"{args.action}: comprobación de los recursos reservados"
            record_event(log, packet, "I", now(), source)
            resources, digest = load_resources(packet, args.recursos)
            prepare = prepare_template if args.action == "preparar-base" else start_copy
            result = prepare(packet, resources, digest)
        elif args.action == "entregar-accesos":
            from receta_admision_qa import access_handoff

            bridge = private_path(args.puente.absolute()) if args.puente else None
            result = access_handoff(packet, private_path(args.config.absolute()), bridge=bridge)
        elif args.action == "recibir-carga":
            from entrega_admision_qa import receive_load

            config_path = private_path(args.config.absolute())
            result = receive_load(packet, load_mount_config(config_path), config_path, log, args.recibo.absolute())
        elif args.action == "devolver":
            from devolucion_admision_qa import return_product

            config_path = private_path(args.config.absolute())
            measurement = private_path(args.medicion_previa.absolute()) if args.medicion_previa else None
            balance = private_path(args.saldo.absolute()) if args.saldo else None
            result = return_product(packet, load_mount_config(config_path, check_runtime=False), config_path, log,
                                    private_path(args.recibo.absolute()), measurement_path=measurement,
                                    balance_path=balance)
        elif args.action == "anotar":
            result = record_event(log, packet, args.evento, args.utc, args.fuente)
        else:
            require_comparable_clock(packet)
            technical, technical_sha = private_json(private_path(args.tecnico.absolute()), with_digest=True)
            browser, browser_sha = private_json(private_path(args.navegador.absolute()), with_digest=True)
            config = load_mount_config(private_path(args.config.absolute()))
            from contrato_admision_qa import match_product_mount
            if product_packet(packet):
                match_product_mount(packet, config)
            else:
                require(config.get("profile") == ADMISSION_PROFILE, "Se requiere el montaje propio del ensayo WT-124.")
            with locked(Path(config["state_dir"]), write=False) as fd:
                live = Mount(config, fd, args.config.absolute()).precondition()
                result = certify(log, packet, technical, browser, {"tecnico": technical_sha, "navegador": browser_sha},
                                 live)
    except (ProfileError, OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        diagnostic = str(error) if isinstance(error, ProfileError) else "El expediente privado no es válido."
        print(f"Admisión QA: {diagnostic}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
