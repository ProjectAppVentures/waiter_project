"""Restauración desechable entre SHA compatibles y primera carga técnica real."""

import base64
import hashlib
import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from test_lanzador_qa import ROOT, Fixture, write_private
from test_seed_perfil_qa import (
    target as target,  # noqa: PLC0414 - fixture recolectada por pytest
)
from test_sesion_qa import emitir, session


def run(args, **options):
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=160, check=False, **options)


def source_snapshot(source, dest, checkout, source_sha):
    source.config.update(checkout=str(checkout), sha=source_sha)
    write_private(source.config_path, source.config)
    seed = checkout / "scripts/calidad/seed_perfil_qa.py"
    prepared = run([sys.executable, str(seed), "prepare", "--config", str(source.config_path)])
    assert prepared.returncode == 0, prepared.stderr
    marker = ROOT / "scripts/calidad/tests/sembrar_wt005_c02.py"
    evidence = run([sys.executable, str(marker), str(checkout), str(source.config_path)])
    assert evidence.returncode == 0, "La semilla del punto seguro no se pudo preparar."
    sample = json.loads(evidence.stdout)
    db = source.config["db"]
    dump = dest.directory / "snapshot.sql"
    with dump.open("xb") as stream:
        dump.chmod(0o600)
        command = ["docker", "exec", "--env", "MYSQL_PWD", db["container_id"], "mysqldump",
                   "--no-defaults", "--single-transaction", "--skip-lock-tables", "--no-tablespaces",
                   "--set-gtid-purged=OFF", "--column-statistics=0", "--user", db["user"], db["name"]]
        result = subprocess.run(command, env={**os.environ, "MYSQL_PWD": source.db_password},
                                stdout=stream, stderr=subprocess.DEVNULL, timeout=90, check=False)
        assert result.returncode == 0, "La exportación ficticia no terminó."
    with dump.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    receipt = source.manifest_path.read_bytes() + evidence.stdout.encode()
    return {"version": 1, "synthetic": True, "case": "WT-005-C02", "dump_sha256": digest, "source": {
        "copy": source.config["mount_id"], "sha": source_sha, "mysql": sample["source_mysql"], "schema": sample["schema"],
        "receipt_sha256": hashlib.sha256(receipt).hexdigest(),
    }, "scenario": sample["scenario"]}


