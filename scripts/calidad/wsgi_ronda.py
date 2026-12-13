"""Una aplicación de navegador para los dos comercios ficticios de la ronda."""

import os
from types import SimpleNamespace

import anticipo_ronda
import pasarela_modulos_ronda as modulos
import requests
import simular_pasarela_ronda as anticipo


def transporte_local(reserva, configuracion_modulos):
    base_anticipo = anticipo.URL_PROVEEDOR
    por_llave = {
        reserva["llave_publica"]: base_anticipo,
        "Bearer " + reserva["credenciales"]["private_key"]: base_anticipo,
        configuracion_modulos["public_key"]: modulos.URL + "/v1",
    }

    def request(metodo, url, *, headers, **opciones):
        llave = headers.get("x-merchant-public-key") or headers.get("Authorization")
        destino = por_llave.get(llave)
        if not destino or not url.startswith(base_anticipo + "/"):
            raise requests.RequestException("La solicitud no corresponde a los comercios ficticios de la ronda.")
        return requests.request(metodo, destino + url[len(base_anticipo):], headers=headers, **opciones)

    return SimpleNamespace(request=request, RequestException=requests.RequestException)


def aplicacion():
    from django.core.wsgi import get_wsgi_application

    reserva = anticipo.configuracion()
    configuracion_modulos = modulos.configuracion()
    os.environ["PAYMENTS_MASTER_KEYS"] = ",".join((reserva["llave_maestra"], configuracion_modulos["master_keys"]))
    anticipo_ronda.exigir_base_de_pruebas()
    modulos.estado(configuracion_modulos)
    app = get_wsgi_application()

    from experience_app.payments import wompi
    from turno_igual_ronda import install_actor_clock

    install_actor_clock()

    # Sólo este adaptador usa el transporte compuesto. Los clientes HTTP de Django conservan su configuración.
    wompi.BASES = {"test": anticipo.URL_PROVEEDOR}
    wompi.requests = transporte_local(reserva, configuracion_modulos)
    return app
