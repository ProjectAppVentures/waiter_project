#!/usr/bin/env bash
# Publica el loopback de una copia de producto ya reservada por Estabilidad.
set -euo pipefail
umask 077

root="$(cd "$(dirname "$0")/../.." && pwd -P)"
mode="${1:-}"
shift || true

validar() {
  bash "$root/scripts/dev.sh" qa admision validar "$@"
}

fallar() {
  printf 'Entrada Windows QA: %s\n' "$1" >&2
  exit 2
}

if [[ "$mode" == validar ]]; then
  validar "$@"
  exit
fi

[[ "$mode" == publicar || "$mode" == retirar ]] || fallar 'Usa validar, publicar o retirar.'
[[ "$EUID" == 0 ]] || fallar 'Estabilidad debe operar el puente con su turno y la copia ya reservados.'
operator=dev-env
relay_uid=$(id -u "$operator")
relay_gid=$(id -g "$operator")
[[ "$relay_uid" != 0 && "$relay_gid" != 0 ]] || fallar 'El relay requiere su cuenta sin privilegios.'

if [[ "$mode" == publicar ]]; then
  plan=$(runuser -u "$operator" -- bash "$root/scripts/dev.sh" qa admision validar "$@")
  fields=$(printf '%s' "$plan" | python3 -c '
import json
import sys
plan = json.load(sys.stdin)
if plan["estado"] != "compatible" or plan["perfil"] != "caso-producto-qa":
    raise SystemExit("El puente requiere el contrato aprobado de un caso de producto.")
if plan["sistema"] != "wsl2":
    raise SystemExit("La publicación del puente requiere una copia WSL admitida.")
manifest = plan["manifiesto"]
route = manifest["selectores"]["puente_windows"]
binding = manifest["admision"]
ports = route["puertos"]
for value in (route["copia"], manifest["titular"], route["estado"], ports["frontend"], ports["api"], binding["sha"],
              route["central"], manifest["sha256"]):
    print(value)
')
  mapfile -t values <<< "$fields"
  [[ "${#values[@]}" == 8 ]] || fallar 'Faltan coordenadas del reparto.'
  mount_id="${values[0]}"
  owner="${values[1]}"
  state="${values[2]}"
  front="${values[3]}"
  api="${values[4]}"
  candidate="${values[5]}"
  central="${values[6]}"
  manifest_sha="${values[7]}"
  [[ "$manifest_sha" =~ ^[a-f0-9]{64}$ ]] || fallar 'Falta la huella del manifiesto propio.'
else
  [[ "$#" == 1 ]] || fallar 'Indica la copia exacta a retirar.'
  mount_id="$1"
fi

[[ "$mount_id" =~ ^[a-z0-9]+(-[a-z0-9]+)*$ && "${#mount_id}" -le 32 ]] ||
  fallar 'La copia requiere un identificador propio.'
reserved_state="/home/$operator/webapps/.wt/waiter_project/.qa-$mount_id"
if [[ "$mode" == retirar ]]; then state="$reserved_state"; fi
[[ "$state" == "$reserved_state" && -d "$state" && "$(realpath -- "$state")" == "$state" ]] ||
  fallar 'La copia admitida debe seguir en su directorio real.'
unit="waiter-$mount_id"
run="/run/$unit"
[[ -d "$run" && ! -L "$run" && "$(stat -c '%u' "$run")" == 0 &&
   -z "$(find "$run" -maxdepth 0 -perm /022 -print)" ]] || fallar 'Falta la reserva protegida del host.'
[[ -f "$state/owner" && ! -L "$state/owner" && -f "$run/owner" && ! -L "$run/owner" &&
   "$(stat -c '%u' "$run/owner")" == 0 && -z "$(find "$run/owner" -maxdepth 0 -perm /022 -print)" ]] ||
  fallar 'Faltan los testigos protegidos de titularidad.'
mount_owner=$(cat -- "$state/owner")
[[ "$mount_owner" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$ && "$mount_owner" == "$(cat -- "$run/owner")" ]] ||
  fallar 'La titularidad de la reserva y la copia difiere.'

exec 9>"$run/wt127-puente.lock"
flock -nx 9 || fallar 'Ya se está operando el puente de esta copia.'
receipt="$run/wt127-puente"
inside="$unit-ingreso-interno.service"
outside="$unit-ingreso-local.service"
channel="$state/ingreso-wt127"

if [[ "$mode" == retirar ]]; then
  [[ -f "$receipt" && ! -L "$receipt" ]] || fallar 'Falta la constancia de publicación propia.'
  read -r saved_owner front api saved_manifest saved_candidate < "$receipt"
  [[ "$saved_owner" == "$mount_owner" && "$front" =~ ^[0-9]+$ && "$api" =~ ^[0-9]+$ ]] ||
    fallar 'El recibo difiere de la reserva vigente.'
  [[ -z "$saved_manifest" || "$saved_manifest" =~ ^[a-f0-9]{64}$ ]] || fallar 'La huella de publicación difiere.'
  [[ -z "$saved_candidate" || "$saved_candidate" =~ ^[a-f0-9]{40}$ ]] || fallar 'El SHA de publicación difiere.'
  for service in "$outside" "$inside"; do
    if [[ "$(systemctl show "$service" -p LoadState --value)" == loaded ]]; then
      systemctl stop "$service"
    fi
    ! systemctl is-active --quiet "$service" || fallar 'Un componente del puente sigue activo.'
  done
  [[ -z "$(ss -ltnH "( sport = :$front or sport = :$api )")" ]] || fallar 'Un puerto sigue ocupado.'
  [[ ! -S "$channel/frontend.sock" && ! -S "$channel/api.sock" ]] || fallar 'Quedan sockets sin devolver.'
  printf '{"estado":"detenido","copia":"%s","utc":"%s","puertos":[%s,%s],"manifiesto_sha256":"%s","sha":"%s"}\n' \
    "$mount_id" "$(date -u +%FT%T.%NZ)" "$front" "$api" "$saved_manifest" "$saved_candidate"
  exit
fi

[[ "$owner" == "$mount_owner" && "$front" =~ ^[0-9]+$ && "$api" =~ ^[0-9]+$ ]] ||
  fallar 'La titularidad o los puertos difieren del reparto.'
[[ ! -e "$receipt" && ! -L "$receipt" ]] || fallar 'La copia ya tiene una publicación registrada.'
pid=$(systemctl show "$unit-engine.service" -p MainPID --value)
[[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 1 &&
   "$(readlink "/proc/$pid/ns/net")" != "$(readlink /proc/1/ns/net)" ]] ||
  fallar 'Falta la red privada del motor reservado.'
[[ -z "$(nsenter -t "$pid" -n -- ip -4 route show default)" &&
   -z "$(nsenter -t "$pid" -n -- ip -6 route show default)" ]] || fallar 'La red privada tiene una ruta por defecto.'
[[ -z "$(ss -ltnH "( sport = :$front or sport = :$api )")" ]] || fallar 'Un puerto Windows ya está ocupado.'
probe=(/usr/bin/nsenter -t "$pid" -n --setuid "$relay_uid" --setgid "$relay_gid"
       /usr/bin/curl --noproxy '*' --fail --silent --max-time 5 --max-filesize 65536)
front_identity=$("${probe[@]}" -H "Host: ${central#http://}" "http://127.0.0.1:$front/__waiter_qa/identity")
api_identity=$("${probe[@]}" "http://127.0.0.1:$api/api/health/")
printf '%s\n%s\n' "$front_identity" "$api_identity" | python3 -c '
import json
import sys
for component, raw in zip(("frontend", "api"), sys.stdin, strict=True):
    seen = json.loads(raw)
    identity = seen if component == "frontend" else seen.get("qa", {})
    if (identity.get("component"), identity.get("mount_id"), identity.get("sha")) != (component, *sys.argv[1:]):
        raise SystemExit("La identidad servida no corresponde al intento del puente.")
    if not (identity.get("boot_id") and identity.get("checkout_digest")):
        raise SystemExit("La copia no acredita su arranque vigente.")
' "$mount_id" "$candidate"

socat="$state/engine-bin/usr/bin/socat"
library="$state/engine-bin/usr/lib/x86_64-linux-gnu:$state/engine-bin/lib/x86_64-linux-gnu"
[[ -x "$socat" && ! -e "$channel" && ! -L "$channel" ]] || fallar 'Falta el relay cualificado o hay una publicación parcial.'
slice="waiter${mount_id//-/}.slice"
[[ "$(systemctl show "$slice" -p MemoryMax --value)" == 3221225472 ]] || fallar 'Falta el presupuesto de la copia.'
install -d -m 0700 -o "$operator" -g "$operator" "$channel"
inside_started=false
outside_started=false
cleanup() {
  if [[ "$outside_started" == true ]]; then systemctl stop "$outside" || true; fi
  if [[ "$inside_started" == true ]]; then systemctl stop "$inside" || true; fi
  rmdir -- "$channel" 2>/dev/null || true
}
trap cleanup EXIT

# El cambio de cuenta ocurre antes de que el relay reciba las bibliotecas de la copia.
systemd-run --quiet --unit "$inside" --slice="$slice" --property=TimeoutStopSec=6s \
  --property='UnsetEnvironment=LD_LIBRARY_PATH LD_PRELOAD LD_AUDIT' \
  /usr/bin/env -i /usr/bin/nsenter -t "$pid" -n -m --setuid "$relay_uid" --setgid "$relay_gid" \
  /usr/bin/env -i "LD_LIBRARY_PATH=$library" /bin/bash -c '
  set -eu
  "$1" "UNIX-LISTEN:$2/frontend.sock,mode=0600,unlink-close=1,fork" "TCP4:127.0.0.1:$3" &
  "$1" "UNIX-LISTEN:$2/api.sock,mode=0600,unlink-close=1,fork" "TCP4:127.0.0.1:$4" &
  wait -n
' relay "$socat" "$channel" "$front" "$api" 9>&-
inside_started=true
for attempt in {1..20}; do
  if [[ -S "$channel/frontend.sock" && -S "$channel/api.sock" ]]; then break; fi
  sleep .2
done
[[ -S "$channel/frontend.sock" && -S "$channel/api.sock" &&
   -z "$(ss -ltnH "( sport = :$front or sport = :$api )")" ]] ||
  fallar 'El relay interno quedó incompleto o apareció otro listener.'
systemd-run --quiet --unit "$outside" --slice="$slice" --uid="$operator" --gid="$operator" \
  --property=TimeoutStopSec=6s /usr/bin/env -i "LD_LIBRARY_PATH=$library" /bin/bash -c '
  set -eu
  "$1" "TCP4-LISTEN:$3,bind=127.0.0.1,reuseaddr,fork" "UNIX-CONNECT:$2/frontend.sock" &
  "$1" "TCP4-LISTEN:$4,bind=127.0.0.1,reuseaddr,fork" "UNIX-CONNECT:$2/api.sock" &
  wait -n
' relay "$socat" "$channel" "$front" "$api" 9>&-
outside_started=true
loopback_ready() {
  ss -ltnH4 "( sport = :$1 )" | awk -v addr="127.0.0.1:$1" '$4 == addr { seen = 1 } END { exit !seen }'
}
for attempt in {1..20}; do
  if loopback_ready "$front" && loopback_ready "$api"; then break; fi
  sleep .2
done
loopback_ready "$front" && loopback_ready "$api" ||
  fallar 'Faltan los listeners loopback de la copia.'
systemctl is-active --quiet "$inside"
systemctl is-active --quiet "$outside"
printf '%s %s %s %s %s\n' "$owner" "$front" "$api" "$manifest_sha" "$candidate" > "$receipt"
trap - EXIT
printf '{"estado":"publicado","copia":"%s","sha":"%s","utc":"%s","puertos":[%s,%s],"manifiesto_sha256":"%s"}\n' \
  "$mount_id" "$candidate" "$(date -u +%FT%T.%NZ)" "$front" "$api" "$manifest_sha"