def configure_destination(dest, source, snapshot):
    dest.config["profile"] = "wt005-c02-restaurado"
    dest.config["snapshot_ref"] = str(dest.directory / "snapshot.json")
    engine = subprocess.check_output(["docker", "info", "--format", "{{.ID}}"], text=True, timeout=30).strip()
    socket = os.environ.get("DOCKER_HOST") or "unix:///var/run/docker.sock"
    system = "wsl2" if "wsl2" in os.uname().release.lower() else "linux-ci"
    dest.config["qualification"] = {"system": system, "socket": socket, "engine_id": engine}
    dest.config["namespace"] = source.config["namespace"]
    origins = dest.config["origins"]
    central = urlsplit(origins["central"])
    origins["organizations"] = {org: f"{central.scheme}://{org}.{central.netloc}"
                                for org in source.config["origins"]["organizations"]}
    source_access = json.loads(Path(source.config["credentials_ref"]).read_text())
    protected = Path(dest.config["credentials_ref"])
    credentials = json.loads(protected.read_text())
    credentials["accounts"] = source_access["accounts"]
    write_private(protected, credentials)
    path = Path(dest.config["snapshot_ref"])
    write_private(path, snapshot)
    dest.config["snapshot_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    dest.config["origin_receipt_sha256"] = snapshot["source"]["receipt_sha256"]
    write_private(dest.config_path, dest.config)


def receipt_from_chromium(spec, control, tmp_path, *names):
    report = tmp_path / f"{spec}.json"
    protected_file = control.get("accesos")
    env = {**os.environ, "WAITER_QA_SESION_CI": json.dumps(control), "WAITER_QA_DEV_REPORT": str(report)}
    outcome = subprocess.run(
        ["npx", "playwright", "test", "--config=e2e/qa-dev/playwright.config.ts", f"{spec}.check.ts"],
        cwd=ROOT / "frontend", env=env, text=True, capture_output=True, timeout=160, check=False,
    )
    document = json.loads(report.read_text()) if report.is_file() else {}

    def attachments(suites):
        for suite in suites:
            for case in suite.get("specs", []):
                for test in case["tests"]:
                    for result in test["results"]:
                        yield from result.get("attachments", [])
            yield from attachments(suite.get("suites", []))

    receipts = {}
    for item in attachments(document.get("suites", [])):
        name = item["name"]
        if name in names:
            assert name not in receipts
            receipts[name] = json.loads(base64.b64decode(item["body"]))
    if receipts and os.environ.get("CI"):
        artifacts = ROOT / "test-results"
        artifacts.mkdir(exist_ok=True)
        for name, receipt in receipts.items():
            (artifacts / name).write_text(json.dumps(receipt, ensure_ascii=False) + "\n")

    if outcome.returncode:
        import re
        safe = re.sub(r"\b[a-f0-9]{48}\b", "[referencia reservada]", outcome.stdout + outcome.stderr)
        safe = re.sub(r"(?im)^(\s*-?\s*(?:cookie|set-cookie|authorization):)[^\r\n]*", r"\1 [cabecera reservada]", safe)
        if protected_file:
            values = json.loads(Path(protected_file).read_text())["entries"].values()
            for value in values:
                safe = safe.replace(value["qr"], "[QR reservado]").replace(value["cookie"], "[cookie reservada]")
        pytest.fail(safe, pytrace=False)
    assert document["stats"]["expected"] == 1 and document["stats"]["unexpected"] == 0
    return tuple(receipts[name] for name in names)


def check_preexisting_database(dest, snapshot):
    private = dest.data_path.read_bytes()
    path = Path(dest.config["snapshot_ref"])
    config = dest.directory / "perfil-config.json"
    original = json.loads(config.read_text())
    script = ROOT / "scripts/calidad/seed_perfil_qa.py"
    bad = deepcopy(snapshot)
    bad["source"]["schema"] = "2" * 64
    try:
        dest.data_path.unlink()
        write_private(path, bad)
        tampered = run([sys.executable, str(script), "prepare", "--config", str(config)])
        assert tampered.returncode == 2 and "huella del manifiesto" in tampered.stderr
        assert not dest.data_path.exists()
        write_private(config, {**original, "snapshot_sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        rejected = run([sys.executable, str(script), "prepare", "--config", str(config)])
        assert rejected.returncode == 2 and "migraciones declaradas" in rejected.stderr
        assert not dest.data_path.exists()
        write_private(path, snapshot)
        write_private(config, original)
        retained = run([sys.executable, str(script), "prepare", "--config", str(config)])
        assert retained.returncode == 2 and "ya contiene tablas" in retained.stderr
        assert not dest.data_path.exists()
    finally:
        write_private(path, snapshot)
        write_private(config, original)
        dest.data_path.touch(mode=0o600)
        dest.data_path.write_bytes(private)



def check_foreign_database(dest):
    resolved = json.loads((dest.directory / "perfil-config.json").read_text())
    db = resolved["db"]
    foreign = db["name"].replace("_", "x", 1)
    base = ["docker", "exec", "-i"]
    root = base + [db["container_id"], "sh", "-ec",
                   'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --no-defaults --user=root --batch --skip-column-names']
    table = f"`{foreign}`.marker"
    run(root, input=f"CREATE DATABASE `{foreign}`; CREATE TABLE {table} (id int); INSERT INTO {table} VALUES (19);").check_returncode()
    passwd = json.loads(Path(resolved["credentials_ref"]).read_text())["db_password"]
    writer = base + ["--env", "MYSQL_PWD", db["container_id"], "mysql", "--no-defaults", "--protocol=TCP",
                     "--host=127.0.0.1", "--user", db["user"], "--database", db["name"], "--batch", "--skip-column-names"]
    access = {**os.environ, "MYSQL_PWD": passwd}
    allowed = run(writer, input="SELECT DATABASE();", env=access)
    assert allowed.returncode == 0 and allowed.stdout.strip() == db["name"]
    denied = run(writer, input=f"INSERT INTO {table} VALUES (20);", env=access)
    assert denied.returncode != 0 and ("1044" in denied.stderr or "1142" in denied.stderr)
    intact = run(root, input=f"SELECT id FROM {table} ORDER BY id;")
    assert intact.returncode == 0 and intact.stdout.strip() == "19"


def test_restauracion_compatible_y_lectura_del_punto_seguro(target, tmp_path):
    # Falla si se requiere igualdad de SHA, se sobrescribe otro esquema o se confunden las visitas del QR.
    checkout = tmp_path / "sha-de-origen"
    # La fixture necesita otro SHA con las mismas migraciones que el destino.
    tree = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=ROOT, text=True, timeout=30).strip()
    source_sha = subprocess.check_output(
        ["git", "-c", "user.name=Waiter CI", "-c", "user.email=ci@waiter.invalid", "-c", "commit.gpgsign=false",
         "commit-tree", tree, "-p", "HEAD", "-m", "Origen sintético de retoma QA"],
        cwd=ROOT, text=True, timeout=30,
    ).strip()
    subprocess.run(["git", "worktree", "add", "--detach", str(checkout), source_sha], cwd=ROOT,
                   check=True, capture_output=True, text=True, timeout=80)
    dest_dir = tmp_path / "destino"
    dest_dir.mkdir(mode=0o700)
    dest = Fixture(dest_dir, slot="restaura")
    try:
        snapshot = source_snapshot(target, dest, checkout, source_sha)
        configure_destination(dest, target, snapshot)
        assert snapshot["source"]["sha"] != dest.config["sha"]
        assert target.sql("SELECT count(*) FROM accounts_session WHERE expires > UTC_TIMESTAMP()") == ((1,),)
        dest.result("up", "creado", "--prepare")
        check_foreign_database(dest)
        env = dest.result("qualify", "entorno_verificado")
        origins, = receipt_from_chromium("cualificacion", env, tmp_path, "wt-116-origenes.json")
        assert origins["alias_menu_rechazado"] and origins["estado"] == "origenes_cualificados"

        before = dest.result("precondition", "precondicion_tecnica")
        assert before["schema"] == snapshot["source"]["schema"]
        assert before["origen"] == snapshot["source"] and before["dump_sha256"] == snapshot["dump_sha256"]
        preparer = ROOT / "scripts/calidad/restaurar_qa.py"
        prepared = run([sys.executable, str(preparer), "--config", str(dest.directory / "perfil-config.json")])
        assert prepared.returncode == 0, prepared.stderr
        access = json.loads(prepared.stdout)["archivo"]
        actor = before["escenario"]["actor"]
        site = str(before["escenario"]["tables"]["principal"]["site_id"])
        scope = ("--actor", actor, "--sede", site)
        foreign_case = session(dest, "emitir", "M-01", "--proposito", "preparacion", "--vista", "/salon", *scope)
        assert foreign_case.returncode == 2 and not foreign_case.stdout
        assert "caso del respaldo restaurado" in foreign_case.stderr
        request = emitir(dest, "WT-005-C02", "preparacion", "/salon", *scope)
        wrong_shift = emitir(dest, "WT-005-C02", "preparacion", "/salon", *scope, attempt="ci-turno-distinto")
        evidence, wrong_turn = receipt_from_chromium(
            "retoma", {"recibo": before, "accesos": access, "mesero": request,
                       "meseroTurnoDistinto": wrong_shift, "python": sys.executable},
            tmp_path, "wt-117-lectura.json", "wt-117-turno-distinto.json",
        )
        assert wrong_turn["rechazado"] and wrong_turn["esperado"] == before["escenario"]["shift"]
        assert wrong_turn["observado"] != wrong_turn["esperado"] and wrong_turn["sha"] == dest.config["sha"]
        after = dest.result("precondition", "precondicion_tecnica")
        assert before == after and all(value == 0 for value in after["efectos"].values())
        assert evidence["escrituras"] == 0 and evidence["sha"] == dest.config["sha"]
        check_preexisting_database(dest, snapshot)
        assert after == dest.result("precondition", "precondicion_tecnica")
        assert target.sql("SELECT count(*) FROM accounts_session WHERE expires > UTC_TIMESTAMP()") == ((1,),)
        assert target.sql("SELECT count(*) FROM sales_order WHERE number = %s AND state = %s",
                          ("DI-001", "draft")) == ((1,),)
        if os.environ.get("CI"):
            artifacts = ROOT / "test-results"
            artifacts.mkdir(exist_ok=True)
            (artifacts / "wt-117-retoma.json").write_text(json.dumps({
                "precondicion": after, "lectura": evidence, "turno_distinto": wrong_turn, "importacion": "restaurada",
                "compatibilidad": "esquema_acreditado", "destino_preexistente_preservado": True,
                "escritura_ajena_denegada": True, "caso_ajeno_denegado": True,
            }, ensure_ascii=False) + "\n")
    finally:
        dest.close()
        subprocess.run(["git", "worktree", "remove", str(checkout)], cwd=ROOT, check=True, capture_output=True)
