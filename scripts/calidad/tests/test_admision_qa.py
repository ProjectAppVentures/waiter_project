"""Pruebas del contrato de admisión que corre sin MySQL ni navegador."""
import hashlib
import json
import subprocess
from copy import deepcopy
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
    from admision_qa import mark_delivery, validate_receipts

    result = validate_receipts(*admission, issued_at)
    mark_delivery(result, issued_at)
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
    record_event(path, packet, "I", "2026-12-13T20:00:02Z", "verificacion-inicial")
    record_event(path, packet, "fallo", "2026-12-13T20:00:30Z", "recibo-incompatibilidad")
    retry = {**packet, "intento": "wt124-i2", "copia": COPY, "reintento_de": packet["intento"]}
    record_event(path, retry, "reintento", "2026-12-13T20:00:31Z", "vuelta-al-frio")
    technical["admision"]["intento"] = browser["admision"]["intento"] = retry["intento"]
    technical["I"] = "2026-12-13T20:00:32Z"
    technical["F"] = "2026-12-13T20:00:40Z"
    technical["entrega_utc"] = "2026-12-13T20:00:45Z"
    refs = {"tecnico": hashlib.sha256(b"t").hexdigest(), "navegador": hashlib.sha256(b"n").hexdigest()}
    first = certify(path, retry, technical, browser, refs, technical)
    monkeypatch.setattr("admision_qa.now", lambda: "2026-12-13T20:07:00Z")
    assert certify(path, retry, technical, browser, refs, technical) == first
    assert first["R"] == CLOCK
    assert first["I"] == "2026-12-13T20:00:02Z"
    assert first["I_del_intento_admitido"] == "2026-12-13T20:00:32Z"
    assert first["duraciones_ns"]["R_I"] == 2_000_000_000
    assert first["duraciones_ns"]["I_F"] == 38_000_000_000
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


@pytest.mark.parametrize("closed", ("parada", "devolucion", "fallo"))
def test_rechaza_emitir_l_con_recibos_anteriores_al_cierre(tmp_path, admission, monkeypatch, closed):
    # Falla si dos recibos que eran válidos todavía habilitan L con la copia devuelta o fallida.
    from admision_qa import certify, record_event

    packet, technical, browser = admission
    path = tmp_path / "registro.json"
    tmp_path.chmod(0o700)
    monkeypatch.setattr("admision_qa.now", lambda: "2026-12-13T20:05:01Z")
    record_event(path, packet, closed, "2026-12-13T20:01:30Z", "recibo-cierre")
    refs = {"tecnico": "e" * 64, "navegador": "f" * 64}
    with pytest.raises(ProfileError, match="intento vigente"):
        certify(path, packet, technical, browser, refs, technical)
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state["entrega"] is None
    assert [row["evento"] for row in state["eventos"]] == ["R", closed]


def test_el_acto_tecnico_requiere_primero_l_vigente(tmp_path, admission, monkeypatch):
    # Falla si la primera acción técnica se anota antes de L o después de la parada.
    from admision_qa import certify, record_event

    packet, technical, browser = admission
    path = tmp_path / "registro.json"
    tmp_path.chmod(0o700)
    monkeypatch.setattr("admision_qa.now", lambda: "2026-12-13T20:05:01Z")
    refs = {"tecnico": "e" * 64, "navegador": "f" * 64}
    with pytest.raises(ProfileError, match="entrega válida"):
        record_event(path, packet, "primer_acto_tecnico", "2026-12-13T20:04:59Z", "acto-prematuro")

    certify(path, packet, technical, browser, refs, technical)
    monkeypatch.setattr("admision_qa.now", lambda: "2026-12-13T20:05:10Z")
    first = record_event(path, packet, "primer_acto_tecnico", "2026-12-13T20:05:02Z", "acto-neutro")
    assert first["desde_dev_listo_ns"] == 1_000_000_000
    record_event(path, packet, "parada", "2026-12-13T20:05:06Z", "recibo-parada")
    with pytest.raises(ProfileError, match="copia vigente"):
        record_event(path, packet, "primer_acto_tecnico", "2026-12-13T20:05:07Z", "acto-despues-de-parar")


def test_dos_recibos_de_un_arranque_anterior_no_generan_l(tmp_path, admission, monkeypatch):
    # Falla si unos recibos coherentes entre sí certifican otro arranque de la misma copia.
    from admision_qa import certify

    packet, technical, browser = admission
    path = tmp_path / "registro.json"
    tmp_path.chmod(0o700)
    monkeypatch.setattr("admision_qa.now", lambda: "2026-12-13T20:04:50Z")
    live = deepcopy(technical)
    live["entorno"]["identity"]["api"]["boot_id"] = "api-reiniciada"
    live["entrega_utc"] = "2026-12-13T20:04:49Z"
    refs = {"tecnico": "e" * 64, "navegador": "f" * 64}
    with pytest.raises(ProfileError, match="arranque vigente"):
        certify(path, packet, technical, browser, refs, live)
    assert not path.exists()


