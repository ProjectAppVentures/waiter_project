"""Pertenencia de procesos y lecturas HTTP para el lanzador QA en Linux."""

import hashlib
import http.client
import json
import os
import signal
import socket
import stat
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from seed_perfil_qa import ProfileError, capture, remaining, require

PROC = Path("/proc")
IDENTITY_PATH = "/__waiter_qa/identity"
STOP_TIMEOUT = 15


def now():
    return datetime.now(timezone.utc).isoformat()


def host_boot():
    return (PROC / "sys/kernel/random/boot_id").read_text().strip()


def process(pid):
    try:
        directory = PROC / str(pid)
        fields = (directory / "stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        return {"pid": pid, "group": int(fields[2]), "session": int(fields[3]), "start_ticks": int(fields[19]),
                "uid": directory.stat().st_uid, "cwd": os.readlink(directory / "cwd")}
    except (OSError, ValueError, IndexError):
        return None


def listening(port):
    sockets = {}
    for table in ("tcp", "tcp6"):
        path = PROC / "net" / table
        if table == "tcp6" and not path.exists():
            continue
        for line in path.read_text().splitlines()[1:]:
            fields = line.split()
            address, number = fields[1].split(":")
            if fields[3] == "0A" and int(number, 16) == port:
                sockets[fields[9]] = address
    return sockets


def port_occupied(port):
    if listening(port):
        return True
    # Un puerto publicado por Docker puede estar redirigido por NAT sin un socket en /proc/net/tcp.
    with socket.socket() as probe:
        probe.settimeout(0.3)
        connected = probe.connect_ex(("127.0.0.1", port)) == 0
        return connected and probe.getsockname() != probe.getpeername()


def owned_members(service):
    if service["host_boot"] != host_boot():
        return []
    anchors = (service["leader"], service.get("listener"))
    anchor = next((row for row in anchors if row and row["uid"] == os.geteuid() and process(row["pid"]) == row), None)
    if not anchor:
        return []
    members = (process(int(entry.name)) for entry in PROC.iterdir() if entry.name.isdecimal())
    own = [row for row in members if row and row["uid"] == anchor["uid"] and row["group"] == anchor["group"]
           and row["session"] == anchor["session"]]
    return own if process(anchor["pid"]) == anchor else []


def service_listener(service):
    sockets = listening(service["port"])
    if not sockets:
        return None
    component = service["runtime"]["component"]
    require(list(sockets.values()) == ["0100007F"], f"El listener de {component} no está aislado en loopback.")
    inode = next(iter(sockets))
    for member in owned_members(service):
        directory = PROC / str(member["pid"]) / "fd"
        try:
            fd_names = list(directory.iterdir())
        except OSError:
            continue
        for fd in fd_names:
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target == f"socket:[{inode}]" and member["cwd"] == service["cwd"] and process(member["pid"]) == member:
                return member, inode
    raise ProfileError(f"El listener de {component} pertenece a otro proceso.")


def native_storage(paths, system):
    kernel = os.uname()
    require(kernel.sysname == "Linux" and (("wsl2" in kernel.release.lower()) == (system == "wsl2")),
            "El runtime no coincide con el sistema declarado para la cualificación.")
    filesystems = {}
    for name, path in paths.items():
        try:
            effective = path.resolve(strict=True)
        except OSError:
            raise ProfileError(f"Falta el almacenamiento de {name} de la copia.") from None
        kind = capture(["findmnt", "-nro", "FSTYPE", "--target", str(effective)]).strip()
        require(kind in {"ext4", "xfs", "btrfs", "zfs"},
                f"El almacenamiento de {name} no es nativo de Linux ({kind or 'sin montaje'}).")
        filesystems[name] = kind
    return filesystems


def native_mysql_storage(docker, container):
    kind = capture([*docker, "exec", container, "stat", "-f", "-c", "%T", "/var/lib/mysql"]).strip()
    require(kind in {"ext2/ext3", "ext4", "xfs", "btrfs", "zfs"},
            f"El volumen efectivo de MySQL no está en almacenamiento nativo ({kind or 'sin montaje'}).")
    return kind


def launch(config, component, port, command, cwd, log, env):
    require(not port_occupied(port), f"Puerto de {component} ocupado por otro listener.")
    runtime = {"component": component, "sha": config["sha"], "checkout": config["checkout"],
               "mount_id": config["mount_id"], "boot_id": uuid4().hex}
    started = now()
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "ab") as output:
        info = os.fstat(output.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "El log debe ser privado y pertenecer al montaje.")
        child = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                 env={**env, "WAITER_QA_RUNTIME": json.dumps(runtime)}, start_new_session=True)
    leader = process(child.pid)
    require(leader and leader["group"] == child.pid and leader["session"] == child.pid and leader["cwd"] == str(cwd),
            f"{component} terminó antes de acreditar su proceso de arranque.")
    return {"port": port, "cwd": str(cwd), "log": str(log), "host_boot": host_boot(), "started_at": started,
            "runtime": runtime, "leader": leader}


