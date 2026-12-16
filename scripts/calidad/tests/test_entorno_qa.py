import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import arranque_estabilidad_qa as ordinary
import contrato_admision_qa as contract
import entorno_qa as runtime_environment
import lanzador_qa as launcher
import procesos_estabilidad_qa as processes
import receta_admision_qa as recipe
import red_estabilidad_qa as motor_network
import seed_perfil_qa as seed
from test_contrato_admision_qa import RESOURCES_SHA, product_packet
from entorno_qa import file_sha, resolve_runtime, service_environment
from seed_perfil_qa import ProfileError


EMITTED_CLOCK = Path(__file__).with_name("reloj_wt127_emisor.json")
CLOCK_ERROR = "El reloj Windows/WSL del reparto no es comparable con su evidencia."


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o600)
    return path


def executable(path, command):
    path.write_text("#!/bin/sh\n" + command + "\n", encoding="utf-8")
    path.chmod(0o700)
    return path


@pytest.fixture
def ordinary_inputs(tmp_path, monkeypatch):
    workspace = tmp_path / "copias"
    workspace.mkdir(mode=0o700)
    checkout = tmp_path / "repo"
    (checkout / "frontend").mkdir(parents=True)
    (checkout / "experience").mkdir()
    lock = write_json(checkout / "frontend/package-lock.json", {"packages": {}})
    requirements = checkout / "experience/requirements.txt"
    requirements.touch()
    fake_node = executable(tmp_path / "node", "printf '%s' " + repr(json.dumps({
        "version": "v24.20.0", "os": "linux", "cpu": "x64", "libc": "glibc",
    })))
    fake_python = executable(tmp_path / "python", 'test "$MARIADB_PLUGIN_DIR" = "$LD_LIBRARY_PATH" || exit 8\nprintf qa-abi')
    engine_client = executable(tmp_path / "docker", 'test "$1" = --version && printf "Docker version 29.0.0, build fixture"')
    stop_bin = tmp_path / "parada"
    stop_bin.mkdir()
    stop_client = executable(stop_bin / "docker", 'test "$1" = --version && printf "Docker version 29.0.0, build parada"')
    monkeypatch.setitem(runtime_environment.STOP_ENVIRONMENT, "PATH", str(stop_bin))
    plugin = tmp_path / "caching_sha2_password.so"
    plugin.write_bytes(b"complemento-sintetico")
    npm = tmp_path / "npm-cli.js"
    npm.touch()
    started = datetime.now(timezone.utc) - timedelta(seconds=3)
    cutoff = started + timedelta(minutes=20)
    monkeypatch.setattr(ordinary, "ROOT", checkout)
    monkeypatch.setattr(recipe, "ROOT", checkout)
    monkeypatch.setattr(ordinary, "native_storage", lambda *_: None)
    monkeypatch.setattr(ordinary, "capture", lambda args, **kwargs:
                        "a" * 40 + "\n" + "b" * 40 if "rev-parse" in args else "")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    def nominate(case):
        case_id = f"WT-{case:03}-C01"
        copy = f"wt{case:03}-c01-fixture"
        state = workspace / f".qa-{copy}"
        namespace = f"wt{case:03}"
        base = f"qa-{namespace}.waiter.localhost:14404"
        release = {
            "proyecto": "Waiter", "estado": "REPARTO EFECTIVO", "copia": copy, "caso": case_id,
            "intento": f"wt-{case:03}-c01-01", "sha": "a" * 40, "arbol": "b" * 40, "estabilidad": "operador-fixture",
            "R": started.isoformat(), "corte_utc": cutoff.isoformat(),
            "reserva": {
                "raiz_ext4": str(state), "checkout": str(state / "runtime"), "namespace": namespace,
                "socket_previsto": str(state / "engine/docker.sock"), "volumen_previsto": f"waiter-qa-{copy}",
                "schema_previsto": f"test_waiter_qa_{copy.replace('-', '_')}",
                "imagen_mysql": "mysql@sha256:" + "c" * 64,
                "puertos": {"frontend": 14404, "api": 18404, "mysql": 13404},
                "origenes": {"central": f"http://{base}", "menu": f"http://menu.{base}",
                             "platform": f"http://platform.{base}", "api": "http://127.0.0.1:18404",
                             "organizations": {f"{namespace}-{key}": f"http://{namespace}-{key}.{base}"
                                               for key in ("a", "b")}},
            },
        }
        dispatch = write_json(tmp_path / f"reparto-{case}.json", release)
        resources = {
            "version": 1, "sha": release["sha"], "reparto_sha256": file_sha(dispatch),
            "system": "linux-ci", "workspace": str(workspace), "imagen_mysql": release["reserva"]["imagen_mysql"],
            "destino": {"python": str(state / "deps/python"), "library_dirs": [str(state / "deps/lib")],
                        "plugin": str(state / "deps/lib/caching_sha2_password.so")},
            "dependencias": {"node": "v24.20.0", "node_path": str(fake_node), "node_sha256": file_sha(fake_node),
                             "library_dirs": [str(tmp_path)], "mysql_plugin": {"ruta": str(plugin),
                                                                             "sha256": file_sha(plugin)},
                             "python": str(fake_python), "python_sha256": file_sha(fake_python),
                             "abi_python": "qa-abi", "npm_cli": str(npm), "npm_sha256": file_sha(npm),
                             "lock_node": file_sha(lock), "lock_python": file_sha(requirements)},
        }
        resource = write_json(tmp_path / f"recursos-{case}.json", resources)
        args = SimpleNamespace(action="validar", reparto=dispatch, recursos=resource, config=None,
                               reparto_sha256=file_sha(dispatch), recursos_sha256=file_sha(resource))
        return args, state, release

    return nominate, {"node": fake_node, "python": fake_python, "plugin": plugin, "npm": npm,
                      "docker": engine_client, "docker_stop": stop_client}