@pytest.mark.parametrize("cambio", ("reinicio_fe", "reinicio_api", "devolucion"))
def test_repetir_l_con_mismas_huellas_requiere_la_copia_y_su_arranque_vigentes(tmp_path, admission, monkeypatch, cambio):
    # Falla si una certificación idempotente devuelve como vigente el DEV LISTO histórico.
    from admision_qa import certify, record_event

    packet, technical, browser = admission
    path = tmp_path / "registro.json"
    tmp_path.chmod(0o700)
    refs = {"tecnico": "e" * 64, "navegador": "f" * 64}
    monkeypatch.setattr("admision_qa.now", lambda: "2026-12-13T20:04:50Z")
    live = deepcopy(technical)
    live["entrega_utc"] = "2026-12-13T20:04:49Z"
    first = certify(path, packet, technical, browser, refs, live)

    monkeypatch.setattr("admision_qa.now", lambda: "2026-12-13T20:05:10Z")
    live["entrega_utc"] = "2026-12-13T20:05:09Z"
    assert certify(path, packet, technical, browser, refs, live) == first
    assert first["L"] == "2026-12-13T20:04:50Z"

    reason = "arranque vigente"
    if cambio == "devolucion":
        record_event(path, packet, "devolucion", "2026-12-13T20:05:09Z", "recibo-devolucion")
        reason = "intento vigente"
    else:
        component = "frontend" if cambio == "reinicio_fe" else "api"
        live["entorno"]["identity"][component]["boot_id"] = "nuevo-arranque"

    history = path.read_bytes()
    with pytest.raises(ProfileError, match=reason):
        certify(path, packet, technical, browser, refs, live)
    assert path.read_bytes() == history
    assert json.loads(history)["entrega"] == first



def test_l_toma_la_hora_final_si_el_cotejo_cruza_los_300_segundos(tmp_path, admission, monkeypatch):
    # Falla si se usa para L la hora de entrada a la comprobación definitiva.
    import admision_qa

    packet, technical, browser = admission
    path = tmp_path / "registro.json"
    tmp_path.chmod(0o700)
    clock = {"now": "2026-12-13T20:04:59.999Z"}
    original = admision_qa.validate_receipts

    def review_receipts(*args):
        verified = original(*args)
        clock["now"] = "2026-12-13T20:05:00.000Z"
        return verified

    monkeypatch.setattr(admision_qa, "now", lambda: clock["now"])
    monkeypatch.setattr(admision_qa, "validate_receipts", review_receipts)
    refs = {"tecnico": "e" * 64, "navegador": "f" * 64}
    first = admision_qa.certify(path, packet, technical, browser, refs, technical)
    assert first["L"] == "2026-12-13T20:05:00.000Z"
    assert first["duracion_ns"] == 300_000_000_000
    assert first["resultado"] == "fuera_de_meta"
    latest = json.loads(path.read_text(encoding="utf-8"))["eventos"][-1]
    assert latest["evento"] == "L"
    assert latest["hecho_utc"] == latest["registro_utc"] == first["L"]

    clock["now"] = "2026-12-13T20:06:00Z"
    assert admision_qa.certify(path, packet, technical, browser, refs, technical) == first


def test_cliente_mysql_usa_solo_el_complemento_verificado_de_la_copia(tmp_path):
    # Falla si se acepta un complemento ajeno o si el complemento cambia después de la cualificación.
    from seed_perfil_qa import mysql_client_environment

    state = tmp_path / "copia"
    state.mkdir(mode=0o700)
    plugin = state / "caching_sha2_password.so"
    plugin.write_bytes(b"complemento ficticio")
    config = {"state_dir": str(state),
              "mysql_client": {"plugin": str(plugin), "sha256": hashlib.sha256(plugin.read_bytes()).hexdigest()}}
    assert mysql_client_environment(config) == {"MARIADB_PLUGIN_DIR": str(state)}
    with pytest.raises(ProfileError, match="estado privado"):
        mysql_client_environment({**config, "state_dir": str(tmp_path / "otra")})
    plugin.write_bytes(b"complemento modificado")
    with pytest.raises(ProfileError, match="huella"):
        mysql_client_environment(config)
    assert mysql_client_environment({"state_dir": str(state)}) == {}
