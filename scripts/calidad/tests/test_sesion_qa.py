"""Control técnico de la sesión por roles en el montaje desechable de CI."""

import json
import os
import subprocess
import sys

import pytest

from test_lanzador_qa import ROOT, mount as mount


def session(mount, command, case, *extra, reference=None):
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/calidad/sesion_qa.py"), command,
         "--config", str(mount.config_path), "--caso", case, "--intento", "ci-1", *extra],
        cwd=ROOT, capture_output=True, input=reference, text=True, timeout=150,
    )


def emitir(mount, case, purpose, view, *scope):
    result = session(mount, "emitir", case, "--proposito", purpose, "--vista", view, *scope)
    assert result.returncode == 0, result.stderr
    return {"config": str(mount.config_path), "caso": case, "intento": "ci-1",
            "referencia": json.loads(result.stdout)["referencia"]}


@pytest.mark.parametrize("mount", [True], indirect=True)
def test_sesion_por_roles_en_chromium_preserva_el_corpus(mount):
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
    browser = subprocess.run(
        ["npx", "playwright", "test", "--config=e2e/qa-dev/playwright.config.ts"],
        cwd=ROOT / "frontend", capture_output=True, text=True, timeout=660,
        env={**os.environ, "WAITER_QA_SESION_CI": json.dumps(control)},
    )
    # El runner desactiva registro de navegador y devuelve comprobaciones sin materiales de autenticación.
    assert browser.returncode == 0, browser.stdout + browser.stderr
    mount.result("status", "listo")
    assert json.loads(mount.data_path.read_text()) == before
    assert set(inventory["business"].values()) == {0}
    assert all(row["cash"] == "cerrada" for row in inventory["restaurants"])

    mount.result("down", "detenido")
    stopped = session(mount, "resolver", "mesero", reference=roles["mesero"]["referencia"])
    assert stopped.returncode == 2 and "montaje QA DEV listo" in stopped.stderr
