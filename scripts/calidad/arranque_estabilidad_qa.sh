#!/usr/bin/env bash
# Valida o ejecuta la preparación del reparto ordinario con la receta del repositorio.
set -euo pipefail
umask 077
root="$(cd "$(dirname "$0")/../.." && pwd -P)"
if [[ "${1:-}" == sellar-red ]]; then
  shift
  exec /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/python3 -I -B "$root/scripts/calidad/red_estabilidad_qa.py" "$@"
fi
exec bash "$root/scripts/dev.sh" qa entorno "$@"
