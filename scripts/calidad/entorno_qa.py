"""Entorno comprobable del lanzador de QA, independiente de la shell del operador."""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

from seed_perfil_qa import (
    ProfileError, capture, docker_client, docker_command, matches, mysql_client_environment, private_path, remaining,
    require,
)

NODE_PROBE = (
    "JSON.stringify({version:process.version,os:process.platform,cpu:process.arch,"
    "libc:process.report.getReport().header.glibcVersionRuntime?'glibc':'musl'})"
)
SYSTEM_PATH = "/usr/local/bin:/usr/bin:/bin"
STOP_ENVIRONMENT = {"PATH": SYSTEM_PATH}


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def library_dirs(values):
    require(isinstance(values, list), "Faltan los directorios cualificados de bibliotecas.")
    for value in values:
        directory = private_path(value)
        require(directory.is_dir() and os.access(directory, os.R_OK | os.X_OK),
                "Una biblioteca del entorno QA no se puede leer en la cuenta del servicio.")
    return values


def resolve_runtime(dependencies, *, named_node=False):
    version = dependencies.get("node")
    require(matches(version, r"v[0-9]+\.[0-9]+\.[0-9]+", 24), "Falta la versión de Node cualificada.")
    selected = dependencies.get("node_path")
    if named_node:
        require(selected and matches(dependencies.get("node_sha256"), r"[a-f0-9]{64}", 64),
                "El entorno ordinario requiere la ruta y huella de Node nominadas.")
    node = Path(selected or shutil.which("node") or "")
    require(node.is_absolute() and node.is_file() and os.access(node, os.X_OK),
            "Falta el ejecutable Node cualificado del servicio.")
    node = node.resolve(strict=True)
    sha = file_sha(node)
    require(dependencies.get("node_sha256", sha) == sha, "Cambió la huella del ejecutable Node.")
    runtime = {"node": str(node), "version": version, "sha256": sha,
               "libraries": library_dirs(dependencies.get("library_dirs", []))}
    interpreter = {"sha256": dependencies.get("python_sha256"), "abi": dependencies.get("abi_python")}
    if any(interpreter.values()):
        check_interpreter(interpreter)
        runtime["interpreter"] = interpreter
    return runtime


def runtime_environment(config):
    """Valores operativos que se conservan al reconstruir el entorno de Django."""
    runtime = config.get("runtime_qa")
    if not runtime:
        return {}
    environment = {"PATH": f"{Path(runtime['node']).parent}:{SYSTEM_PATH}"}
    directories = library_dirs(runtime["libraries"])
    if directories:
        environment["LD_LIBRARY_PATH"] = ":".join(directories)
    if "client" in runtime:
        environment.update(mysql_client_environment(
            {"state_dir": config["state_dir"], "mysql_client": runtime["client"]}))
    return environment


def service_environment(config):
    environment = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "TZ") if key in os.environ}
    environment.update(runtime_environment(config))
    return environment


def check_available_motor(config, client, environment):
    qualification = config.get("qualification")
    if qualification:
        socket = Path(qualification["socket"].removeprefix("unix://"))
        if socket.exists() or socket.is_symlink():
            docker_command(config, client=client, environment=environment)
            return {"socket": qualification["socket"], "engine_id": qualification["engine_id"]}
    return None


def docker_preflight(config):
    environment = service_environment(config)
    clients = {"arranque": docker_client(environment), "devolucion": docker_client(STOP_ENVIRONMENT)}
    check_available_motor(config, clients["arranque"], environment)
    return clients


