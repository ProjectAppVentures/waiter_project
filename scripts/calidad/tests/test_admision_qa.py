"""Pruebas del contrato de admisión que corre sin MySQL ni navegador."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts/calidad"))
from seed_perfil_qa import ProfileError

CLOCK = "2026-12-13T20:00:00Z"
COPY = "wt124-frio"
SHA = "a" * 40
QA = "qa-titular"
STABILITY = "estabilidad-titular"
EFFECTS = {"calls": 0, "payments": 0, "payment_attempts": 0, "courses": 0, "mail": 0}
WITNESSES = {"otra_mesa": 404, "otra_sede": 404, "otra_organizacion": 404}


def binding():
    return {"reparto": "wt124-r1", "intento": "wt124-i1", "copia": COPY, "sha": SHA}


@pytest.fixture
def admission():
    contract = {
        **binding(), "R": CLOCK, "fuente": "codex://threads/reparto", "qa": QA, "estabilidad": STABILITY,
    }
    context = {
        "mesero": {"actor": 4, "rol": "waiter", "organizacion": "wt124-a", "sede": 1,
                   "origen": "http://wt124-a.qa-frio.waiter.localhost:3000", "turno": 3,
                   "permiso": "serve_orders", "mesa": 9, "pos_id": 12, "pedido": "pedido-1",
                   "usuario": "mesero", "sede_slug": "sede-uno"},
        "comensal": {"visita": "visita-1", "rol": "comensal", "organizacion": "wt124-a",
                     "sede": 1, "mesa": 9, "origen": "http://menu.qa-frio.waiter.localhost:3000",
                     "pedido": "pedido-1", "estado": "pendiente_pago", "sede_slug": "sede-uno", "mesa_numero": 1},
    }
    api_origin = "http://127.0.0.1:8000"
    contract["origenes"] = {"pos": context["mesero"]["origen"], "menu": context["comensal"]["origen"], "api": api_origin}
    contract["contextos"] = {
        "mesero": {"usuario": "mesero", "rol": "waiter", "organizacion": "wt124-a", "sede_slug": "sede-uno"},
        "comensal": {"rol": "comensal", "organizacion": "wt124-a", "sede_slug": "sede-uno", "mesa_numero": 1},
    }
    identity = {
        name: {"component": name, "mount_id": COPY, "sha": SHA, "boot_id": f"boot-{name}",
               "checkout_digest": "b" * 64}
        for name in ("frontend", "api")
    }
    technical = {
        "estado": "pendiente_de_lectura_en_cliente",
        "admision": binding(),
        "emisor": STABILITY,
        "entorno": {"identity": identity, "copia": COPY, "sha": SHA, "origins": {"api": api_origin}},
        "contextos": context,
        "efectos": EFFECTS,
        "I": "2026-12-13T20:00:01Z",
        "F": "2026-12-13T20:00:10Z",
        "entrega_utc": "2026-12-13T20:00:20Z",
    }
    browser = {
        "admision": binding(),
        "titular": QA,
        "navegador": "integrado",
        "fuente": "codex://threads/qa-titular",
        "identity": identity,
        "contextos": {
            key: {"contexto": value.copy(), "carga_utc": "2026-12-13T20:01:00Z"}
            for key, value in context.items()
        },
        "testigos": WITNESSES,
        "efectos": EFFECTS,
    }
    return contract, technical, browser


def test_el_lanzador_expone_el_cierre_de_admision():
    # Falla si sólo está disponible la precondición pendiente y falta el ingreso de ambos recibos.
    result = subprocess.run(["bash", "scripts/dev.sh", "qa", "admision", "--help"], cwd=ROOT,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert "certificar" in result.stdout


@pytest.mark.parametrize(("issued_at", "expected"), (
    ("2026-12-13T20:04:59.999Z", "cumplido"),
    ("2026-12-13T20:05:00Z", "fuera_de_meta"),
    ("2026-12-13T20:06:00Z", "fuera_de_meta"),
))
def test_clasifica_la_entrega_valida_sin_redondear(admission, issued_at, expected):
    # Falla si el límite se redondea, si 300 s pasa o si se pierde una entrega válida tardía.
    from admision_qa import validate_receipts

    result = validate_receipts(*admission, issued_at)
    assert result["resultado"] == expected
    assert result["R"] == CLOCK
    assert result["L"] == issued_at


@pytest.mark.parametrize("alter", ("falta_qr", "otro_turno", "otro_origen", "otro_sha", "otro_titular",
                                   "testigo", "efectos", "falta_f", "paquete_ajeno", "carga_futura"))
def test_impide_l_si_falta_una_evidencia_vigente(admission, alter):
    # Falla si basta un recibo parcial, desordenado, ajeno o con efectos para emitir DEV LISTO.
    from admision_qa import validate_receipts

    packet, technical, browser = admission
    if alter == "falta_qr":
        del browser["contextos"]["comensal"]
    elif alter == "otro_turno":
        browser["contextos"]["mesero"]["contexto"]["turno"] += 1
    elif alter == "otro_origen":
        browser["contextos"]["comensal"]["contexto"]["origen"] = "http://ajeno.localhost:3000"
    elif alter == "otro_sha":
        browser["admision"]["sha"] = "b" * 40
    elif alter == "otro_titular":
        browser["titular"] = "titular-ajeno"
    elif alter == "testigo":
        browser["testigos"] = {**WITNESSES, "otra_mesa": 200}
    elif alter == "efectos":
        browser["efectos"] = {**EFFECTS, "payments": 1}
    elif alter == "falta_f":
        del technical["F"]
    elif alter == "paquete_ajeno":
        packet["contextos"]["comensal"]["sede_slug"] = "sede-dos"
    else:
        browser["contextos"]["comensal"]["carga_utc"] = "2026-12-13T20:09:00Z"

    with pytest.raises(ProfileError):
        validate_receipts(packet, technical, browser, "2026-12-13T20:04:00Z")


def test_rechaza_pedidos_distintos_en_la_misma_mesa_de_a1(admission):
    # Falla si dos lecturas válidas de A1 acreditan pedidos distintos y el sistema emite L.
    from admision_qa import validate_receipts

    packet, technical, browser = admission
    technical["contextos"]["mesero"]["pedido"] = "otro-pedido"
    browser["contextos"]["mesero"]["contexto"]["pedido"] = "otro-pedido"
    with pytest.raises(ProfileError, match="mismo pedido y mesa"):
        validate_receipts(packet, technical, browser, "2026-12-13T20:04:00Z")


def test_registro_reutiliza_emision_y_conserva_r_en_reintento(tmp_path, admission, monkeypatch):
    # Falla si un recibo repetido cambia L o si recuperar en frío reinicia el reloj.
    from admision_qa import certify, record_event

    packet, technical, browser = admission
    path = tmp_path / "registro.json"
    tmp_path.chmod(0o700)
    monkeypatch.setattr("admision_qa.now", lambda: "2026-12-13T20:05:01Z")
    record_event(path, packet, "fallo", "2026-12-13T20:00:30Z", "recibo-incompatibilidad")
    retry = {**packet, "intento": "wt124-i2", "copia": COPY, "reintento_de": packet["intento"]}
    record_event(path, retry, "reintento", "2026-12-13T20:00:31Z", "vuelta-al-frio")
    technical["admision"]["intento"] = browser["admision"]["intento"] = retry["intento"]
    technical["I"] = "2026-12-13T20:00:32Z"
    technical["F"] = "2026-12-13T20:00:40Z"
    technical["entrega_utc"] = "2026-12-13T20:00:45Z"
    refs = {"tecnico": hashlib.sha256(b"t").hexdigest(), "navegador": hashlib.sha256(b"n").hexdigest()}
    first = certify(path, retry, technical, browser, refs)
    monkeypatch.setattr("admision_qa.now", lambda: "2026-12-13T20:07:00Z")
    assert certify(path, retry, technical, browser, refs) == first
    assert first["R"] == CLOCK
    assert first["L"] == "2026-12-13T20:05:01Z"
    assert first["resultado"] == "fuera_de_meta"
    history = json.loads(path.read_text(encoding="utf-8"))["eventos"]
    assert [event["evento"] for event in history].count("L") == 1
    with pytest.raises(ProfileError):
        record_event(path, {**retry, "R": "2026-12-13T20:00:20Z"}, "fallo", "2026-12-13T20:06:00Z", "cambio-r")


def test_semilla_calificada_rechaza_otro_sha_y_procedencia_alterada(tmp_path):
    # Falla si una plantilla de otra versión o de otro origen se admite por su sola huella.
    from semilla_qa import read_seed, recipe_sha
    from test_lanzador_qa import write_private

    tmp_path.chmod(0o700)
    origin = {"version": 1, "profile": "wt124-admision", "synthetic": True, "copy": "wt124-origen",
              "sha": SHA, "recipe_sha256": recipe_sha(), "schema": "b" * 64, "engine": {"version": "8.4.13"}}
    ref = tmp_path / "origen.json"
    write_private(ref, origin)
    template = tmp_path / "semilla.json"
    write_private(template, {**origin, "origin_sha256": hashlib.sha256(ref.read_bytes()).hexdigest(),
                             "dump_sha256": "c" * 64})
    config = {"mount_id": COPY, "sha": SHA, "admission": {"seed": {"directory": str(tmp_path),
              "manifest_sha256": hashlib.sha256(template.read_bytes()).hexdigest()}}}
    assert read_seed(config)["copy"] == "wt124-origen"
    with pytest.raises(ProfileError, match="incompatible"):
        read_seed({**config, "sha": "e" * 40})
    write_private(ref, {**origin, "copy": "wt124-otra"})
    with pytest.raises(ProfileError, match="huella"):
        read_seed(config)