def test_entrada_ordinaria_resuelve_dos_raices_y_el_entorno_reducido(ordinary_inputs):
    # Falla si una raíz fija de otro caso o el PATH de la shell gobiernan la preparación.
    nominate, files = ordinary_inputs
    for case in (18, 48):
        args, state, release = nominate(case)
        receipt = ordinary.apply_ordinary(args)
        assert receipt["estado"] == "entorno_compatible"
        assert receipt["node"] == str(files["node"])
        assert receipt["cliente_docker"]["arranque"]["ruta"] == str(files["docker"])
        assert receipt["cliente_docker"]["devolucion"]["ruta"] == str(files["docker_stop"])
        assert receipt["raiz"] == str(state)
        assert receipt["reparto"]["R"] == release["R"]
        assert not state.exists()
        if directory := os.getenv("WAITER_QA_PROOF_DIR"):
            target = Path(directory)
            target.mkdir(parents=True, exist_ok=True)
            write_json(target / f"wt-127-motor-cliente-{case}.json",
                       {"sha": os.getenv("WAITER_QA_PROOF_SHA"), "validacion": receipt})


@pytest.fixture
def clock_inputs(ordinary_inputs, monkeypatch):
    nominate, _ = ordinary_inputs
    args, state, release = nominate(99)
    monkeypatch.setattr(ordinary, "WINDOWS_QA_ROOT", state.parent)
    release["revalidacion_inmediatamente_previa"] = {"clock": None}

    def seal(clock_json):
        # Inserta el fragmento emitido sin pasar sus números por float.
        payload = json.dumps(release).replace('"clock": null', '"clock": ' + clock_json, 1)
        args.reparto.write_text(payload, encoding="utf-8")
        args.reparto_sha256 = file_sha(args.reparto)
        resources = json.loads(args.recursos.read_text(encoding="utf-8"))
        resources.update(system="wsl2", reparto_sha256=args.reparto_sha256)
        write_json(args.recursos, resources)
        args.recursos_sha256 = file_sha(args.recursos)

    return args, state, seal


def record_clock_proof(name, args, **evidence):
    if directory := os.getenv("WAITER_QA_PROOF_DIR"):
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        write_json(target / f"wt-127-reloj-{name}.json", {
            "sha": os.getenv("WAITER_QA_PROOF_SHA"), "fragmento_emisor_sha256": file_sha(EMITTED_CLOCK),
            "reparto_sha256": args.reparto_sha256, "recursos_sha256": args.recursos_sha256, **evidence,
        })


