"""Aislamiento global de los tests respecto a producción (H4 — log hygiene).

Los tests del supervisor NUNCA deben escribir en ``logs/supervisor.log`` ni en
``logs/supervisor_state.json`` de producción (el operador diagnostica con esos
archivos; una línea sintética de emergencia escrita por un test los vuelve
intrusted). Dos capas:

1. **Redirección por env var (import-time)**: ``RTB_SUPERVISOR_LOGS_DIR``
   apunta a un tmpdir fresco ANTES de que cualquier módulo de test importe
   ``scripts.supervisor`` (sus constantes de path se computan al importar, y
   algunos módulos lo importan en tiempo de colección). Tiene que ser una env
   var y no un monkeypatch de atributo: sobrevive ``importlib.reload(sup)`` y
   se propaga a cualquier subproceso lanzado por accidente.

2. **Fixture autouse por test**: limpia los handlers agregados al logger
   singleton ``logging.getLogger("supervisor")`` (un ``RotatingFileHandler``
   agregado por ``_setup_logging()`` persistiría el resto de la sesión pytest)
   y arma un tripwire sobre los archivos REALES de producción: si un test
   futuro encuentra un camino nuevo hacia ellos, falla ruidosamente acá.
"""

import logging
import os
import tempfile
from pathlib import Path

import pytest

# ── Capa 1: redirigir los paths del supervisor ANTES de cualquier import ────
if not os.environ.get("RTB_SUPERVISOR_LOGS_DIR"):
    os.environ["RTB_SUPERVISOR_LOGS_DIR"] = tempfile.mkdtemp(prefix="rtb-test-logs-")

# El tripwire vigila PRODUCCIÓN: se computa desde la ubicación de ESTE archivo
# (backend/tests/conftest.py → repo root /logs), independiente del (ya
# overrideado) LOGS_DIR del supervisor.
_REPO_LOGS_DIR = Path(__file__).resolve().parent.parent.parent / "logs"
_PROD_SUPERVISOR_LOG = _REPO_LOGS_DIR / "supervisor.log"
_PROD_SUPERVISOR_STATE = _REPO_LOGS_DIR / "supervisor_state.json"


def _mtime_ns(path: Path) -> int | None:
    """mtime en ns del archivo, o None si no existe (skip limpio)."""
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


@pytest.fixture(autouse=True)
def _supervisor_log_hygiene():
    """Capa 2: mata el leak del handler-singleton + tripwire de producción."""
    sup_logger = logging.getLogger("supervisor")
    handlers_before = list(sup_logger.handlers)
    log_mtime_before = _mtime_ns(_PROD_SUPERVISOR_LOG)
    state_mtime_before = _mtime_ns(_PROD_SUPERVISOR_STATE)

    yield

    # Remover y cerrar cualquier handler agregado DURANTE el test. Sin esto,
    # un _setup_logging() de un test deja un file handler vivo que escribe
    # las líneas sintéticas de TODOS los tests posteriores.
    for handler in list(sup_logger.handlers):
        if handler not in handlers_before:
            sup_logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass

    # Tripwire (defensa en profundidad). Si esto dispara: o el test tocó
    # producción por un camino nuevo (bug del test), o hay un supervisor LIVE
    # corriendo en ESTE checkout mientras corrés pytest (pará el supervisor o
    # exportá RTB_SUPERVISOR_LOGS_DIR en su entorno de proceso).
    assert _mtime_ns(_PROD_SUPERVISOR_LOG) == log_mtime_before, (
        f"TRIPWIRE H4: el test modificó el log de PRODUCCIÓN "
        f"{_PROD_SUPERVISOR_LOG} — los tests deben escribir solo bajo "
        f"RTB_SUPERVISOR_LOGS_DIR"
    )
    assert _mtime_ns(_PROD_SUPERVISOR_STATE) == state_mtime_before, (
        f"TRIPWIRE H4: el test modificó el estado de PRODUCCIÓN "
        f"{_PROD_SUPERVISOR_STATE} — los tests deben escribir solo bajo "
        f"RTB_SUPERVISOR_LOGS_DIR"
    )
