#!/usr/bin/env bash
# Valida o ejecuta la preparación del reparto ordinario con la receta del repositorio.
set -euo pipefail
umask 077
root="$(cd "$(dirname "$0")/../.." && pwd -P)"
exec bash "$root/scripts/dev.sh" qa entorno "$@"
