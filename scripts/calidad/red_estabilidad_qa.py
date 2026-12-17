"""Identidad nativa del motor WSL, con testigo emitido por el operador privilegiado."""

import argparse
import json
import os
import re
import socket
import stat
import struct
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

RUN = Path("/run")
PROC = Path("/proc")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def evidence_path(copy):
    require(isinstance(copy, str) and len(copy) <= 32 and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", copy),
            "Copia inválida para acreditar la red de su motor.")
    directory = RUN / f"waiter-{copy}"
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
            "El directorio de la prueba de red debe pertenecer al motor privilegiado.")
    return directory / "red-motor.json"


def motor_identity(copy, path):
    unit = f"waiter-{copy}-engine.service"
    pid = int(subprocess.check_output(
        ["/usr/bin/systemctl", "show", unit, "--property=MainPID", "--value"], text=True, timeout=5,
    ).strip())
    require(pid > 1, "La unidad del motor de la copia carece de proceso activo.")
    info = path.lstat()
    require(stat.S_ISSOCK(info.st_mode) and path.resolve() == path,
            "El socket nominado debe pertenecer a la ruta real del motor.")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(3)
        connection.connect(str(path))
        size = struct.calcsize("3i")
        peer, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size))
    require(peer == pid and uid == 0, "El socket de la copia no pertenece al PID privilegiado de su unidad.")
    start = (PROC / str(pid) / "stat").read_text(encoding="utf-8").rsplit(") ", 1)[1].split()[19]
    boot = (PROC / "sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    return {"unidad": unit, "pid": pid, "inicio": start, "arranque": boot, "socket": str(path),
            "dev": info.st_dev, "inode": info.st_ino}


def seal_network(copy, path, release_sha, resources_sha):
    require(os.geteuid() == 0, "El testigo de red de WSL requiere al operador del motor.")
    require(path.is_absolute() and path.parts[-3:] == (f".qa-{copy}", "engine", "docker.sock")
            and all(re.fullmatch(r"[a-f0-9]{64}", value) for value in (release_sha, resources_sha)),
            "La red requiere el socket propio y las dos huellas del reparto.")
    target = evidence_path(copy)
    identity = motor_identity(copy, path)
    network = os.readlink(PROC / str(identity["pid"]) / "ns/net")
    host = os.readlink(PROC / "1/ns/net")
    require(network != host and motor_identity(copy, path) == identity,
            "El motor cambió durante la lectura o usa la red del host.")
    evidence = {"motor": identity, "red": network, "red_host": host, "copia": copy,
                "reparto_sha256": release_sha, "recursos_sha256": resources_sha}
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(evidence, stream, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), 0o644)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return evidence


def read_network_proof(copy):
    path = evidence_path(copy)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                "La prueba de red debe estar protegida y pertenecer al operador privilegiado.")
        return json.load(stream)


def verify_motor_network(binding, path):
    copy = binding["copy"]
    proof = read_network_proof(copy)
    require(proof["copia"] == copy and proof["reparto_sha256"] == binding["release_sha256"]
            and proof["recursos_sha256"] == binding["resources_sha256"],
            "La prueba de red pertenece a otro reparto, copia o paquete.")
    require(motor_identity(copy, path) == proof["motor"],
            "La unidad, PID, arranque o socket del motor cambió tras sellar la red.")
    effective = os.readlink(PROC / "self/ns/net")
    require(effective == proof["red"] and effective != proof["red_host"],
            "La red efectiva de la aplicación difiere de la red del motor nominado.")
    return effective


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("copy")
    parser.add_argument("socket", type=Path)
    parser.add_argument("release_sha")
    parser.add_argument("resources_sha")
    args = parser.parse_args()
    try:
        proof = seal_network(args.copy, args.socket, args.release_sha, args.resources_sha)
    except (ValueError, OSError, IndexError, subprocess.SubprocessError) as error:
        print(f"Red del motor QA: {error}", file=sys.stderr)
        return 2
    print(json.dumps(proof, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