def http_json(port, path, *, origin=None, headers=None, timeout=10):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    request_headers = {} if origin is None else {"Host": urlsplit(origin).netloc}
    try:
        connection.request("GET", path, headers={**request_headers, **(headers or {}), "Cache-Control": "no-cache"})
        response = connection.getresponse()
        require(response.status == 200, f"La sonda {path.split('?')[0]} respondió HTTP {response.status}.")
        return json.loads(response.read(1024 * 1024)), response.getheader("Cache-Control", "")
    except (UnicodeError, ValueError, http.client.HTTPException):
        raise ProfileError("La sonda recibió una respuesta inválida.") from None
    finally:
        connection.close()


def expected_identity(service):
    identity = service["runtime"].copy()
    checkout = identity.pop("checkout")
    return {**identity, "checkout_digest": hashlib.sha256(checkout.encode()).hexdigest()}


def assert_identity(payload, cache_control, service):
    component = service["runtime"]["component"]
    require(payload == expected_identity(service) and "no-store" in cache_control,
            f"La respuesta de {component} acredita otro SHA, arranque o montaje.")


def verify_http(service, origins, config=None):
    port = service["port"]
    if service["runtime"]["component"] == "api":
        payload, cache = http_json(port, "/api/health/", timeout=remaining(config or {}, 10))
        assert_identity(payload.get("qa"), cache, service)
        return
    public = [origins[key] for key in ("central", "platform", "menu")] + list(origins["organizations"].values())
    for origin in public:
        payload, cache = http_json(port, IDENTITY_PATH, origin=origin, timeout=remaining(config or {}, 10))
        assert_identity(payload, cache, service)


def await_service(service, origins, config=None):
    deadline = time.monotonic() + remaining(config or {}, 120)
    while time.monotonic() < deadline:
        require(owned_members(service), f"Terminó {service['runtime']['component']}. Revisa su log privado.")
        listener = service_listener(service)
        if listener:
            try:
                verify_http(service, origins, config)
            except OSError:
                pass
            else:
                require(listener == service_listener(service), "El listener cambió durante la comprobación HTTP.")
                service["listener"], service["socket_inode"] = listener
                return
        time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    raise ProfileError(f"Se agotó la espera de disponibilidad de {service['runtime']['component']}.")


def service_execution(service, config):
    """Acredita el ejecutable y las variables de arranque del listener propio."""
    from entorno_qa import runtime_environment
    from seed_perfil_qa import mysql_client_environment

    listener = service["listener"]
    require(process(listener["pid"]) == listener, "El proceso efectivo cambió al acreditar el entorno.")
    proc = PROC / str(listener["pid"])
    executable = (proc / "exe").resolve(strict=True)
    is_api = service["runtime"]["component"] == "api"
    expected = Path(config["python"] if is_api else config["runtime_qa"]["node"]).resolve(strict=True)
    require(executable == expected, "El ejecutable efectivo del servicio difiere del cualificado.")
    environment = runtime_environment(config)
    if is_api:
        environment.update(mysql_client_environment(config))
    else:
        environment = {"PATH": environment["PATH"]}
    effective = {}
    allowed = {name.encode() for name in environment}
    for raw in (proc / "environ").read_bytes().split(b"\0"):
        key, _, value = raw.partition(b"=")
        if key in allowed:
            effective[key.decode()] = os.fsdecode(value)
    require(environment == effective and process(listener["pid"]) == listener,
            "El entorno efectivo del servicio difiere de la preparación cualificada.")
    return {"pid": listener["pid"], "uid": listener["uid"], "ejecutable": str(executable),
            "cwd": listener["cwd"], "namespace_red": os.readlink(proc / "ns/net"), "entorno": effective}


def verify_service(service, origins, config=None):
    check_anchors(service)
    require(service_listener(service) == (service.get("listener"), service.get("socket_inode")),
            f"El PID, el instante de arranque o el socket de {service['runtime']['component']} cambió.")
    verify_http(service, origins, config)
    require(service_listener(service) == (service["listener"], service["socket_inode"]),
            "El listener cambió durante la comprobación HTTP.")


def check_anchors(service):
    component = service["runtime"]["component"]
    if service["host_boot"] == host_boot():
        for anchor in (service["leader"], service.get("listener")):
            current = process(anchor["pid"]) if anchor else None
            require(not current or current == anchor, f"El PID registrado de {component} pertenece a otro proceso.")


def stop_service(service):
    component = service["runtime"]["component"]
    check_anchors(service)
    members = owned_members(service)
    for member in members:
        try:
            # El descriptor fija la identidad aunque el PID se recicle antes de enviar la señal.
            pid_fd = os.pidfd_open(member["pid"])
        except ProcessLookupError:
            continue
        try:
            if process(member["pid"]) == member:
                signal.pidfd_send_signal(pid_fd, signal.SIGTERM)
        except ProcessLookupError:
            pass
        finally:
            os.close(pid_fd)
    def still_running():
        return any(process(member["pid"]) == member for member in members) or owned_members(service)

    port = service["port"]
    deadline = time.monotonic() + STOP_TIMEOUT
    while True:
        running = still_running()
        if not running and not port_occupied(port):
            registered = service.get("listener") or service["leader"] or {}
            return {"puerto": port, "pid_registrado": registered.get("pid"),
                    "socket_inode": service.get("socket_inode"), "estado": "libre"}
        left = deadline - time.monotonic()
        if left <= 0:
            require(not running, f"El proceso acreditado de {component} sigue activo tras SIGTERM.")
            raise ProfileError(f"El puerto {port} de {component} conserva un listener ajeno al montaje.")
        time.sleep(min(0.25, left))
