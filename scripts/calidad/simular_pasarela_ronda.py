"""Proveedor Wompi de prueba de WT-092-C01, adaptado de la fixture de Estabilidad."""

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ORGANIZACION = "wt092c01-a"
SEDE = "sede-uno"
ORIGEN = "http://menu.localhost:3117"
PUERTO = 8127
URL_PROVEEDOR = f"http://127.0.0.1:{PUERTO}/v1"
IMPORTE = 1_500_000
METODO = "BANCOLOMBIA_QR"
COMPRADOR = "visitante-wt092@example.invalid"
REFERENCIA = re.compile(r"waiter-[0-9a-f]{32}")
ID_PROVEEDOR = re.compile(r"sim092-[0-9a-f]{32}")
RETORNO = re.compile(re.escape(f"{ORIGEN}/{ORGANIZACION}/{SEDE}/reserva/") + r"[A-Za-z0-9_-]{32}")


def directorio():
    ruta = Path(os.environ["WAITER_ANTICIPO_RONDA_DIR"])
    if not ruta.is_dir() or ruta.resolve() != ruta or ruta.stat().st_uid != os.geteuid() or ruta.stat().st_mode & 0o077:
        raise RuntimeError("El simulador requiere un directorio privado y propio del runner.")
    return ruta


def configuracion():
    ruta = directorio() / "config.json"
    with os.fdopen(os.open(ruta, os.O_RDONLY | os.O_NOFOLLOW), encoding="utf-8") as archivo:
        return json.load(archivo)


def preparar():
    ruta = directorio()
    config = {
        "llave_maestra": "ronda092:" + secrets.token_urlsafe(32),
        "llave_publica": "pub_test_wt092_" + secrets.token_hex(12),
        "credenciales": {
            "private_key": "prv_test_wt092_" + secrets.token_hex(12),
            "integrity": "sim092_" + secrets.token_hex(16),
            "events": "sim092_" + secrets.token_hex(16),
        },
        "aceptacion": "sim092-aceptacion",
        "datos": "sim092-datos",
    }
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(ruta / "config.json", flags, 0o600), "w", encoding="utf-8") as archivo:
        json.dump(config, archivo)
    with closing(sqlite3.connect(ruta / "proveedor.sqlite3")) as db, db:
        db.execute("""CREATE TABLE envios (
            reference TEXT PRIMARY KEY, provider_id TEXT UNIQUE NOT NULL, submissions INTEGER NOT NULL
        )""")


def envios():
    ruta = (directorio() / "proveedor.sqlite3").as_uri()
    with closing(sqlite3.connect(f"{ruta}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(fila) for fila in db.execute("SELECT * FROM envios ORDER BY reference")]


def transaccion(referencia, proveedor_id):
    return {"id": proveedor_id, "reference": referencia, "amount_in_cents": IMPORTE, "currency": "COP",
            "payment_method_type": METODO, "status": "APPROVED", "payment_method": {"extra": {}}}


class Simulador(BaseHTTPRequestHandler):
    def log_message(self, *_):
        # El artefacto de CI recoge sólo resultados saneados del escenario.
        return

    def responder(self, codigo, datos):
        cuerpo = json.dumps(datos).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def autenticado(self):
        return hmac.compare_digest(self.headers.get("Authorization", ""),
                                   "Bearer " + self.server.config["credenciales"]["private_key"])

    def do_GET(self):
        config = self.server.config
        if self.path == "/health":
            self.responder(200, {"modo": "test", "caso": "WT-092-C01"})
            return
        if self.path == "/v1/merchants/info" and hmac.compare_digest(
            self.headers.get("x-merchant-public-key", ""), config["llave_publica"]
        ):
            enlace = f"{ORIGEN}/{ORGANIZACION}/{SEDE}/"
            self.responder(200, {"data": {
                "name": "Simulación local WT-092", "accepted_payment_methods": [METODO],
                "presigned_acceptance": {"acceptance_token": config["aceptacion"], "permalink": enlace + "#condiciones"},
                "presigned_personal_data_auth": {"acceptance_token": config["datos"], "permalink": enlace + "#datos"},
            }})
            return
        prefijo = "/v1/transactions/"
        proveedor_id = self.path.removeprefix(prefijo)
        if self.path.startswith(prefijo) and ID_PROVEEDOR.fullmatch(proveedor_id) and self.autenticado():
            with closing(sqlite3.connect(directorio() / "proveedor.sqlite3", timeout=4)) as db:
                fila = db.execute("SELECT reference FROM envios WHERE provider_id = ?", (proveedor_id,)).fetchone()
            if fila:
                self.responder(200, {"data": transaccion(fila[0], proveedor_id)})
                return
        self.responder(404, {"error": "local_not_found"})

    def do_POST(self):
        if self.path != "/v1/transactions" or not self.autenticado():
            self.responder(404, {"error": "local_not_found"})
            return
        config = self.server.config
        try:
            longitud = int(self.headers.get("Content-Length", "0"))
            if not 1 <= longitud <= 8192:
                raise ValueError
            datos = json.loads(self.rfile.read(longitud))
            referencia = datos["reference"]
            metodo = datos["payment_method"]
            integridad = config["credenciales"]["integrity"]
            firma = hashlib.sha256(f"{referencia}{IMPORTE}COP{integridad}".encode()).hexdigest()
            if not (
                REFERENCIA.fullmatch(referencia) and type(datos["amount_in_cents"]) is int
                and datos["amount_in_cents"] == IMPORTE and datos["currency"] == "COP"
                and metodo["type"] == METODO and metodo["sandbox_status"] == "APPROVED"
                and datos["customer_email"] == COMPRADOR and RETORNO.fullmatch(datos["redirect_url"])
                and datos["acceptance_token"] == config["aceptacion"] and datos["accept_personal_auth"] == config["datos"]
                and hmac.compare_digest(datos["signature"], firma)
            ):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            self.responder(400, {"error": "local_fixture_input"})
            return
        proveedor_id = f"sim092-{referencia[7:]}"
        with closing(sqlite3.connect(directorio() / "proveedor.sqlite3", timeout=4)) as db, db:
            db.execute("INSERT INTO envios VALUES (?, ?, 1) "
                       "ON CONFLICT(reference) DO UPDATE SET submissions = submissions + 1", (referencia, proveedor_id))
        self.responder(201, {"data": transaccion(referencia, proveedor_id)})


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("accion", choices=("preparar", "servir"))
    if parser.parse_args().accion == "preparar":
        preparar()
    else:
        with ThreadingHTTPServer(("127.0.0.1", PUERTO), Simulador) as servidor:
            servidor.config = configuracion()
            servidor.serve_forever()
