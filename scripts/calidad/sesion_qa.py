"""Emite y resuelve referencias de sesión para el runner de una copia QA acreditada."""

import argparse
import json
import secrets
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
from lanzador_qa import Mount, load_mount_config, locked
from recursos_qa import expected_identity
from seed_perfil_qa import (
    ADMISSION_PROFILE,
    MANIFEST,
    RESTORE_PROFILE,
    RESTORE_PROFILES,
    ProfileError,
    matches,
    private_json,
    publish,
    require,
)

DESTINOS = {"owner": "/organizacion", "admin": "/dashboard", "cashier": "/caja", "waiter": "/caja"}
PROPOSITOS = ("preparacion", "login", "registro", "recuperacion", "cambio-sesion", "cambio-permisos")
MAX_VIGENCIA = 900


def referencia_path(directory, reference):
    require(matches(reference, r"[a-f0-9]{48}", 48), "Identificador de referencia inválido.")
    return directory / f"sesion-qa-{reference}.json"


def vinculo(mount):
    config = mount.config
    require(mount.receipt is not None and mount.receipt.get("state") == "listo",
            "Se requiere un montaje QA DEV listo y acreditado.")
    return {
        "mount_id": config["mount_id"], "sha": config["sha"], "owner": config["owner"],
        "central": config["origins"]["central"],
        "identity": {name: expected_identity(mount.registered_service(name)) for name in ("frontend", "api")},
    }


def alcance(config, inventory, selection):
    actor = selection["actor"]
    site_id = selection["site"]
    if actor is None:
        require(selection["purpose"] != "preparacion" and site_id is None,
                "Una sesión requiere un actor ficticio y su alcance.")
        return {"kind": "public", "origin": config["origins"]["central"]}

    person = inventory["actors"].get(actor)
    if person is not None:
        permissions = person["permissions"]
        site = next((row for row in inventory["restaurants"] if row["id"] == site_id), None)
        require(person["active"] and person["activated"] and site and site["active"]
                and site["organization_id"] == person["organization_id"] and str(site_id) in permissions,
                "La sede indicada no es elegible para el actor de la organización.")
        org = person["organization"]
        scope = {
            "kind": "organization", "origin": config["origins"]["organizations"][org],
            "org": org, "org_id": person["organization_id"], "site": {"id": site_id, "name": site["name"]},
            "eligible": sorted(map(int, permissions)), "assigned": person["assigned"],
            "id": person["id"], "role": person["role"], "landing": person.get("landing") or DESTINOS[person["role"]],
            "permissions": permissions[str(site_id)],
        }
        if config["profile"] in RESTORE_PROFILES:
            retoma = inventory["retoma"]
            shift = retoma["shift"]
            require(
                person["id"] == retoma["actor_id"] and site["cash"] == "abierta"
                and site_id == retoma["tables"]["principal"]["site_id"] and type(shift) is int and shift > 0,
                "El turno restaurado no corresponde al mesero y la sede acreditados.",
            )
            scope["open_shift_id"] = shift
        return scope

    person = inventory.get("platform", {}).get(actor)
    require(person is not None and site_id is None, "Se requiere el operador de plataforma sin sede.")
    return {
        "kind": "platform", "origin": config["origins"]["platform"], "landing": "/platform",
        "id": person["id"], "role": person["role"], "permissions": {"reads": ["organizations", "team"]},
    }


def validar_seleccion(selection, scope):
    view = selection["view"]
    require(matches(view, r"/(?:[a-z0-9-]+(?:/[a-z0-9-]+)*)?", 180),
            "La vista debe ser una ruta de pantalla del origen acreditado.")
    if selection["purpose"] == "preparacion":
        root = view.split("/")[1]
        require(root not in {"api", "experience", "login", "entrar", "diner"}
                and (root == "platform") == (scope["kind"] == "platform"),
                "La vista no corresponde al ámbito de la sesión.")


def resolver(args, mount, context):
    record = private_json(referencia_path(mount.directory, sys.stdin.read(49)), missing_ok=True)
    require(record is not None, "Referencia privada ausente en este montaje.")
    now = int(time.time())
    require(type(record.get("expires_at")) is int and now < record["expires_at"] <= now + MAX_VIGENCIA,
            "Referencia de sesión vencida o con vigencia inválida.")
    require(record.get("version") == 1 and record.get("context") == context
            and record.get("case") == args.caso and record.get("attempt") == args.intento,
            "Referencia ajena al montaje, arranque, caso o intento.")
    return record


def ejecutar(args):
    require(matches(args.caso, r"[A-Za-z0-9][A-Za-z0-9._-]*", 80)
            and matches(args.intento, r"[A-Za-z0-9][A-Za-z0-9._-]*", 80),
            "Falta identificar el caso y el intento.")
    config = load_mount_config(args.config)
    directory = Path(config["state_dir"])
    with locked(directory, write=args.action == "emitir") as fd:
        mount = Mount(config, fd, args.config.absolute())
        context = vinculo(mount)
        if args.action == "resolver":
            record = resolver(args, mount, context)
            selection = record["selection"]
        else:
            require(0 < args.segundos <= MAX_VIGENCIA, "La vigencia debe ser de uno a 900 segundos.")
            selection = {"actor": args.actor, "site": args.sede, "purpose": args.proposito, "view": args.vista}

        # status verifica copia, proxy, procesos, MySQL y el inventario del perfil.
        require(mount.status() == "listo", "El montaje QA DEV dejó de estar disponible.")
        manifest = private_json(directory / MANIFEST)
        if config["profile"] == RESTORE_PROFILE:
            require(args.caso == manifest["snapshot"]["case"], "La referencia requiere el caso del respaldo restaurado.")
        if config["profile"] == ADMISSION_PROFILE:
            require(args.caso == "WT-124" and args.intento == config["admission"]["intento"],
                    "La referencia requiere el intento exacto de la admisión.")
        scope = alcance(config, manifest["inventory"], selection)
        validar_seleccion(selection, scope)
        if args.action == "emitir":
            reference = secrets.token_hex(24)
            expires = int(time.time()) + args.segundos
            publish(referencia_path(directory, reference), {
                "version": 1, "expires_at": expires, "context": context, "case": args.caso,
                "attempt": args.intento, "selection": selection, "scope": scope,
            }, fd)
            return {"referencia": reference, "expires_at": expires}

        require(scope == record["scope"], "Cambió el alcance acreditado de la referencia.")
        require(record["expires_at"] > int(time.time()), "Referencia de sesión vencida.")
        return {**record, "credentials_ref": config["credentials_ref"]
                if selection["purpose"] == "preparacion" else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    emit = commands.add_parser("emitir")
    resolve = commands.add_parser("resolver")
    for command in (emit, resolve):
        command.add_argument("--config", type=Path, required=True)
        command.add_argument("--caso", required=True)
        command.add_argument("--intento", required=True)
    emit.add_argument("--actor")
    emit.add_argument("--sede", type=int)
    emit.add_argument("--vista", required=True)
    emit.add_argument("--proposito", choices=PROPOSITOS, required=True)
    emit.add_argument("--segundos", type=int, default=MAX_VIGENCIA)
    args = parser.parse_args()
    try:
        print(json.dumps(ejecutar(args), ensure_ascii=False))
        return 0
    except ProfileError as exc:
        print(f"Sesión QA: {exc}", file=sys.stderr)
        return 2
    except (Exception, KeyboardInterrupt):
        print("Sesión QA: falló la operación. Revisa la referencia y el estado privado de la copia.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
