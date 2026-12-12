"""Verifica el inventario y lee los IDs de pases del perfil ficticio para M-01."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seed_perfil_qa import ProfileError, load_config, run_profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--perfil", required=True, type=Path)
    args = parser.parse_args()
    try:
        config = load_config(args.perfil)
        # La verificación deja la conexión en el esquema aislado que acaba de cotejar.
        resultado, _ = run_profile(config, "verify")
        from accounts.models import LoginPass

        ids = list(LoginPass.objects.order_by("pk").values_list("pk", flat=True))
    except ProfileError as exc:
        print(f"Perfil QA: {exc}", file=sys.stderr)
        return 2
    except (Exception, SystemExit) as exc:
        print(f"M-01: falló la lectura del perfil ficticio ({type(exc).__name__}).", file=sys.stderr)
        return 1

    print(json.dumps({
        "resultado": resultado, "copia": config["mount_id"], "sha": config["sha"],
        "pases": {"cantidad": len(ids), "ids": ids},
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