@pytest.mark.parametrize(("name", "lower", "upper", "delta_ns"), (
    ("exacto", "-162.012", "321.903", (0, 0)),
    ("limite-negativo", "-162.013", "321.902", (-1000, -1000)),
    ("limite-positivo", "-162.011", "321.904", (1000, 1000)),
    ("signos-opuestos", "-162.013", "321.904", (-1000, 1000)),
))
def test_reloj_ordinario_admite_el_json_del_emisor_y_las_fronteras(clock_inputs, name, lower, upper, delta_ns):
    # Falla si el relevo pierde un extremo exacto o rechaza un extremo a 1 µs.
    args, state, seal = clock_inputs
    clock_json = EMITTED_CLOCK.read_text(encoding="utf-8").replace("-162.012", lower).replace("321.903", upper)
    seal(clock_json)
    clock = json.loads(clock_json, parse_float=Decimal)
    sample = datetime.fromisoformat(clock["wsl_sample_utc"])
    expected_ms = [Decimal((sample - datetime.fromisoformat(clock[key])) // timedelta(microseconds=1)).scaleb(-3)
                   for key in ("windows_after_utc", "windows_before_utc")]
    read_ms = clock["windows_wsl_offset_ms_interval"]
    assert tuple((value - expected) * 1_000_000 for value, expected in zip(read_ms, expected_ms, strict=True)) == delta_ns
    receipt = ordinary.apply_ordinary(args)
    assert receipt["estado"] == "entorno_compatible"
    assert receipt["reparto"]["release_sha256"] == args.reparto_sha256
    assert not state.exists()
    record_clock_proof(name, args, entrada="validar", estado=receipt["estado"], diferencia_ns=delta_ns,
                       extremos_json_ms=list(map(str, read_ms)), extremos_calculados_ms=list(map(str, expected_ms)),
                       raiz_creada=state.exists())


@pytest.mark.parametrize(("action", "launcher"), (
    ("validar", ("scripts/calidad/arranque_estabilidad_qa.sh",)),
    ("arrancar", ("scripts/dev.sh", "qa", "entorno")),
    ("dependencias", ("scripts/dev.sh", "qa", "entorno")),
))
@pytest.mark.parametrize(("name", "extreme", "outside"), (
    ("extremo-inferior", "-162.012", "-162.013001"),
    ("extremo-superior", "321.903", "321.904001"),
))
def test_reloj_ordinario_fuera_de_tolerancia_se_rechaza_antes_de_efectos(
    clock_inputs, action, launcher, name, extreme, outside,
):
    # Falla si 1001 ns en un extremo dejan pasar un reparto hacia el entorno o generan un recibo.
    args, state, seal = clock_inputs
    seal(EMITTED_CLOCK.read_text(encoding="utf-8").replace(extreme, outside))
    command = ["bash", *launcher, action]
    result = subprocess.run(
        [*command, "--reparto", str(args.reparto), "--reparto-sha256", args.reparto_sha256,
         "--recursos", str(args.recursos), "--recursos-sha256", args.recursos_sha256,
         "--config", str(state / "config.json")],
        cwd=Path(__file__).resolve().parents[3], text=True, capture_output=True, timeout=10, check=False,
    )
    assert result.returncode == 2
    assert result.stderr == f"Estabilidad QA: {CLOCK_ERROR}\n"
    assert result.stdout == ""
    assert not state.exists()
    assert file_sha(args.reparto) == args.reparto_sha256
    assert file_sha(args.recursos) == args.recursos_sha256
    record_clock_proof(f"{action}-{name}", args, entrada=command, codigo=result.returncode,
                       stdout_bytes=len(result.stdout), stderr=result.stderr.rstrip("\n"),
                       diferencia_ns=int((Decimal(outside) - Decimal(extreme)) * 1_000_000),
                       raiz_creada=state.exists())


@pytest.mark.parametrize(("original", "invalid"), (
    ("321.903", '"321.903"'),
    ("321.903", "true"),
    ("321.903", "NaN"),
    ("321.903", "Infinity"),
    ("321.903", "321.903, 0"),
    ("2026-12-16T17:45:26.594156Z", "2026-12-16T17:45:26.110240Z"),
))
def test_reloj_ordinario_rechaza_tipos_y_orden_invalidos(clock_inputs, original, invalid):
    # Falla si se admiten dos extremos mal formados o marcas de Windows desordenadas.
    args, state, seal = clock_inputs
    seal(EMITTED_CLOCK.read_text(encoding="utf-8").replace(original, invalid))
    with pytest.raises(ProfileError, match=CLOCK_ERROR):
        ordinary.apply_ordinary(args)
    assert not state.exists()


@pytest.mark.parametrize("missing", ("node", "python", "plugin", "npm", "sello"))
@pytest.mark.parametrize("action", ("validar", "arrancar"))
def test_entorno_incompleto_se_rechaza_antes_del_montaje(ordinary_inputs, monkeypatch, missing, action):
    # Falla si una dependencia ausente deja pasar al motor o publica la preparación.
    nominate, files = ordinary_inputs
    args, state, release = nominate(48)
    args.action = action
    if missing == "sello":
        args.reparto_sha256 = "e" * 64
    else:
        files[missing].unlink()
    monkeypatch.setattr(ordinary, "stage_result", lambda *args: pytest.fail("se ejecutó un lanzador"))
    with pytest.raises(ProfileError):
        ordinary.apply_ordinary(args)
    assert not state.exists()
    assert json.loads(args.reparto.read_text(encoding="utf-8"))["R"] == release["R"]


@pytest.mark.parametrize("entrada", ("ordinaria", "producto"))
@pytest.mark.parametrize("cache_failure", ("inventario", "ejecutable"))
def test_cache_incompleta_falla_en_ambas_entradas_antes_de_efectos(
        ordinary_inputs, monkeypatch, tmp_path, entrada, cache_failure):
    # Falla si un lock correcto oculta paquetes o un ejecutable de Next ausente.
    nominate, _ = ordinary_inputs
    args, state, _ = nominate(48)
    resources = json.loads(args.recursos.read_text(encoding="utf-8"))
    locked = {"node_modules/next": {"name": "next", "version": "1.0.0", "bin": {"next": "cli.js"}}}
    main_lock = write_json(recipe.ROOT / "frontend/package-lock.json", {"packages": locked})
    cached = tmp_path / "cache-node"
    cached.mkdir()
    cache_lock = write_json(cached / ".package-lock.json", {"packages": locked})
    if cache_failure == "ejecutable":
        (cached / "next").mkdir()
        write_json(cached / "next/package.json", locked["node_modules/next"])
    inputs = resources["dependencias"]
    inputs.update(node_modules=str(cached), lock_instalado=file_sha(cache_lock), lock_node=file_sha(main_lock))
    monkeypatch.setattr(ordinary, "stage_result", lambda *args: pytest.fail("Se llamó al lanzador."))
    monkeypatch.setattr(recipe, "docker_command", lambda *args: pytest.fail("Se llamó al motor."))
    monkeypatch.setattr(recipe, "native_storage", lambda *_: None)
    with pytest.raises(ProfileError, match=cache_failure):
        if entrada == "ordinaria":
            args.action = "arrancar"
            write_json(args.recursos, resources)
            args.recursos_sha256 = file_sha(args.recursos)
            ordinary.apply_ordinary(args)
        else:
            state = tmp_path / ".qa-wt022-c01-fixture"
            packet, product = product_packet(state, "WT-022-C01")
            product["dependencias"].update(inputs)
            monkeypatch.setattr(contract, "WINDOWS_QA_ROOT", tmp_path)
            monkeypatch.setattr(seed, "ROOT", recipe.ROOT)
            monkeypatch.setattr(recipe, "validate_config", lambda raw, **items:
                                seed.validate_config(raw, check_checkout=False, **items))
            recipe.prepare_copy(packet, product, RESOURCES_SHA)
    assert not state.exists()


@pytest.mark.parametrize("target", ("docker", "docker_stop"))
@pytest.mark.parametrize("fault", ("ausente", "inejecutable"))
@pytest.mark.parametrize("action", ("validar", "arrancar"))
def test_cliente_docker_ausente_o_inejecutable_se_rechaza_en_la_entrada(
    ordinary_inputs, monkeypatch, capsys, target, fault, action,
):
    # Falla si validar o arrancar aceptan el PATH del operador sin un cliente para los dos entornos.
    nominate, files = ordinary_inputs
    args, state, _ = nominate(48)
    broken = files[target]
    if fault == "ausente":
        broken.unlink()
    else:
        broken.chmod(0o600)
    # Un fallo del cliente de arranque no debe usar un docker del host como testigo.
    monkeypatch.setattr(ordinary, "service_environment", lambda config: {"PATH": str(files["node"].parent)})
    monkeypatch.setattr(runtime_environment, "service_environment",
                        lambda config: {"PATH": str(files["node"].parent)})
    monkeypatch.setattr(ordinary, "stage_result", lambda *args: pytest.fail("Se ejecutó un lanzador."))
    monkeypatch.setattr(sys, "argv", ["arranque_estabilidad_qa.py", action, "--reparto", str(args.reparto),
                                      "--reparto-sha256", args.reparto_sha256, "--recursos", str(args.recursos),
                                      "--recursos-sha256", args.recursos_sha256])
    assert ordinary.main() == 2
    output = capsys.readouterr()
    assert "cliente Docker ejecutable en el PATH efectivo" in output.err
    assert output.out == ""
    assert not state.exists()


def test_admision_windows_acredita_cliente_antes_del_motor(tmp_path, monkeypatch):
    # Falla si la preparación v2 espera al montaje para comprobar el ejecutable.
    case = "WT-022-C01"
    monkeypatch.setattr(contract, "WINDOWS_QA_ROOT", tmp_path)
    state = tmp_path / f".qa-{contract.copy_prefix(case)}-a01"
    config_socket = state / "engine/docker.sock"
    engine = {"system": "wsl2", "socket": f"unix://{config_socket}", "engine_id": "motor-nominado"}
    packet, resources = product_packet(state, case, engine=engine)
    env = {"PATH": str(tmp_path)}
    monkeypatch.setitem(runtime_environment.STOP_ENVIRONMENT, "PATH", str(tmp_path))
    monkeypatch.setattr(runtime_environment, "service_environment", lambda config: env)
    monkeypatch.setattr(recipe, "native_storage", lambda *_: None)
    monkeypatch.setattr(recipe, "validate_config", lambda config, **kwargs: config)
    with pytest.raises(ProfileError, match="cliente Docker"):
        recipe.preflight_config(packet, resources, RESOURCES_SHA)
    proof = {}
    binary = executable(tmp_path / "docker", 'test "$1" = --version && printf "Docker version 29.0.0, build prueba"')
    config = recipe.preflight_config(packet, resources, RESOURCES_SHA, docker_proof=proof)
    assert config["qualification"] == engine
    assert proof["arranque"]["ruta"] == proof["devolucion"]["ruta"] == str(binary)
    assert not state.exists()


@pytest.mark.parametrize("fault", ("socket-ajeno", "identidad-ajena", "propio"))
def test_motor_nominal_se_verifica_antes_de_la_parada(tmp_path, monkeypatch, fault):
    # Falla si el lanzador puede adoptar un motor diferente antes de leer el recibo de la copia.
    path = tmp_path / "docker.sock"
    monkeypatch.setitem(runtime_environment.STOP_ENVIRONMENT, "PATH", str(tmp_path))
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    engine = "otro" if fault == "identidad-ajena" else "propio"
    script = ('case "$1" in\n--version) printf "Docker version 29.0.0, build parada";;\n'
              f'--host) test "$3" = info && printf "{engine}";;\n*) exit 9;;\nesac')
    binary = executable(tmp_path / "docker", script)
    config = {"state_dir": str(tmp_path), "mount_id": "copia-prueba", "qualification": {
        "system": "wsl2", "socket": f"unix://{path}", "engine_id": "propio",
    }, "runtime_qa": {"ordinary": {"copy": "copia-prueba"}},
        "origins": {"central": "http://127.0.0.1:14440", "api": "http://127.0.0.1:18440"}, "db": {"port": 13440}}
    with socket.socket(socket.AF_UNIX) as motor:
        motor.bind(str(path))
        if fault == "socket-ajeno":
            monkeypatch.setenv("DOCKER_HOST", "unix:///motor_ajeno/docker.sock")
        if fault != "propio":
            with pytest.raises(ProfileError, match="ajeno"):
                launcher.Mount(config, -1, tmp_path / "montaje.json", stopping=True)
        else:
            mount = launcher.Mount(config, -1, tmp_path / "montaje.json", stopping=True)
            assert mount.docker == [str(binary), "--host", f"unix://{path}"]
            assert mount.docker_client["version"] == "Docker version 29.0.0, build parada"
    assert not (tmp_path / launcher.RECEIPT).exists()


def test_raiz_de_otro_reparto_se_rechaza_aun_con_sello_recalculado(ordinary_inputs):
    # Falla si copiar la raíz de Caja basta para preparar el reparto de Horarios.
    nominate, _ = ordinary_inputs
    _, foreign, _ = nominate(18)
    args, state, release = nominate(48)
    release["reserva"]["raiz_ext4"] = str(foreign)
    write_json(args.reparto, release)
    args.reparto_sha256 = file_sha(args.reparto)
    resources = json.loads(args.recursos.read_text(encoding="utf-8"))
    resources["reparto_sha256"] = args.reparto_sha256
    write_json(args.recursos, resources)
    args.recursos_sha256 = file_sha(args.recursos)
    with pytest.raises(ProfileError, match="mapa sellado"):
        ordinary.apply_ordinary(args)
    assert not (state.exists() or foreign.exists())


@pytest.mark.parametrize("broken", ("lanzador-falla", "lector-falla", "lanzador-vacio", "lector-vacio",
                                   "lector-ajeno", "valido"))
def test_la_entrada_exige_recibos_antes_de_acreditar_perfil(tmp_path, monkeypatch, broken):
    # Falla si un código de salida perdido o un recibo vacío producen una señal de perfil.
    monkeypatch.setattr(ordinary, "ROOT", tmp_path)
    scripts = tmp_path / "scripts/calidad"
    scripts.mkdir(parents=True)
    node = str(Path(sys.executable).resolve())
    config = {"python": sys.executable, "state_dir": str(tmp_path), "mount_id": "wt048-c01-fixture",
              "sha": "a" * 40, "db": {"volume": "volumen-propio"},
              "qualification": {"system": "linux-ci", "socket": "unix:///propio.sock", "engine_id": "propio"},
              "runtime_qa": {"node": node, "libraries": [],
                             "ordinary": {"R": "2026-01-01T12:00:00Z", "deadline": "2099-01-01T00:00:00Z"}}}
    engine = {"container_id": "c" * 64, "volume": config["db"]["volume"]}
    services = {part: {"runtime": {"component": part, "sha": config["sha"], "mount_id": config["mount_id"],
                                   "boot_id": f"arranque-{part}"},
                       "ejecucion": {"ejecutable": node}} for part in ("frontend", "api")}
    mount = {"result": "creado", "receipt": {"state": "listo", "config": config, "services": services,
                                            "database": engine, "profile_config": str(tmp_path / "perfil-config.json")},
             "timings": [], "cliente_docker": {"ruta": "/usr/bin/docker", "version": "Docker version 29.0.0",
                                             "socket": "unix:///propio.sock", "engine_id": "propio"}}
    profile = {"result": "verificado", "manifest": {"state": "listo", "config": config,
                                                  "database": {**engine, "server_uuid": "mysql-fixture"}}}
    if broken == "lector-ajeno":
        profile["manifest"]["database"]["container_id"] = "d" * 64
    launcher = ("raise SystemExit(7)" if broken == "lanzador-falla" else
                "raise SystemExit(0)" if broken == "lanzador-vacio" else f"print({json.dumps(mount)!r})")
    reader = ("raise SystemExit(9)" if broken == "lector-falla" else
              "raise SystemExit(0)" if broken == "lector-vacio" else f"print({json.dumps(profile)!r})")
    (scripts / "lanzador_qa.py").write_text(launcher, encoding="utf-8")
    read_marker = tmp_path / "lector-invocado"
    (scripts / "seed_perfil_qa.py").write_text(
        f"from pathlib import Path\nPath({str(read_marker)!r}).touch()\n{reader}\n", encoding="utf-8")
    if broken == "valido":
        result = ordinary.start_and_verify(config, tmp_path / "montaje.json")
        assert result["estado"] == "perfil_verificado"
        assert result["mysql"]["server_uuid"] == "mysql-fixture"
    elif broken.endswith("-falla"):
        with pytest.raises(ordinary.FailedStage) as error:
            ordinary.start_and_verify(config, tmp_path / "montaje.json")
        assert error.value.status == (7 if broken == "lanzador-falla" else 9)
    else:
        with pytest.raises(ProfileError, match="recibo|MySQL"):
            ordinary.start_and_verify(config, tmp_path / "montaje.json")
    assert read_marker.exists() == (not broken.startswith("lanzador-"))


@pytest.mark.parametrize("fault", ("otra_red", "motor_reiniciado", "otro_reparto", "misma_red"))
def test_vinculo_obligatorio_con_la_red_del_motor_antes_de_lanzar(tmp_path, monkeypatch, fault):
    # Falla si bastan una red privada cualquiera o un recibo de otro proceso.
    binding = {"copy": "wt048-c01-fixture", "release_sha256": "c" * 64, "resources_sha256": "d" * 64}
    identity = {"pid": 42, "arranque": "inicio-wsl", "inicio": "1100", "inode": 14}
    proof = {"copia": binding["copy"], "motor": identity, "red": "net:[123]", "red_host": "net:[122]",
             "reparto_sha256": binding["release_sha256"], "recursos_sha256": binding["resources_sha256"]}
    current = {**identity, "inicio": "2200"} if fault == "motor_reiniciado" else identity
    if fault == "otro_reparto":
        proof["reparto_sha256"] = "e" * 64
    real_readlink = os.readlink
    current_ns = motor_network.PROC / "self/ns/net"
    monkeypatch.setattr(motor_network.os, "readlink",
                        lambda path, *args, **kwargs: ("net:[126]" if fault == "otra_red" else "net:[123]")
                        if path == current_ns else real_readlink(path, *args, **kwargs))
    socket = tmp_path / "engine/docker.sock"
    monkeypatch.setattr(motor_network, "read_network_proof", lambda copy: proof if copy == binding["copy"] else {})
    monkeypatch.setattr(motor_network, "motor_identity",
                        lambda copy, path: current if (copy, path) == (binding["copy"], socket) else {})
    config = {"runtime_qa": {"ordinary": binding}, "qualification": {"system": "wsl2", "socket": f"unix://{socket}"}}
    if fault == "misma_red":
        assert ordinary.check_ordinary_network(config) == "net:[123]"
    else:
        monkeypatch.setattr(ordinary, "stage_result", lambda *args: pytest.fail("Se ejecutó el lanzador."))
        with pytest.raises(ProfileError):
            ordinary.start_and_verify(config, tmp_path / "montaje.json")
    assert not (tmp_path / "montaje.json").exists()


@pytest.mark.parametrize(("left", "outer", "budget"), (
    (600, 600, 300), (220, 600, 210), (600, 195, 185),
))
def test_presupuesto_del_perfil_frio_respeta_el_reparto_y_su_lanzador(monkeypatch, left, outer, budget):
    # Falla si el perfil vuelve a cortarse a 120 s o si se queda con el margen del lanzador.
    monkeypatch.setattr(processes, "remaining", lambda config, cap: left)
    monkeypatch.setattr(processes, "monotonic_ns", lambda: 1_000_000_000)
    monkeypatch.setenv(processes.MOUNT_DEADLINE_ENV, str((1 + outer) * 1_000_000_000))
    assert processes.ordinary_data_budget({}) == budget


def test_preparacion_ordinaria_supera_120_s_y_acredita_el_perfil(tmp_path, monkeypatch):
    # Falla si el frío termina cerca de 200 s pero queda cortado por el tope anterior.
    config = {"python": sys.executable,
              "runtime_qa": {"ordinary": {"copy": "prueba"}, "node": sys.executable, "libraries": []}}
    mount = SimpleNamespace(config=config, admission=None, source=tmp_path / "config.json",
                            docker=["docker", "unix:///prueba.sock"], timings=[])
    clock = [100.0]
    monkeypatch.setattr(processes, "remaining", lambda config, cap: 230)
    monkeypatch.setattr(launcher.time, "monotonic", lambda: clock[0])
    monkeypatch.delenv(processes.MOUNT_DEADLINE_ENV, raising=False)
    manifest = {"config": {"runtime_qa": config["runtime_qa"]}}

    def finish(command, *, timeout, **kwargs):
        assert timeout == 220
        clock[0] += 200
        return subprocess.CompletedProcess(command, 0, json.dumps({"result": "creado", "manifest": manifest}), "")

    monkeypatch.setattr(launcher, "run_private", finish)
    with launcher.Mount.phase(mount, "preparacion_datos"):
        assert launcher.Mount.profile(mount, config, prepare=True, external=True) == manifest
    assert mount.timings[-1]["seconds"] == 200


def test_perfil_ordinario_sin_margen_no_abre_el_perfil(tmp_path, monkeypatch):
    # Falla si una copia sin plazo prepara archivos o lanza datos.
    monkeypatch.setattr(processes, "remaining", lambda config, cap: 7)
    monkeypatch.delenv(processes.MOUNT_DEADLINE_ENV, raising=False)
    monkeypatch.setattr(launcher, "run_private", Mock(side_effect=AssertionError("Se abrió el perfil.")))
    mount = SimpleNamespace(config={"runtime_qa": {"ordinary": {"copy": "prueba"}}}, admission=None,
                            data_config=Mock(side_effect=AssertionError("Se publicó el perfil.")))
    with pytest.raises(ProfileError, match="No queda margen"):
        launcher.Mount.profile(mount, {}, prepare=True, register=True)
    assert not tuple(tmp_path.iterdir())


@pytest.mark.parametrize(("mode", "cause"), (
    ("timeout", "plazo_perfil"), ("fallo", "salida_hijo"), ("vacio", "recibo_ausente"),
    ("invalido", "recibo_invalido"),
))
def test_perfil_ordinario_conserva_evidencia_especifica_de_fallo(tmp_path, monkeypatch, mode, cause):
    # Falla si una excepción de datos se vuelve genérica o el recibo parcial pierde fase, límite o causa.
    config = {"python": sys.executable,
              "runtime_qa": {"ordinary": {"copy": "prueba"}, "node": sys.executable, "libraries": []}}
    mount = SimpleNamespace(config=config, admission=None, source=tmp_path / "config.json",
                            docker=["docker", "unix:///prueba.sock"], timings=[])
    monkeypatch.setattr(launcher, "ordinary_data_budget", lambda config: 205)

    def run(command, *, env, timeout, **kwargs):
        assert timeout == 205 and env["DOCKER_HOST"] == "unix:///prueba.sock"
        if mode == "timeout":
            raise subprocess.TimeoutExpired(command, timeout, output=b"datos parciales")
        return subprocess.CompletedProcess(command, 7 if mode == "fallo" else 0,
                                           "inválido" if mode == "invalido" else "", "")

    monkeypatch.setattr(launcher, "run_private", run)
    with pytest.raises(processes.ProcessFailure) as error, launcher.Mount.phase(mount, "preparacion_datos"):
        launcher.Mount.profile(mount, config, prepare=True, external=True)
    recorded = mount.timings[-1]["fallo"]
    assert recorded == error.value.diagnostic
    assert recorded["causa"] == cause
    assert recorded["limite_s"] == 205
    assert recorded["inicio_utc"] <= recorded["fin_utc"]
    assert len(recorded["stdout_sha256"]) == 64


def test_plazo_exterior_deja_recibo_distinto_del_fallo_de_perfil(tmp_path, monkeypatch):
    # Falla si el límite del lanzador se pierde o su vencimiento devuelve un recibo de éxito.
    config = {"python": sys.executable, "state_dir": str(tmp_path)}
    mount = write_json(tmp_path / launcher.RECEIPT, {"state": "preparando", "config": config,
                                                   "services": {}, "database": {"volume": "parcial"}})
    initial_sha = file_sha(mount)
    monkeypatch.setattr(ordinary, "remaining", lambda _config, maximum: min(370, maximum))

    def expire(command, *, timeout, env, **kwargs):
        assert timeout == 370
        assert int(env[processes.MOUNT_DEADLINE_ENV]) > ordinary.monotonic_ns()
        raise subprocess.TimeoutExpired(command, timeout, stderr=b"diagnostico privado")

    monkeypatch.setattr(ordinary, "run_private", expire)
    with pytest.raises(ordinary.FailedStage, match="plazo_lanzador") as error:
        ordinary.stage_result(config, "lanzador_qa.py", ["up", "--prepare"], "lanzador")
    [trace] = tmp_path.glob("diagnostico-entorno-*.json")
    saved = json.loads(trace.read_text(encoding="utf-8"))
    assert saved == error.value.diagnostic
    assert saved["limite_s"] == 370
    assert saved["causa"] == "plazo_lanzador"
    assert saved["tipo_nativo"] == "TimeoutExpired"
    assert saved["stderr_sha256"] == processes.output_sha(b"diagnostico privado")
    assert saved["montaje_anterior_sha256"] == initial_sha
    assert saved["montaje_sha256"] == file_sha(mount)
    partial = json.loads(mount.read_text(encoding="utf-8"))
    assert partial["state"] == "incompleto"
    assert partial["database"] == {"volume": "parcial"}
    if directory := os.getenv("WAITER_QA_PROOF_DIR"):
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        write_json(target / "wt-127-motor-plazo-lanzador.json",
                   {"sha": os.getenv("WAITER_QA_PROOF_SHA"), "recibo_sha256": file_sha(trace),
                    "diagnostico": saved, "saldo": partial})


def test_devolucion_versionada_usa_el_plazo_y_entorno_de_parada(tmp_path, monkeypatch):
    # Falla si el corte original o el runtime vencido impiden detener el montaje propio.
    config = {"state_dir": str(tmp_path), "python": "/ausente/python",
              "runtime_qa": {"ordinary": {"deadline": "2000-01-01T00:00:00Z"},
                             "node": "/ausente/node", "libraries": ["/ausentes"]}}
    monkeypatch.setattr(ordinary, "service_environment", Mock(side_effect=AssertionError("Busca el runtime.")))

    def stop(command, *, cwd, timeout, env):
        assert timeout == 120
        assert env == ordinary.STOP_ENVIRONMENT and command[0] == sys.executable
        return subprocess.CompletedProcess(command, 0, '{"result":"detenido"}', "")

    monkeypatch.setattr(ordinary, "run_private", stop)
    assert ordinary.stage_result(config, "lanzador_qa.py", ["down", "--config", str(tmp_path / "montaje.json")],
                                 "devolución") == {"result": "detenido"}


def test_vencimiento_termina_los_hijos_del_proceso_de_datos(tmp_path):
    # Falla si la fase vencida deja un subproceso propio capaz de seguir escribiendo.
    marker = tmp_path / "pid-hijo"
    child = "import time; time.sleep(120)"
    script = ("import pathlib, subprocess, sys, time; "
              f"p=subprocess.Popen([sys.executable, '-c', {child!r}]); "
              "pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(120)")
    with pytest.raises(subprocess.TimeoutExpired):
        processes.run_private([sys.executable, "-c", script, str(marker)], cwd=tmp_path, env=os.environ.copy(), timeout=2)
    status = Path("/proc") / marker.read_text() / "stat"
    try:
        process_state = status.read_text().rsplit(") ", 1)[1].split()[0]
    except FileNotFoundError:
        process_state = None
    assert process_state in (None, "Z", "X")


@pytest.mark.parametrize("foreign", (False, True))
def test_devolver_identifica_el_volumen_antes_de_cambiar_el_recibo(monkeypatch, foreign):
    # Falla si la parada de un perfil parcial altera el estado antes de conciliar la identidad.
    mount = launcher.Mount.__new__(launcher.Mount)
    mount.receipt = {"state": "incompleto", "services": {}, "database": {"volume": "parcial-propio"}}
    mount.timings = []
    mount.docker = ["/cliente/docker", "--host", "unix:///propio.sock"]
    writes = []
    mount.save = lambda: writes.append(mount.receipt["state"])
    config = {"db": {"container_id": "c" * 64, "volume": "parcial-propio"}}
    if foreign:
        mount.database = Mock(side_effect=ProfileError("Otro volumen."))
    else:
        mount.database = Mock(side_effect=[(config, {"State": {"Running": True}}),
                                           (config, {"State": {"Running": False}})])
    mount.ensure_free = Mock()
    stop = Mock()
    monkeypatch.setattr(launcher, "capture", stop)
    if foreign:
        with pytest.raises(ProfileError, match="Otro volumen"):
            mount.down()
        assert writes == []
        stop.assert_not_called()
        assert mount.receipt["state"] == "incompleto"
    else:
        assert mount.down() == "detenido"
        stop.assert_called_once_with([*mount.docker, "stop", "--time", "15", config["db"]["container_id"]], timeout=30)
        assert mount.receipt["state"] == "detenido"
        assert mount.receipt["database"]["volume"] == "parcial-propio"
        assert {call.args[0] for call in mount.ensure_free.call_args_list} == {("frontend",), ("api",), ("mysql",)}


def test_el_lector_ordinario_recompone_el_complemento_con_su_entorno(tmp_path, monkeypatch):
    # Falla si configure_django pierde la ruta del complemento o conserva un proveedor heredado.
    plugin = tmp_path / "caching_sha2_password.so"
    plugin.write_bytes(b"cliente-propio")
    runtime = {"node": str(Path(sys.executable).resolve()), "libraries": [str(tmp_path)],
               "client": {"plugin": str(plugin), "sha256": file_sha(plugin)}}
    config = {"db": {"name": "schema_propio", "host": "127.0.0.1", "port": 13444, "user": "waiter_qa"},
              "state_dir": str(tmp_path), "runtime_qa": runtime}
    django = ModuleType("django")
    settings = ModuleType("django.conf")
    settings.settings = SimpleNamespace()
    expected = {"MARIADB_PLUGIN_DIR": str(tmp_path), "LD_LIBRARY_PATH": str(tmp_path)}
    seen = []
    django.setup = lambda: seen.append({key: os.environ.get(key) for key in expected})
    monkeypatch.setitem(sys.modules, "django", django)
    monkeypatch.setitem(sys.modules, "django.conf", settings)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(os, "environ", {"MARIADB_PLUGIN_DIR": "/complemento-heredado", "DJANGO_DEBUG": "true"})
    seed.configure_django(config, "ficticia")
    assert seen == [expected]
    assert os.environ["DJANGO_DEBUG"] == "false"
    plugin.unlink()
    with pytest.raises(ProfileError, match="ausente"):
        seed.configure_django(config, "ficticia")
    assert seen == [expected]


@pytest.mark.parametrize("mode", ("copia", "instalacion"), ids=("cache-compatible", "sin-cache-de-modulos"))
def test_npm_con_y_sin_cache_ejecuta_el_node_cualificado(tmp_path, monkeypatch, mode):
    # Falla si npm ci o la copia cualificada dependen de Node disponible sólo en la shell.
    node = Path(shutil.which("node")).resolve()
    npm = Path(shutil.which("npm")).resolve()
    version = subprocess.check_output([str(node), "--version"], text=True).strip()
    archived = tmp_path / "next.tgz"
    content = tmp_path / "paquete"
    content.mkdir()
    write_json(content / "package.json", {"name": "next", "version": "1.0.0", "bin": {"next": "cli.js"}})
    executable(content / "cli.js", "exit 0")
    with tarfile.open(archived, "w:gz") as tar:
        for member in content.iterdir():
            tar.add(member, arcname=f"package/{member.name}")

    checkout = tmp_path / "repo"
    frontend = checkout / "frontend"
    frontend.mkdir(parents=True)
    package = {"name": "waiter-qa-npm-fixture", "version": "1.0.0",
               "dependencies": {"next": f"file:{archived}"}}
    write_json(frontend / "package.json", package)
    inputs = {"node": version, "node_path": str(node), "node_sha256": file_sha(node),
              "npm_cli": str(npm), "npm_sha256": file_sha(npm)}
    runtime = resolve_runtime(inputs, named_node=True)
    config = {"runtime_qa": runtime, "qualification": {"system": "linux-ci"}, "state_dir": str(tmp_path)}
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    environment = service_environment(config)
    command = [str(node), str(npm), "--prefix", str(frontend)]
    flags = ["--offline", "--ignore-scripts", "--no-audit", "--no-fund", "--cache", str(tmp_path / "npm-aux")]
    subprocess.run([*command, "install", "--package-lock-only", *flags], env=environment, check=True)
    lock = frontend / "package-lock.json"
    locked = json.loads(lock.read_text(encoding="utf-8"))
    # Un registro nominal y un tarball en la caché prueban npm ci sin red ni node_modules previos.
    package["dependencies"]["next"] = "1.0.0"
    locked["packages"][""]["dependencies"] = package["dependencies"]
    locked["packages"]["node_modules/next"]["resolved"] = "https://registry.npmjs.org/next/-/next-1.0.0.tgz"
    subprocess.run([str(node), str(npm), "cache", "add", str(archived), *flags], env=environment, check=True)
    write_json(frontend / "package.json", package)
    write_json(lock, locked)
    inputs.update(lock_node=file_sha(lock), npm_cache=str(tmp_path / "npm-aux"))
    if mode == "copia":
        subprocess.run([*command, "ci", *flags], env=environment, check=True)
        cache = tmp_path / "modulos-cualificados"
        (frontend / "node_modules").rename(cache)
        inputs.update(node_modules=str(cache), lock_instalado=file_sha(cache / ".package-lock.json"))

    monkeypatch.setattr(recipe, "ROOT", checkout)
    monkeypatch.setattr(recipe, "native_storage", lambda *_: None)
    result = recipe.qualified_dependencies(config, inputs)
    branch = result[mode]
    assert branch["node"] == version
    assert branch["paquetes"] == 1
    assert all(branch[key] > 0 for key in ("resolucion_ns", "materializacion_ns", "verificacion_ns"))
    assert (frontend / "node_modules/.bin/next").resolve() == frontend / "node_modules/next/cli.js"
    if os.getenv("WAITER_QA_PROOF_DIR"):
        target = Path(os.environ["WAITER_QA_PROOF_DIR"])
        target.mkdir(parents=True, exist_ok=True)
        write_json(target / f"wt-127-dependencias-{mode}.json",
                   {"modo": mode, "sha": os.getenv("WAITER_QA_PROOF_SHA"), **branch})
