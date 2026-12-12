"""Comercio Wompi local de lectura para WT-093-C04."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.request import urlopen
import os
import secrets

CASE = "WT-093-C04"
HOST = "127.0.0.1"
PORT = 8128
URL = f"http://{HOST}:{PORT}"
METHOD = "BANCOLOMBIA_QR"


def directorio():
    path = Path(os.environ["WAITER_C04_DIR"])
    if not path.is_absolute() or not path.is_dir():
        raise SystemExit(f"{CASE} requiere un directorio privado de la ronda.")
    return path


def preparar():
    propio = secrets.token_hex(8)
    config = {
        "organization": f"qa-c04-{propio}",
        "public_key": f"pub_test_{secrets.token_hex(16)}",
        "master_keys": f"c04:{secrets.token_urlsafe(32)}",
        "acceptance": secrets.token_urlsafe(24),
        "personal_data": secrets.token_urlsafe(24),
    }
    with (directorio() / "proveedor.json").open("x", encoding="utf-8") as handle:
        json.dump(config, handle)


def configuracion():
    return json.loads((directorio() / "proveedor.json").read_text(encoding="utf-8"))


def estado(config):
    with urlopen(f"{URL}/health", timeout=5) as response:
        body = json.load(response)
    if (body["case"], body["environment"], body["organization"]) != (CASE, "test", config["organization"]):
        raise RuntimeError(f"El proveedor de loopback no pertenece al montaje de {CASE}.")
    return {"environment": body["environment"], "creation_posts": body["creation_posts"], "transactions": body["transactions"]}


class Simulador(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        # Las claves y URLs de acceso permanecen en el directorio privado del runner.
        return

    def responder(self, codigo, datos):
        cuerpo = json.dumps(datos).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_GET(self):
        config = self.server.config
        if self.path == "/health":
            with self.server.lock:
                posts = self.server.creation_posts
            self.responder(200, {
                "case": CASE, "environment": "test", "organization": config["organization"],
                "creation_posts": posts, "transactions": 0,
            })
            return
        if self.path == "/v1/merchants/info" and secrets.compare_digest(
            self.headers.get("x-merchant-public-key", ""), config["public_key"]
        ):
            self.responder(200, {"data": {
                "name": f"Comercio ficticio {CASE}",
                "accepted_payment_methods": [METHOD],
                "presigned_acceptance": {"acceptance_token": config["acceptance"], "permalink": f"{URL}/condiciones"},
                "presigned_personal_data_auth": {
                    "acceptance_token": config["personal_data"], "permalink": f"{URL}/datos",
                },
            }})
            return
        self.responder(404, {"error": "local_not_found"})

    def do_POST(self):
        if self.path == "/v1/transactions":
            with self.server.lock:
                self.server.creation_posts += 1
        self.responder(405, {"error": "local_read_only"})


def servir():
    with ThreadingHTTPServer((HOST, PORT), Simulador) as servidor:
        servidor.config = configuracion()
        servidor.lock = Lock()
        servidor.creation_posts = 0
        servidor.serve_forever()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operacion", choices=("preparar", "servir"))
    args = parser.parse_args()
    if args.operacion == "preparar":
        preparar()
    else:
        servir()
