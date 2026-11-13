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

**Coexistencia con un supervisor VIVO (C1 — JD round 1):** el loop de
producción persiste su heartbeat en ``supervisor_state.json`` cada ~30 s y
escribe ``supervisor.log``/``backend.log`` continuamente. El tripwire NO debe
acusar falsamente a un test por esas escrituras EXTERNAS: al inicio de la
sesión pytest se detecta UNA vez si hay un supervisor vivo (heartbeat fresco
o PID vivo en el state real) y, si lo hay, el tripwire se desactiva para toda
la sesión con un warning ruidoso. La Capa 1 (env var) sigue garantizando el
aislamiento; el tripwire es solo defensa en profundidad. Correr pytest y el
supervisor a la vez NUNCA debe ser mutuamente excluyente.
"""

import atexit
import json
import logging
import os
import shutil
import tempfile
import warnings
from datetime import datetime, timezone
from pathlib import Path

import pytest

# Placeholder Binance credentials for env-less worktrees/CI (same convention as
# backend_nautilus/tests/conftest.py): backend.config.Settings requires them at
# import time. ``setdefault`` never clobbers a real process environment value;
# tests are expected to mock exchange clients and must not rely on real keys.
os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

# ── Capa 1: redirigir los paths del supervisor ANTES de cualquier import ────
if not os.environ.get("RTB_SUPERVISOR_LOGS_DIR"):
    _TEST_LOGS_DIR = tempfile.mkdtemp(prefix="rtb-test-logs-")
    os.environ["RTB_SUPERVISOR_LOGS_DIR"] = _TEST_LOGS_DIR
    # W1: no dejar un tmpdir huérfano por corrida en %TEMP%. Best-effort: en
    # Windows un handle vivo puede impedir el borrado — no debe fallar la run.
    atexit.register(shutil.rmtree, _TEST_LOGS_DIR, ignore_errors=True)

# El tripwire vigila PRODUCCIÓN: se computa desde la ubicación de ESTE archivo
# (backend/tests/conftest.py → repo root /logs), independiente del (ya
# overrideado) LOGS_DIR del supervisor.
_REPO_LOGS_DIR = Path(__file__).resolve().parent.parent.parent / "logs"
_PROD_SUPERVISOR_LOG = _REPO_LOGS_DIR / "supervisor.log"
_PROD_SUPERVISOR_STATE = _REPO_LOGS_DIR / "supervisor_state.json"
# W2: vigilar TAMBIÉN backend.log/frontend.log — un test que escape del
# aislamiento vía _rotate_backend_log/_start_uvicorn los tocaría sin tripwire.
_PROD_WATCHED_FILES = (
    _PROD_SUPERVISOR_LOG,
    _PROD_SUPERVISOR_STATE,
    _REPO_LOGS_DIR / "backend.log",
    _REPO_LOGS_DIR / "frontend.log",
)

# El loop del supervisor late cada ~30 s (HEALTH_INTERVAL_S). Un heartbeat más
# joven que 3 latidos perdidos = supervisor vivo.
_LIVE_HEARTBEAT_FRESH_S = 90.0


def _pid_alive(pid: int) -> bool:
    """True si ``pid`` es un proceso vivo. Best-effort, nunca levanta.

    En Windows NO usar ``os.kill(pid, 0)`` (con sig!=CTRL_* llama
    TerminateProcess — MATARÍA al supervisor que queremos detectar). Se usa
    OpenProcess + GetExitCodeProcess==STILL_ACTIVE vía ctypes. Un falso
    positivo por reutilización de PID solo desactiva el tripwire (fail-safe:
    la Capa 1 sigue aislando).
    """
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            ERROR_ACCESS_DENIED = 5
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid
            )
            if not handle:
                # ACCESS_DENIED ⇒ el proceso EXISTE (corre elevado/otra cuenta):
                # NO colapsar "no pude abrirlo" en "muerto" — daría un falso
                # negativo que reactiva el tripwire y el flake que C1 elimina.
                return kernel32.GetLastError() == ERROR_ACCESS_DENIED
            try:
                exit_code = ctypes.c_ulong()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                return bool(ok) and exit_code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        os.kill(pid, 0)  # POSIX: señal 0 = probe sin efecto
        return True
    except OSError:
        return False
    except Exception:
        return False


def _live_supervisor_detected(state_path: Path) -> bool:
    """True si el state REAL evidencia un supervisor vivo en este checkout.

    Vivo ⇔ heartbeat fresco (< _LIVE_HEARTBEAT_FRESH_S) O algún PID persistido
    (``supervisor_pid``/``supervisor_heartbeat_pid``/``backend_pid``) sigue vivo.
    Se incluye ``backend_pid`` porque un uvicorn HUÉRFANO (supervisor muerto)
    sigue escribiendo ``backend.log`` en producción — sin este chequeo, W2
    (que ahora vigila backend.log) daría un falso positivo acusando al test.
    Cualquier error de lectura/parseo ⇒ False (sin evidencia = tripwire activo).
    """
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(state, dict):
        return False

    raw_beat = state.get("supervisor_heartbeat_at")
    if raw_beat:
        try:
            beat = datetime.fromisoformat(raw_beat)
            if beat.tzinfo is None:
                beat = beat.replace(tzinfo=timezone.utc)
            age_s = (datetime.now(timezone.utc) - beat).total_seconds()
            if 0 <= age_s < _LIVE_HEARTBEAT_FRESH_S:
                return True
        except (ValueError, TypeError):
            pass

    for key in ("supervisor_pid", "supervisor_heartbeat_pid", "backend_pid"):
        pid = state.get(key)
        if isinstance(pid, int) and _pid_alive(pid):
            return True
    return False


def _compute_tripwire_active() -> bool:
    """Decide UNA vez por sesión si el tripwire H4 corre. Emite el warning."""
    if _live_supervisor_detected(_PROD_SUPERVISOR_STATE):
        warnings.warn(
            "H4: supervisor en vivo detectado en este checkout — tripwire H4 "
            "desactivado para esta sesión pytest (sus escrituras externas de "
            "heartbeat/logs dispararían falsos positivos). El aislamiento por "
            "RTB_SUPERVISOR_LOGS_DIR sigue activo: los tests NO escriben en "
            "producción.",
            stacklevel=1,
        )
        return False
    return True


def _snapshot_one(path: Path) -> tuple[int, int] | None:
    """(mtime_ns, size) del archivo, o None si no existe (skip limpio)."""
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _prod_files_snapshot(paths=_PROD_WATCHED_FILES) -> dict[Path, tuple[int, int] | None]:
    """Snapshot (mtime_ns, size) de los archivos de producción vigilados."""
    return {path: _snapshot_one(path) for path in paths}


def _assert_prod_files_unchanged(before: dict[Path, tuple[int, int] | None]) -> None:
    """Falla ruidosamente si algún archivo vigilado cambió durante el test.

    Compara (mtime_ns, size) — más robusto que mtime solo ante granularidad
    del filesystem. Solo se invoca cuando NO hay supervisor vivo, así que un
    cambio acá es una escritura del TEST a producción (bug del test).
    """
    for path, snapshot_before in before.items():
        assert _snapshot_one(path) == snapshot_before, (
            f"TRIPWIRE H4: el test modificó el archivo de PRODUCCIÓN {path} — "
            f"los tests deben escribir solo bajo RTB_SUPERVISOR_LOGS_DIR. "
            f"Si hay un supervisor corriendo en este checkout, detené el "
            f"supervisor antes de correr los tests o corré la suite desde un "
            f"worktree distinto. NUNCA exportes RTB_SUPERVISOR_LOGS_DIR en el "
            f"entorno del supervisor de producción: parte logs+estado en dos "
            f"(split-brain) y puede derrotar el guard de instancia única."
        )


@pytest.fixture(scope="session")
def _h4_tripwire_active() -> bool:
    """C1: detección de supervisor vivo UNA sola vez por sesión pytest."""
    return _compute_tripwire_active()


@pytest.fixture(autouse=True)
def _supervisor_log_hygiene(_h4_tripwire_active):
    """Capa 2: mata el leak del handler-singleton + tripwire de producción."""
    sup_logger = logging.getLogger("supervisor")
    handlers_before = list(sup_logger.handlers)
    snapshot_before = _prod_files_snapshot() if _h4_tripwire_active else None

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

    # Tripwire (defensa en profundidad). Gateado por sesión: con un supervisor
    # vivo las escrituras externas (heartbeat cada ~30 s, logs) causarían
    # falsos positivos — ver docstring del módulo.
    if snapshot_before is not None:
        _assert_prod_files_unchanged(snapshot_before)


@pytest.fixture(autouse=True)
def _clear_probability_klines_memo():
    """JD Round 2 FIX R2-5 — `backend/probability/features/klines_spine.py`
    memoizes resolved klines day-snapshots/dataframes in module-level dicts
    for the duration of ONE `runner.build_book()` call (cleared
    automatically there). Tests that call `klines_spine.*`/`runner.
    _resolve_*` DIRECTLY (bypassing `build_book`) — or reuse the SAME
    `(date, symbol, data_dir)` key across different tests with DIFFERENT
    monkeypatched loaders — would otherwise leak a stale cached result
    across tests. Clearing before AND after every test (session-wide, cheap
    — two small dict clears) keeps the memo test-isolated regardless of
    which test file/order touches it."""
    from backend.probability.features import klines_spine

    klines_spine.clear_memo()
    yield
    klines_spine.clear_memo()
