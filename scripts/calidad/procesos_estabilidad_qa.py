
"""Plazos y diagnóstico de procesos propios del arranque ordinario de QA."""

import hashlib
import json
import os
import signal
import subprocess
from contextlib import suppress
from time import monotonic, monotonic_ns

from recursos_qa import now
from seed_perfil_qa import ProfileError, remaining, require

DATA_LIMIT = 300
GRANT_LIMIT = 30
DIAGNOSTIC_MARGIN = 10
# docker run, espera MySQL, concesión del esquema, datos, API y Next, y comprobaciones de salida.
MOUNT_LIMIT = 180 + 90 + GRANT_LIMIT + DATA_LIMIT + 2 * 120 + DIAGNOSTIC_MARGIN
STOP_LIMIT = 120
MOUNT_DEADLINE_ENV = "WAITER_QA_MONTAJE_FIN_NS"
DATA_MARGIN_REPORT = "Margen de datos QA: "
DATA_MARGIN_CAUSE = "margen_datos_insuficiente"
DATA_MARGIN_PHASE = "preparacion_datos"


def ordinary_data_budget(config, *, reserve=0):
    available = remaining(config, None, allow_expired=True)
    deadline = os.getenv(MOUNT_DEADLINE_ENV)
    if deadline is not None:
        require(deadline.isascii() and deadline.isdecimal() and len(deadline) <= 20,
                "El plazo del lanzador ordinario no es verificable.")
        available = min(available, (int(deadline) - monotonic_ns()) / 1_000_000_000)
    margin = DIAGNOSTIC_MARGIN + reserve
    if available <= margin:
        raise DataBudgetFailure(max(0, available), margin)
    return min(DATA_LIMIT, available - margin)


def refused_data_margin(result):
    if result.returncode != 2 or result.stdout.strip():
        return None
    _, separator, line = ("\n" + result.stderr).rpartition("\n" + DATA_MARGIN_REPORT)
    if not separator:
        return None
    try:
        balance = json.loads(line.partition("\n")[0])
        available = balance["saldo_disponible_s"]
        margin = balance["margen_requerido_s"]
    except (ValueError, TypeError, KeyError):
        return None
    if (type(margin) is int and margin in (DIAGNOSTIC_MARGIN, DIAGNOSTIC_MARGIN + GRANT_LIMIT)
            and type(available) in (int, float) and 0 <= available <= margin):
        return {"saldo_disponible_s": available, "margen_requerido_s": margin}
    return None


def run_private(command, *, cwd, env, timeout):
    """Recoge la salida y, al vencer el plazo, termina el grupo creado para este hijo."""
    with subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, start_new_session=True) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except (subprocess.TimeoutExpired, InterruptedError, KeyboardInterrupt):
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            finally:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def output_sha(value):
    if isinstance(value, str):
        value = value.encode("utf-8")
    return hashlib.sha256(value or b"").hexdigest()


class ProcessFailure(ProfileError):
    def __init__(self, message, *, phase, cause, start, limit, observation=None, status=2):
        super().__init__(message)
        self.status = status if 0 < status <= 125 else 1
        self.diagnostic = {
            "fase": phase, "causa": cause, "inicio_utc": start[0], "fin_utc": now(),
            "duracion_s": round(monotonic() - start[1], 3), "limite_s": limit,
            "codigo_hijo": getattr(observation, "returncode", None),
            "tipo_nativo": type(observation).__name__ if isinstance(observation, BaseException) else None,
            "stdout_sha256": output_sha(getattr(observation, "stdout", None)),
            "stderr_sha256": output_sha(getattr(observation, "stderr", None)),
        }


class DataBudgetFailure(ProcessFailure):
    def __init__(self, available, margin):
        super().__init__("No queda margen para preparar los datos y registrar el diagnóstico.",
                         phase=DATA_MARGIN_PHASE, cause=DATA_MARGIN_CAUSE, start=(now(), monotonic()), limit=DATA_LIMIT)
        self.balance = {"saldo_disponible_s": round(available, 3), "margen_requerido_s": margin}
        self.diagnostic.update(self.balance)

    def report(self):
        return DATA_MARGIN_REPORT + json.dumps(self.balance)
