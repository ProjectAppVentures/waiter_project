"""Controles de WT-116 que no necesitan un daemon Docker ni una copia activa."""

import socket
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from test_lanzador_qa import ROOT

sys.path.insert(0, str(ROOT / "scripts" / "calidad"))
import lanzador_qa as launcher
import recursos_qa as resources
import seed_perfil_qa as seed


def test_wsl_juzga_el_sistema_efectivo_del_bind(monkeypatch, tmp_path):
    # Falla si se usa el nombre de la ruta en vez del montaje efectivo.
    checkout = tmp_path / "mnt" / "c" / "checkout"
    checkout.mkdir(parents=True)
    monkeypatch.setattr(resources.os, "uname", lambda: SimpleNamespace(
        sysname="Linux", release="6.18.58-microsoft-standard-WSL2"))
    monkeypatch.setattr(resources, "capture", lambda argv: (
        "ext4\n" if argv == ["findmnt", "-nro", "FSTYPE", "--target", str(checkout)] else "9p\n"))
    assert resources.native_storage({"checkout": checkout}, "wsl2") == {"checkout": "ext4"}
    monkeypatch.setattr(resources, "capture", lambda argv: "9p\n")
    with pytest.raises(seed.ProfileError, match="checkout no es nativo"):
        resources.native_storage({"checkout": checkout}, "wsl2")
    with pytest.raises(seed.ProfileError, match="sistema declarado"):
        resources.native_storage({"checkout": checkout}, "linux-ci")


def test_motor_explicito_rechaza_socket_ausente_o_ajeno(monkeypatch, tmp_path):
    # Falla si el lanzador cae al motor por defecto o adopta otro detrás del mismo socket.
    path = tmp_path / "docker.sock"
    origin = "unix://" + str(path)
    cfg = {"qualification": {"socket": origin, "engine_id": "motor-propio"}}
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    with pytest.raises(seed.ProfileError, match="ausente"):
        seed.docker_command(cfg)
    with socket.socket(socket.AF_UNIX) as endpoint:
        endpoint.bind(str(path))
        engine = "motor-ajeno"

        def inspect_engine(argv, *, env):
            assert argv == ["docker", "--host", origin, "info", "--format", "{{.ID}}"]
            assert env is None
            return engine

        monkeypatch.setattr(seed, "capture", inspect_engine)
        with pytest.raises(seed.ProfileError, match="motor Docker ajeno"):
            seed.docker_command(cfg)
        engine = "motor-propio"
        assert seed.docker_command(cfg) == ["docker", "--host", origin]
        monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/otro.sock")
        with pytest.raises(seed.ProfileError, match="socket ajeno"):
            seed.docker_command(cfg)


def test_api_hereda_el_mismo_socket_que_usa_el_lanzador(monkeypatch, tmp_path):
    # Falla si el resolvedor hijo de Django carece del socket que eligió el lanzador.
    mount = object.__new__(launcher.Mount)
    mount.directory = mount.front = mount.api = tmp_path
    mount.source = tmp_path / "config.json"
    mount.docker = ["docker", "--host", "unix:///motor-propio.sock"]
    mount.ports = {"api": 8011, "frontend": 3011}
    mount.receipt = {"services": {}}
    monkeypatch.setattr(mount, "save", lambda: None)
    monkeypatch.setattr(mount, "phase", lambda name: nullcontext())
    monkeypatch.setattr(mount, "check_proxy", lambda: None)
    received = []

    def await_owned_service(service, origins, *, config):
        received.append(config)

    monkeypatch.setattr(launcher, "await_service", await_owned_service)
    monkeypatch.setattr(launcher, "launch", lambda cfg, name, port, cmd, cwd, log, env: {
        "socket": env.get("DOCKER_HOST")})
    origins = {"central": "http://qa-a.waiter.localhost:3011", "platform": "http://platform.qa-a.waiter.localhost:3011",
               "menu": "http://menu.qa-a.waiter.localhost:3011", "organizations": {},
               "api": "http://127.0.0.1:8011"}
    config = {"origins": origins, "python": sys.executable,
              "db": {"name": "test", "host": "127.0.0.1", "port": 3306, "user": "fixture"}}
    mount.services(config, "ficticio")
    assert received == [config, config]
    assert mount.receipt["services"] == {"api": {"socket": mount.docker[-1]}, "frontend": {"socket": None}}


def test_volumen_usa_el_sistema_verificado_desde_mysql(monkeypatch):
    # Falla si el motor admite un volumen cuyo punto de datos efectivo está en Windows.
    invocation = ["docker", "--host", "unix:///motor.sock", "exec", "propio", "stat", "-f", "-c", "%T", "/var/lib/mysql"]
    monkeypatch.setattr(resources, "capture", lambda argv: "ext2/ext3" if argv == invocation else "9p")
    assert resources.native_mysql_storage(invocation[:3], "propio") == "ext2/ext3"
    with pytest.raises(seed.ProfileError, match="volumen efectivo"):
        resources.native_mysql_storage(invocation[:3], "otro")
