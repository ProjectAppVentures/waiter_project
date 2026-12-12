"""Control técnico de la sesión por roles en el montaje desechable de CI."""

import json
import os
import re
import subprocess
import sys

import pytest

from test_lanzador_qa import ROOT, Fixture, mount as mount


def session(mount, command, case, *extra, reference=None, attempt="ci-1"):
    return subprocess.run(
        [sys.executable, str(mount.checkout / "scripts/calidad/sesion_qa.py"), command,
         "--config", str(mount.config_path), "--caso", case, "--intento", attempt, *extra],
        cwd=mount.checkout, capture_output=True, input=reference, text=True, timeout=150,
    )


def emitir(mount, case, purpose, view, *scope, attempt="ci-1"):
    result = session(mount, "emitir", case, "--proposito", purpose, "--vista", view, *scope, attempt=attempt)
    assert result.returncode == 0, result.stderr
    return {"config": str(mount.config_path), "caso": case, "intento": attempt,
            "referencia": json.loads(result.stdout)["referencia"]}


def chromium(spec, control):
    browser = subprocess.run(
        ["npx", "playwright", "test", "--config=e2e/qa-dev/playwright.config.ts", spec],
        cwd=ROOT / "frontend", capture_output=True, text=True, timeout=660,
        env={**os.environ, "WAITER_QA_SESION_CI": json.dumps(control)},
    )
    # El runner desactiva grabaciones. Sus comprobaciones excluyen materiales de autenticación.
    if browser.returncode:
        salida = re.sub(r"\b[a-f0-9]{48}\b", "[referencia reservada]", browser.stdout + browser.stderr)
        pytest.fail(salida, pytrace=False)


def control_m01(mount, sites):
    return {
        "m01": emitir(mount, "M-01", "preparacion", "/caja", "--actor", "mesero", "--sede", sites["Sede QA A1"]),
        "site": int(sites["Sede QA A1"]), "sedeA2": int(sites["Sede QA A2"]), "sedeB": int(sites["Sede QA B1"]),
        "copia": mount.mount, "sha": mount.config["sha"], "origins": mount.config["origins"],
        "python": sys.executable,
        "lectorNegocio": str(mount.checkout / "scripts/calidad/tests/leer_negocio_m01.py"),
        "perfil": str(mount.directory / "perfil-config.json"),
    }


@pytest.mark.parametrize("mount", [True], indirect=True)
def test_sesion_por_roles_en_chromium_preserva_el_corpus(mount, tmp_path):
    # Falla si el runner evita el login, acepta referencias ajenas, elige una sede indebida o altera caja y negocio.
    mount.result("up", "creado", "--prepare")
    before = json.loads(mount.data_path.read_text())
    inventory = before["inventory"]
    sites = {row["name"]: str(row["id"]) for row in inventory["restaurants"]}
    rejected = session(mount, "emitir", "owner-ajeno", "--proposito", "preparacion", "--vista", "/organizacion",
                       "--actor", "dueno", "--sede", sites["Sede QA B1"])
    assert rejected.returncode == 2 and "sede indicada no es elegible" in rejected.stderr

    expired = emitir(mount, "vencida", "preparacion", "/caja", "--actor", "mesero",
                     "--sede", sites["Sede QA A1"], "--segundos", "1")
    roles = {
        actor: emitir(mount, actor, "preparacion", view, "--actor", actor, "--sede", sites[site])
        for actor, site, view in (
            ("mesero", "Sede QA A1", "/caja"),
            ("cajero", "Sede QA A1", "/caja"),
            ("encargado", "Sede QA A2", "/dashboard"),
            ("dueno", "Sede QA A2", "/dashboard"),
            ("mesero.b1", "Sede QA B1", "/caja"),
        )
    }
    roles["plataforma"] = emitir(mount, "plataforma", "preparacion", "/platform", "--actor", "plataforma.r2.qa")
    previous = [
        emitir(mount, purpose, purpose, "/login")
        for purpose in ("login", "registro", "recuperacion", "cambio-sesion", "cambio-permisos")
    ]
    control = {"roles": roles, "previous": previous, "expired": expired, "origins": mount.config["origins"],
               "sites": {key: int(value) for key, value in sites.items()}}
    chromium("sesion.check.ts", control)
    site = int(sites["Sede QA A1"])
    chromium("acceso.check.ts", {
        **control_m01(mount, sites),
        "cajero": roles["cajero"], "plataforma": roles["plataforma"], "expired": expired, "previous": previous,
        "meseroB": roles["mesero.b1"],
    })
    mount.result("status", "listo")
    assert json.loads(mount.data_path.read_text()) == before
    assert set(inventory["business"].values()) == {0}
    assert all(row["cash"] == "cerrada" for row in inventory["restaurants"])

    # Falla si B acepta una referencia aún vigente de A mientras las dos copias sirven el mismo SHA.
    other = tmp_path / "copia-b"
    other.mkdir()
    checkout = tmp_path / "checkout-b"
    subprocess.run(["git", "worktree", "add", "--detach", str(checkout), mount.config["sha"]],
                   cwd=ROOT, check=True, capture_output=True, timeout=90)
    try:
        subprocess.run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                       cwd=checkout / "frontend", check=True, timeout=360)
        peer = Fixture(other.resolve(), slot="b", checkout=checkout.resolve())
        try:
            peer.result("up", "creado", "--prepare")
            baseline = json.loads(peer.data_path.read_text())
            peer_sites = {row["name"]: str(row["id"]) for row in baseline["inventory"]["restaurants"]}
            from_a = emitir(mount, "M-01", "preparacion", "/caja", "--actor", "mesero", "--sede", str(site))
            assert session(mount, "resolver", "M-01", reference=from_a["referencia"]).returncode == 0
            chromium("acceso.check.ts", {**control_m01(peer, peer_sites), "ajena": from_a})
            assert session(mount, "resolver", "M-01", reference=from_a["referencia"]).returncode == 0
            peer.result("status", "listo")
            assert json.loads(peer.data_path.read_text()) == baseline
        finally:
            peer.close()
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(checkout)],
                       cwd=ROOT, check=True, capture_output=True, timeout=120)
    mount.result("down", "detenido")
    stopped = session(mount, "resolver", "mesero", reference=roles["mesero"]["referencia"])
    assert stopped.returncode == 2 and "montaje QA DEV listo" in stopped.stderr