def validate_runtime(config):
    """Comprueba la forma persistida, incluso si la devolución ya no tiene dependencias."""
    data = config["runtime_qa"]
    require(isinstance(data, dict) and data.keys() - {"ordinary", "client", "interpreter"} == {
        "node", "version", "sha256", "libraries",
    }, "El entorno operativo QA está incompleto.")
    require(isinstance(data["node"], str) and private_path(data["node"]).is_absolute()
            and matches(data["version"], r"v[0-9]+\.[0-9]+\.[0-9]+", 24)
            and matches(data["sha256"], r"[a-f0-9]{64}", 64)
            and isinstance(data["libraries"], list)
            and all(isinstance(item, str) and private_path(item).is_absolute() for item in data["libraries"]),
            "El entorno operativo requiere Node y bibliotecas identificables.")
    if "interpreter" in data:
        check_interpreter(data["interpreter"])
    if "client" in data or "ordinary" in data:
        from seed_perfil_qa import PROFILE, deadline_utc
        ordinary = data.get("ordinary")
        require(config["profile"] == PROFILE and "interpreter" in data and "client" in data
                and isinstance(ordinary, dict) and ordinary.keys() == {
            "case", "attempt", "copy", "sha", "owner", "R", "deadline", "release_sha256", "resources_sha256", "image",
        } and ordinary["copy"] == config["mount_id"] and ordinary["sha"] == config["sha"]
            and ordinary["owner"] == config["owner"]
            and matches(ordinary["case"], r"WT-[0-9]{3}-C[0-9]{2}", 11)
            and matches(ordinary["attempt"], r"[A-Za-z0-9][A-Za-z0-9._-]*", 80)
            and matches(ordinary["image"], r"mysql@sha256:[a-f0-9]{64}", 77)
            and all(matches(ordinary[key], r"[a-f0-9]{64}", 64)
                    for key in ("release_sha256", "resources_sha256"))
            and deadline_utc(ordinary["R"]) < deadline_utc(ordinary["deadline"]),
            "El entorno del cliente ordinario exige el reparto, la copia y el perfil efectivos.")


def probe_node(config, *, timeout=10):
    runtime = config["runtime_qa"]
    node = private_path(runtime["node"])
    require(node.is_file() and os.access(node, os.X_OK) and file_sha(node) == runtime["sha256"],
            "El ejecutable Node efectivo está ausente o cambió su huella.")
    result = json.loads(capture([str(node), "-p", NODE_PROBE], env=service_environment(config), timeout=timeout))
    require(result.get("version") == runtime["version"], "Cambió la versión efectiva de Node.")
    return result


def check_interpreter(details):
    require(isinstance(details, dict) and details.keys() == {"sha256", "abi"}
            and matches(details["sha256"], r"[a-f0-9]{64}", 64)
            and matches(details["abi"], r"[A-Za-z0-9_-]+", 40),
            "Faltan la huella y la ABI del intérprete.")


def check_ordinary_network(config):
    ordinary = (config.get("runtime_qa") or {}).get("ordinary")
    if not ordinary or config["qualification"]["system"] != "wsl2":
        return None
    from red_estabilidad_qa import verify_motor_network

    path = Path(config["qualification"]["socket"].removeprefix("unix://"))
    try:
        return verify_motor_network(ordinary, path)
    except ValueError as error:
        raise ProfileError(str(error)) from None
    except (OSError, KeyError, IndexError, TypeError, subprocess.SubprocessError):
        raise ProfileError("Falta la prueba nativa vigente de red del motor de la copia.") from None


def check_service_runtime(config):
    check_ordinary_network(config)
    if not config.get("runtime_qa"):
        return
    probe_node(config, timeout=remaining(config, 10))
    python = config["runtime_qa"].get("interpreter")
    if python:
        probe_python(config, {"python_sha256": python["sha256"], "abi_python": python["abi"]},
                     timeout=remaining(config, 15))


def probe_python(config, dependencies, *, timeout=15, source_client=False):
    python = Path(config["python"])
    require(python.is_absolute() and python.is_file() and os.access(python, os.X_OK)
            and file_sha(python) == dependencies.get("python_sha256"),
            "Falta el intérprete cualificado de la copia o cambió su huella.")
    environment = {**service_environment(config), **mysql_client_environment(config)}
    if source_client and dependencies.get("mysql_plugin"):
        environment.update(verify_plugin_source(dependencies["mysql_plugin"]))
    abi = capture([str(python), "-B", "-c",
                   "import sys, django, MySQLdb, rest_framework; print(sys.implementation.cache_tag)"],
                  env=environment, timeout=timeout).strip()
    require(abi == dependencies.get("abi_python"), "Cambió la ABI del intérprete cualificado.")
    return abi


def qualified_npm(dependencies):
    path = private_path(dependencies.get("npm_cli", ""))
    require(path.is_file() and matches(dependencies.get("npm_sha256"), r"[a-f0-9]{64}", 64)
            and file_sha(path) == dependencies["npm_sha256"], "Falta el npm cualificado para npm ci.")
    return path


def verify_plugin_source(reference):
    source = private_path(reference["ruta"])
    return mysql_client_environment({
        "state_dir": str(source.parent),
        "mysql_client": {"plugin": str(source), "sha256": reference["sha256"]},
    })
