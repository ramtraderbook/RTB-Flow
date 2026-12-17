#!/usr/bin/env python3
"""Supervisor para RTB-Flow v1.0.

Mantiene el backend FastAPI, el frontend Vite y el DepthHFRecorder corriendo
24/7 con reinicio automático del backend y protección anti-loop.

Comportamiento del frontend:
  - Se arranca UNA VEZ al inicio (si el puerto 5173 no está ocupado).
  - Si se cae, NO se reinicia automáticamente (no es crítico).
  - Logs en logs/frontend.log (overwrite en cada arranque).

Uso:
  python scripts/supervisor.py start              # Foreground (Ctrl+C para detener)
  python scripts/supervisor.py start --daemon     # Background (Windows)
  python scripts/supervisor.py status             # Estado actual
  python scripts/supervisor.py log [--lines N]    # Ver log (default 50 líneas)
  python scripts/supervisor.py stop               # Detener todo (exit 1 si no se confirma)
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import hmac
import io
import json
import logging
import logging.handlers
import math
import os
import secrets
import signal
import socket
import stat
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

try:
    from scripts.recorder_status import uninitialized_recorder_status
    from scripts.supervisor_watchdog import SPLIT_L2_CAP_ENV, split_l2_cap
except ModuleNotFoundError:  # Ejecución directa: python scripts/<comando>.py
    from recorder_status import uninitialized_recorder_status
    from supervisor_watchdog import SPLIT_L2_CAP_ENV, split_l2_cap

# ── Forzar UTF-8 en stdout/stderr (Windows) ────────────────────────────────
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

try:
    import requests
except ImportError:
    if __name__ == "__main__":
        print("Error: instala 'requests' → pip install requests")
        sys.exit(1)
    requests = None

# ── Paths ───────────────────────────────────────────────────────────────────
ROOT_DIR = Path(__file__).resolve().parent.parent
# LOGS_DIR es overrideable vía env de PROCESO (RTB_SUPERVISOR_LOGS_DIR) para
# que tests/herramientas NUNCA escriban en los logs/estado de producción.
# Tiene que ser una env var y no un global seteable: sobrevive
# importlib.reload() (un atributo monkeypatcheado revierte a producción tras
# el reload) y se propaga a cualquier proceso hijo lanzado por accidente.
# Sin la var seteada, el comportamiento de producción es idéntico.
LOGS_DIR = Path(os.environ.get("RTB_SUPERVISOR_LOGS_DIR") or (ROOT_DIR / "logs"))
LOG_PATH = LOGS_DIR / "supervisor.log"
BACKEND_LOG_PATH = LOGS_DIR / "backend.log"
FRONTEND_LOG_PATH = LOGS_DIR / "frontend.log"
STATE_PATH = LOGS_DIR / "supervisor_state.json"
FRONTEND_DIR = ROOT_DIR / "frontend"

# ── Constantes ──────────────────────────────────────────────────────────────
BASE_URL = "http://localhost:8000/api"
HEALTH_INTERVAL_S = 30       # segundos entre health checks
HEALTH_TIMEOUT_S = 5         # timeout HTTP para el health check
RECORDER_WARM_WAIT_S = 10    # espera tras arranque (conexiones WS de Binance)


def _env_nonneg_int(name: str, default: int) -> int:
    """Non-negative int from a PROCESS env var, else the default. (Read from
    os.environ, NOT .env — same convention as the L2 recorder tuning vars.)"""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw.strip())
    except ValueError:
        return default
    return parsed if parsed >= 0 else default


# ── Startup-clamp deferred warnings (fixes C8) ────────────────────────────────
# The budget clamps below (and the C9 cold>=steady clamp) run at IMPORT time,
# BEFORE _setup_logging() has attached any handler — and `start --daemon` spawns
# the child with stderr=DEVNULL, so a warning logged here is silently lost in the
# primary 24/7 mode. Buffer the messages instead and surface them once real
# logging exists (start of _setup_logging) AND at the top of every CLI command,
# so a misconfigured override is never swallowed.
_STARTUP_CLAMP_WARNINGS: list[str] = []


def _buffer_startup_clamp_warning(message: str) -> None:
    """Record a clamp warning to be flushed once logging/CLI output exists."""
    _STARTUP_CLAMP_WARNINGS.append(message)


def _flush_startup_clamp_warnings_to_logger() -> None:
    """Emit buffered clamp warnings through the real logger (called by _setup_logging)."""
    for message in _STARTUP_CLAMP_WARNINGS:
        logger.warning("%s", message)


def _print_startup_clamp_warnings() -> None:
    """Print buffered clamp warnings to stdout so a CLI operator always sees them."""
    for message in _STARTUP_CLAMP_WARNINGS:
        print(f"[supervisor] {message}")


# ── Backend startup budgets (fixes F — corrected in round 2, C2) ──────────────
# EVERY backend start spawns a fresh uvicorn (_start_uvicorn), and EVERY uvicorn
# boot runs lifespan() → orderflow_module.initialize()/depth_module.initialize()
# → the historical indicator seeding (klines/OI) with NO skip-if-already-seeded
# guard. So a "steady-state" restart re-seeds EXACTLY like a cold start: the
# seeding cost is paid on every restart, not only on the first boot.
#
# The original Fix F split (steady 45s / cold 90s) was therefore WRONG: it left
# degraded/RSS/crash restarts — the ones that fire precisely when the host is
# already slow — at the SHORTER 45s budget and reproduced finding F on the path
# that matters most. Correction: BOTH budgets must cover full seeding.
#   BACKEND_STARTUP_WAIT_S    (default 90)  — every restart, all of which re-seed.
#   BACKEND_COLD_START_WAIT_S (default 120) — the VERY FIRST boot additionally
#       pays cold OS page-cache / import costs ON TOP of the same seeding.
# The cold budget is larger ONLY for first-boot cold-cache overhead, NOT because
# steady-state skips seeding (it does not).
#
# Both are PROCESS env vars (read from os.environ, NOT .env — same convention as
# the L2 recorder / RSS-recycle tuning vars). A longer budget does NOT delay
# failure detection for a genuinely crashed process: _wait_for_backend bails the
# moment the uvicorn PID dies, so the budget only bounds the wait for a process
# that is alive-but-not-yet-serving.
#
# _env_nonneg_int accepts 0 → clamp to _STARTUP_WAIT_FLOOR_S so a 0/absurdly-small
# override cannot silently break startup. C9 (below) additionally enforces
# cold >= steady. Both clamps buffer a deferred warning (logging at import is
# lost — see _STARTUP_CLAMP_WARNINGS).
_STARTUP_WAIT_FLOOR_S = 10   # never wait less than this, whatever the env says


def _env_startup_budget(name: str, default: int) -> int:
    """Startup-wait budget from a PROCESS env var, floored at _STARTUP_WAIT_FLOOR_S."""
    value = _env_nonneg_int(name, default)
    if value < _STARTUP_WAIT_FLOOR_S:
        _buffer_startup_clamp_warning(
            f"{name}={value} es demasiado bajo; usando el piso de "
            f"{_STARTUP_WAIT_FLOOR_S}s para no romper el arranque."
        )
        return _STARTUP_WAIT_FLOOR_S
    return value


BACKEND_STARTUP_WAIT_S = _env_startup_budget("BACKEND_STARTUP_WAIT_S", 90)
BACKEND_COLD_START_WAIT_S = _env_startup_budget("BACKEND_COLD_START_WAIT_S", 120)

# C9: the cold-start budget MUST be at least the steady-state budget — cold pays
# first-boot overhead ON TOP of the same seeding, so it can never legitimately be
# smaller. If an env override inverts them, clamp cold UP to steady so the first
# boot never gets a SHORTER budget than a routine restart.
if BACKEND_COLD_START_WAIT_S < BACKEND_STARTUP_WAIT_S:
    _buffer_startup_clamp_warning(
        f"BACKEND_COLD_START_WAIT_S={BACKEND_COLD_START_WAIT_S} < "
        f"BACKEND_STARTUP_WAIT_S={BACKEND_STARTUP_WAIT_S}; subiendo el cold-start "
        f"al valor steady-state ({BACKEND_STARTUP_WAIT_S}s) — el primer arranque "
        "nunca debe tener menos presupuesto que un reinicio de régimen."
    )
    BACKEND_COLD_START_WAIT_S = BACKEND_STARTUP_WAIT_S


# ── Backend RSS proactive recycle (defense in depth) ─────────────────────────
# Historical growth (~430MB to several GB) was profiled: L2 whole-day parquet
# RMW and raw-trade retention were replaced by shards and O(1) aggregates.
# HF still rewrites its daily file; its allocation cost is a separate follow-up.
# See docs/archive/SUPERVISOR_12H_HEALTH_REPORT.md for the original evidence;
# those measurements are NOT evidence of a current leak. Keep this safety net
# for unexpected pressure, with cooperative-stop confirmation before restart.
# Default 2500 MB is retained from the historical pre-fix operating envelope.
# RSS growth/recycles warrant attribution (including native allocation peaks),
# not an assumption that either old root cause has returned. Recycles count
# toward the shared 3-in-10min cooldown; uptime grace limits restart churn.
# Process-env tunable: BACKEND_RSS_RECYCLE_MB=0 disables this safety net;
# BACKEND_RSS_RECYCLE_MIN_UPTIME_S protects a newly started backend.
BACKEND_RSS_RECYCLE_MB = _env_nonneg_int("BACKEND_RSS_RECYCLE_MB", 2500)
BACKEND_RSS_RECYCLE_MIN_UPTIME_S = _env_nonneg_int("BACKEND_RSS_RECYCLE_MIN_UPTIME_S", 1800)
RECORDER_RETRY_COUNT = 3     # intentos para iniciar el recorder
RECORDER_RETRY_WAIT_S = 5    # segundos entre intentos del recorder
COOLDOWN_RESTARTS = 3        # número de reinicios que activa cooldown
COOLDOWN_WINDOW_S = 600      # ventana deslizante (10 min)
COOLDOWN_DURATION_S = 1800   # duración del cooldown (30 min)
STATUS_LOG_INTERVAL_S = 7200 # log de estado cada 2 horas
PORT_KILL_WAIT_S = 3         # espera tras matar proceso en puerto 8000
# Debounce del HFRecorder: número de ciclos consecutivos con status no-running
# (timeout OR running=false) necesarios antes de intentar reiniciar el recorder.
# Esto evita falsos reinicios cuando el backend está temporalmente ocupado (LLM run,
# backtest pesado, lag del event loop) y el endpoint /recorder/depth-hf/status no
# responde a tiempo. Valor 2 = 2 ciclos × 30s = 60s de tolerancia mínima.
RECORDER_RESTART_CONSECUTIVE_FAILS = 2
# Debounce del L2RawRecorder — INTENCIONALMENTE alias, no un umbral
# independiente sin tunear (D5): ambos recorders viven en el mismo proceso
# backend y el mismo event loop, así que comparten el mismo perfil de lag
# (LLM run, backtest pesado) que motiva la tolerancia de 2 ciclos del
# HFRecorder (ver comentario arriba). Los CONTADORES de fallos consecutivos
# SÍ son independientes por diseño (l2_recorder_status_timeout_count /
# l2_recorder_not_running_count no se mezclan con los del HFRecorder) — solo
# el UMBRAL numérico es compartido. Si algún día el L2RawRecorder necesita
# tolerancia distinta (ej. su I/O es más pesado que el snapshot 1/s del
# HFRecorder), desacoplar reemplazando este alias por su propia constante
# tuneada — no hay ningún otro código que asuma que son el mismo valor.
L2_RECORDER_RESTART_CONSECUTIVE_FAILS = RECORDER_RESTART_CONSECUTIVE_FAILS

# ── Forced recycle escalation (fixes B) ──────────────────────────────────────
# A backend degraded enough that confirm_stop can't flush its recorders can
# never be restarted gracefully — it only recycles by fully crashing, after
# hours of degraded live data. After this many consecutive confirm_stop-aborted
# restarts, _restart_backend escalates to a forced recycle (best-effort flush of
# BOTH recorders + bounded safe-stop wait, then kill regardless). Reaching 3
# aborts takes SEVERAL MINUTES, not ~90s: each degraded-path attempt must first
# re-accumulate 3 hot-path-degraded cycles (~30s each) before it even calls
# _restart_backend, so ~4-15 min of being stuck. The 3-restarts-in-10min cooldown
# remains the backstop against a recycle storm. The streak is session-scoped
# (reset at supervisor boot) and consumed when a forced recycle fires.
FORCED_RECYCLE_ABORT_THRESHOLD = 3

# ── Recorder stop budgets (F3b/F3c) ─────────────────────────────────────────
# The recorder /stop endpoints drain in-flight flush tasks and run a FINAL
# synchronous parquet flush — on a bloated backend that routinely exceeds the
# old 10s client cap. The stop POST gets min(this ceiling, max_wait_s):
# proportional to the caller's budget, but never unbounded. W2: BOTH call
# sites (the automated restart path in _restart_backend and the manual
# cmd_stop teardown) now grant max_wait_s = this ceiling, so the full 30s
# actually binds — with the old 15s restart budget the effective POST timeout
# was min(30, 15) = 15s and this constant documented a budget no caller
# granted. If the POST still times out client-side, the /status poll (bounded
# by max_wait_s) is the authoritative confirmation — the server-side stop
# usually completes moments later. Worst case per recorder = POST timeout +
# max_wait_s poll, both capped; the restart-path heartbeat stays fresh via
# the W13 beats.
RECORDER_STOP_POST_TIMEOUT_CEILING_S = 30.0
# After a timeout-flavoured confirm_stop abort, how long the aborted-restart
# path waits for the recorders to SETTLE (running again, or stopped with the
# writer_lock released) before re-ensuring them — re-POSTing /start while the
# server-side stop() still holds the writer_lock is a guaranteed HTTP 500.
RECORDER_STOP_SETTLE_WAIT_S = 20.0

# ── No-response backoff ──────────────────────────────────────────────────────
# When the backend stops responding entirely (health check returns None), the
# supervisor applies exponential backoff before declaring it dead.
# This distinguishes transient load (busy) from genuine crashes (dead).
NO_RESPONSE_BACKOFF_BASE_S = 5        # base backoff on first no-response
NO_RESPONSE_BACKOFF_CEILING_S = 90    # after this many seconds, declare dead
WRITER_MARKER_CORRUPT_GRACE_S = 5.0   # preserve fresh partial marker writes

# Windows process creation flags
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
# Sin este flag, un padre DETACHED (el supervisor --daemon no tiene consola)
# hace que Windows asigne una consola NUEVA a cada hijo. Con 124 reinicios
# historicos eso deja 124 ventanas abiertas. Los logs ya van a archivo.
CREATE_NO_WINDOW = 0x08000000

# ── File handles de procesos hijos (para evitar leaks en reinicios) ─────────
# Cada vez que se lanza uvicorn o npm, el handle anterior se cierra primero.
_backend_log_handle: "io.TextIOWrapper | None" = None
_frontend_log_handle: "io.TextIOWrapper | None" = None

# ── Trust model ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class PortProbe:
    """Tri-state result of probing a TCP port for occupancy.

    TCP connect (``socket.create_connection``) is the PRIMARY signal — a
    ``ConnectionRefusedError`` proves the port free in microseconds, immune
    to netstat/subprocess load. netstat is used ONLY as a secondary,
    identity-only step (to recover the LISTENING pid) once the TCP layer has
    already proven the port occupied. This mirrors the tri-state pattern of
    ``_pid_liveness``: a probe failure must never collapse into "free" (that
    collapse is exactly the bug this dataclass fixes — see
    ``docs/ADR`` netstat tri-state notes / mem `sdd/supervisor-netstat-tristate`).
    """

    state: Literal["free", "occupied", "indeterminate"]
    pid: int | None
    reason: str


@dataclass(frozen=True)
class BackendTrust:
    """Trust status of the port-8000 backend occupant.

    Replaces scattered tuple-return trust checks with a single typed contract.
    All control-plane paths (restart, stop, flush, recorder, health) MUST gate
    through this model before acting on the port-8000 occupant.
    """

    status: Literal["free", "trusted", "untrusted", "indeterminate"]
    pid: int | None
    reason: str


# ── Logger (módulo-nivel, handlers añadidos sólo en foreground start) ───────
logger = logging.getLogger("supervisor")


def _setup_logging() -> None:
    """Configura file handler + stdout handler. Solo se llama en modo foreground."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    logger.setLevel(logging.DEBUG)

    fmt = logging.Formatter(
        fmt="%(asctime)s UTC | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    fmt.converter = time.gmtime  # timestamps en UTC

    fh = logging.handlers.RotatingFileHandler(
        LOG_PATH, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    # H3: rotar en cada boot — una sesión del supervisor por archivo. Solo el
    # `start` foreground llama _setup_logging (status/log/stop NO), así que
    # los comandos CLI nunca rotan.
    rollover_error: Exception | None = None
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > 0:
            fh.doRollover()
    except Exception as exc:  # PermissionError (tail del operador) incluido
        rollover_error = exc
    logger.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    if rollover_error is not None:
        logger.warning(
            "No se pudo rotar supervisor.log al boot (%s) — continuando con append",
            rollover_error,
        )

    # C8: now that real handlers exist, flush any budget-clamp warnings that were
    # buffered at import (before any handler was attached).
    _flush_startup_clamp_warnings_to_logger()


# ── State ───────────────────────────────────────────────────────────────────
def _load_state() -> dict:
    if STATE_PATH.exists():
        try:
            state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            # Limpiar timestamps más viejos que la ventana de cooldown al cargar.
            # Evita que crashes de una sesión anterior activen cooldown
            # prematuramente en una sesión nueva.
            window_start = time.time() - COOLDOWN_WINDOW_S
            state["restart_timestamps"] = [
                ts for ts in state.get("restart_timestamps", [])
                if ts > window_start
            ]
            state.setdefault("hot_path_degraded_count", 0)
            state.setdefault("backend_no_response_count", 0)
            state.setdefault("recorder_status_timeout_count", 0)
            state.setdefault("recorder_not_running_count", 0)
            state.setdefault("l2_recorder_status_timeout_count", 0)
            state.setdefault("l2_recorder_not_running_count", 0)
            state.setdefault("last_restart_reason", None)
            state.setdefault("confirm_stop_abort_streak", 0)
            # Contador de reinicios de ESTA sesión del supervisor. Cargar el
            # estado NUNCA lo resetea (cargar ≠ boundary de sesión): el reset
            # a 0 vive solo en _stamp_session_boot().
            state.setdefault("session_restart_count", 0)
            state.setdefault("last_forced_recycle_at", None)
            state.setdefault("backend_started_at", None)
            state.setdefault("backend_last_healthy_at", None)
            state.setdefault("backend_first_crash_captured", False)
            state.setdefault("last_rss_recycle_at", None)
            state.setdefault("rss_recycle_count", 0)
            state.setdefault("supervisor_heartbeat_at", None)
            state.setdefault("supervisor_heartbeat_pid", None)
            # H1: última sospecha de suspensión/caída del host detectada por
            # _detect_heartbeat_gap. Es HISTORIAL (no session-scoped): jamás
            # se resetea en _stamp_session_boot, solo lo escribe
            # _report_detected_gap cuando encuentra un gap real.
            state.setdefault("last_detected_gap", None)
            # C1: marker de clean-shutdown. True = el operador detuvo el stack
            # a propósito (cmd_stop confirmado o Ctrl+C/SIGTERM vía
            # _graceful_shutdown) → el watchdog externo NO debe relanzar.
            # Lo limpia SOLO un boot real (_stamp_session_boot).
            state.setdefault("supervisor_intentionally_stopped", False)
            state.setdefault("stopped_at", None)
            # CS-02b: credenciales de parada cooperativa del backend.
            state.setdefault("backend_coop_token", None)
            state.setdefault("backend_coop_control_dir", None)
            return state
        except Exception:
            pass
    return {
        "supervisor_pid": None,
        "started_at": None,
        "backend_pid": None,
        "frontend_pid": None,
        "restart_count": 0,
        "session_restart_count": 0,
        "last_restart": None,
        "last_restart_reason": None,
        "restart_timestamps": [],
        "hot_path_degraded_count": 0,
        "backend_no_response_count": 0,
        "cooldown_count": 0,
        "in_cooldown": False,
        "cooldown_until": None,
        "recorder_status_timeout_count": 0,
        "recorder_not_running_count": 0,
        "l2_recorder_status_timeout_count": 0,
        "l2_recorder_not_running_count": 0,
        "confirm_stop_abort_streak": 0,
        "last_forced_recycle_at": None,
        "backend_started_at": None,
        "backend_last_healthy_at": None,
        "backend_first_crash_captured": False,
        "last_rss_recycle_at": None,
        "rss_recycle_count": 0,
        "supervisor_heartbeat_at": None,
        "supervisor_heartbeat_pid": None,
        "last_detected_gap": None,
        "supervisor_intentionally_stopped": False,
        "stopped_at": None,
        "backend_coop_token": None,
        "backend_coop_control_dir": None,
    }


def _save_state(state: dict) -> None:
    """Persiste el estado del supervisor de forma atómica.

    Escribe a un archivo temporal y luego hace os.replace() que en Windows
    es atómico a nivel de sistema de archivos. Si el supervisor crashea a
    mitad de la escritura, el JSON anterior queda intacto (no se corrompe),
    preservando el estado de cooldown y evitando restart loops descontrolados.
    """
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = STATE_PATH.with_suffix(".tmp")
    for attempt in range(3):
        try:
            tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
            os.replace(tmp_path, STATE_PATH)
            return
        except PermissionError as e:
            if attempt < 2:
                time.sleep(0.05)
                continue
            logging.warning(f"[_save_state] PermissionError tras 3 intentos: {e}. Skip este save.")
            return


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _coerce_positive_int(value: object) -> int | None:
    """Coerce a state-file value to a positive int, else None (fixes C12).

    ``supervisor_pid`` / ``supervisor_heartbeat_pid`` come from JSON and flow
    toward ``taskkill /PID <value>``. A non-int or non-positive value must be
    treated as absent (never passed on to a kill / freshness check)."""
    try:
        pid = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def _beat(state: dict | None = None) -> None:
    """Refresh ONLY the supervisor heartbeat keys and persist them (fixes C5).

    Called at loop init, at the top of each main-loop iteration, inside
    ``_wait_for_backend``'s poll loop, and around the long flush/confirm waits in
    ``_restart_backend`` — so the heartbeat stays fresh even while the loop is
    blocked for well over 90s during restart churn.

    When ``state`` is provided it is mutated + saved in place. When it is None
    (call sites where the loop's state dict is not in scope, e.g. deep inside
    ``_wait_for_backend``), it does its OWN _load_state()/_save_state() round-trip
    and touches ONLY the heartbeat keys (plus ``last_detected_gap`` when a gap is
    detected), so it can never clobber other fields.
    Must NEVER raise: a heartbeat refresh failure must not break the restart it is
    protecting (logged at debug).

    A2-003: ANTES de pisar el latido previo, compara ``now`` contra ese fósil
    (``_detect_heartbeat_gap``, umbral churn-safe de ~190s — la cadencia normal
    de ~30s jamás dispara). Sin esto, una suspensión del host mientras el loop
    estaba BLOQUEADO dentro de ``_wait_for_backend``/``_restart_backend`` se
    tragaba en silencio: el ``_beat`` post-resume re-sellaba sin mirar, y para
    la siguiente iteración del loop-top el fósil ya no existía. El re-sello
    inmediato mantiene la idempotencia (el mismo congelamiento no se reporta
    dos veces, ni choca con el boot-check ni con el loop-top — cada uno ve un
    latido fresco tras el sello del anterior).

    B3-001: cuando se recibe un ``state`` retenido en memoria, PRIMERO se
    re-sincroniza el fósil contra el disco (``_resync_heartbeat_from_disk``).
    Sin eso, un ``_beat(None)`` anidado (dentro de ``_wait_for_backend`` /
    ``_wait_recorders_stop_settled``) que ya detectó+reportó+re-selló el gap
    EN DISCO no actualizaba el dict del caller exterior — y el siguiente
    ``_beat(state)`` re-detectaba el MISMO gap contra su copia stale →
    segundo WARNING idéntico + clobber del registro persistido."""
    try:
        now_dt = datetime.now(timezone.utc)
        if state is not None:
            _resync_heartbeat_from_disk(state)
            target = state
        else:
            target = _load_state()
        _detect_stamp_and_report(target, now_dt)
    except Exception as exc:  # noqa: BLE001 — a heartbeat refresh must never break the loop
        logger.debug("_beat: no se pudo refrescar el heartbeat: %s", exc)


# ── HTTP helpers ─────────────────────────────────────────────────────────────
def _get(path: str, timeout: float = HEALTH_TIMEOUT_S) -> dict | None:
    """GET al backend. Retorna dict de respuesta o None si no disponible.

    Solo considera exitoso HTTP 200. Rechaza 4xx y 5xx explícitamente:
    - Un 404 significa que el endpoint no existe → no es señal de "backend OK".
    - Un 5xx significa error interno → tampoco es señal de salud.
    """
    try:
        r = requests.get(f"{BASE_URL}{path}", timeout=timeout)
        if r.status_code == 200:
            return r.json() if r.content else {}
    except Exception:
        pass
    return None


# ── POST outcome sentinels (F3a) ─────────────────────────────────────────────
# NUNCA colapsar los tres modos de fallo sin status HTTP: cada uno exige una
# reacción distinta del supervisor. El bug de campo: un ReadTimeout del stop
# del L2RawRecorder (backend VIVO pero lento flusheando) se logueaba como
# "backend no disponible" y abortaba el RSS-recycle, dejando el heap crecer.
POST_UNREACHABLE = 0        # fallo de conexión — el backend NO recibió el request
POST_SKIPPED_UNTRUSTED = -1  # trust gate rechazó — NO se envió ningún request
POST_TIMEOUT = -2           # request enviado; el backend no respondió a tiempo (vivo, lento)


def _fmt_post_code(code: int) -> str:
    """Representación honesta de un resultado de _post/_trusted_post para logs."""
    if code == POST_SKIPPED_UNTRUSTED:
        return "skipped-untrusted (no se envió request)"
    if code == POST_TIMEOUT:
        return "client-timeout (backend vivo pero lento)"
    if code == POST_UNREACHABLE:
        return "unreachable (fallo de conexión)"
    return f"HTTP {code}"


def _post(path: str, timeout: float = 15.0) -> tuple[int, dict | None]:
    """POST al backend. Retorna (status_code, json_body).

    Fallos sin status HTTP se distinguen con sentinels (F3a):
    - POST_TIMEOUT: el backend recibió el request pero no respondió dentro del
      timeout (ReadTimeout) — está vivo, solo lento. El caller puede confirmar
      el efecto por otra vía (ej. polling de /status).
    - POST_UNREACHABLE: la conexión nunca se estableció (ConnectTimeout,
      ConnectionError, etc.) — el backend genuinamente no está disponible.
    """
    try:
        r = requests.post(f"{BASE_URL}{path}", timeout=timeout)
        body = r.json() if r.content else {}
        return r.status_code, body
    except requests.exceptions.ConnectTimeout:
        # Subclase de Timeout, pero significa "nunca conectó" — chequear primero.
        return POST_UNREACHABLE, None
    except requests.exceptions.Timeout:
        return POST_TIMEOUT, None
    except Exception:
        return POST_UNREACHABLE, None


# W6: sentinel para _trusted_get_with_status — no hubo respuesta HTTP (sin
# conexión, timeout, o trust gate). Distinto de cualquier código HTTP real.
GET_NO_ANSWER = 0


def _ind_kw(allow_indeterminate_healthy: bool) -> dict:
    """Kwargs del opt-in indeterminate — solo se pasa cuando es True.

    No pasar el kw en el caso False preserva la firma legacy de los call
    sites (y los mocks de tests existentes que la espejan).
    """
    return {"allow_indeterminate_healthy": True} if allow_indeterminate_healthy else {}


def _indeterminate_health_ok(
    timeout: float = HEALTH_TIMEOUT_S, *, state: dict | None = None
) -> bool:
    """Gate de identidad PROBADA para POSTs mutantes con probe indeterminado.

    Un 200 healthy en loopback NO alcanza: /health/hot-path es código genérico
    compartido por cualquier instancia de este repo — un sibling/clone RTB en
    el 8000 también respondería healthy. ``indeterminate`` significa "identidad
    indemostrable vía netstat", así que la prueba debe venir de otro lado: el
    token de instancia que ESTE supervisor inyectó por env al lanzar SU uvicorn
    (``_start_uvicorn``) y que el endpoint devuelve (``instance_token``).

    True solo cuando el health responde healthy Y el token coincide con el
    registrado en el state. Sin token registrado, token ausente o mismatch ⇒
    False (fail-closed: nunca un POST mutante a un ocupante no probado).
    Nunca reemplaza al trust gate para ocupantes untrusted.

    Args:
        state: state del supervisor si el caller ya lo tiene cargado; con
            None se lee el persistido de disco (``_load_state``).
    """
    data = _get("/health/hot-path", timeout=timeout)
    if data is None or not bool(data.get("healthy", False)):
        return False
    expected = (state if state is not None else _load_state()).get(
        "backend_instance_token"
    )
    if not expected:
        _probe_warn_rate_limited(
            "identity:no-token",
            "Puerto 8000 indeterminado: backend healthy pero este supervisor no tiene "
            "token de instancia registrado (¿backend adoptado/pre-token?) — identidad "
            "no demostrable, POSTs mutantes bloqueados hasta que el probe se recupere",
        )
        return False
    if data.get("instance_token") != expected:
        _probe_warn_rate_limited(
            "identity:mismatch",
            "Puerto 8000 indeterminado: el que responde healthy NO devuelve nuestro "
            "token de instancia (¿sibling/clone RTB en el 8000?) — POSTs mutantes "
            "bloqueados: jamás control-plane contra un proceso no probado como propio",
        )
        return False
    return True


def _trusted_get_with_status(
    path: str,
    timeout: float = HEALTH_TIMEOUT_S,
    *,
    allow_indeterminate_healthy: bool = False,
) -> tuple[int, dict | None]:
    """GET trusted que PRESERVA el código HTTP (W6).

    `_trusted_get` colapsa todo no-200 en None — indistinguible de "backend
    caído". El settle-wait necesita distinguir el 503 del HFRecorder nunca
    inicializado (`GET /recorder/depth-hf/status` lanza HTTPException 503 en
    ese caso, a diferencia del L2 que devuelve 200 + not_initialized) de una
    genuina falta de respuesta. Retorna (status_code, json|None);
    GET_NO_ANSWER cuando no hubo respuesta HTTP.

    ``allow_indeterminate_healthy``: tolera un probe indeterminado para GETs
    read-only (misma razón que el health GET — un fallo de netstat no dice
    nada sobre quién escucha; el GET es inofensivo). Nunca aplica a untrusted.
    """
    trust = _get_backend_trust()
    if trust.status != "trusted" or trust.pid is None:
        if not (trust.status == "indeterminate" and allow_indeterminate_healthy):
            return GET_NO_ANSWER, None
    try:
        r = requests.get(f"{BASE_URL}{path}", timeout=timeout)
        body = r.json() if r.content else {}
        return r.status_code, body if isinstance(body, dict) else None
    except Exception:
        return GET_NO_ANSWER, None


def _trusted_get(
    path: str,
    timeout: float = HEALTH_TIMEOUT_S,
    *,
    expected_pid: int | None = None,
    allow_indeterminate_healthy: bool = False,
) -> dict | None:
    """GET only when port 8000 is currently owned by a trusted backend PID.

    ``allow_indeterminate_healthy``: opt-in que tolera un probe indeterminado
    para GETs read-only (status de recorders, scheduler) — misma razón que el
    health GET de ``_get_hot_path_if_trusted``. Nunca tolera untrusted.
    """
    trust = _get_backend_trust()
    if trust.status == "indeterminate" and allow_indeterminate_healthy:
        return _get(path, timeout=timeout)
    if trust.status != "trusted" or trust.pid is None:
        if trust.status == "free":
            logger.debug("Skipping GET %s because port 8000 is free", path)
        elif trust.status == "indeterminate":
            logger.debug("Skipping GET %s — estado de puerto 8000 indeterminado (probe falló)", path)
        return None
    if expected_pid is not None and trust.pid != expected_pid:
        logger.debug(
            "Skipping GET %s because trusted port-8000 PID %d != expected PID %d",
            path,
            trust.pid,
            expected_pid,
        )
        return None
    return _get(path, timeout=timeout)


def _trusted_post(
    path: str,
    timeout: float = 15.0,
    *,
    expected_pid: int | None = None,
    allow_indeterminate_healthy: bool = False,
) -> tuple[int, dict | None]:
    """POST only when port 8000 is currently owned by a trusted backend PID.

    F3a: a trust-gate refusal returns POST_SKIPPED_UNTRUSTED (no HTTP request
    was made) — never the same code as a connection failure, so callers can
    log each truthfully.

    ``allow_indeterminate_healthy``: opt-in para POSTs de control de recorder
    sobre un probe indeterminado, SOLO si el health GET read-only confirma un
    backend healthy Y de identidad PROBADA (token de instancia coincidente —
    ver ``_indeterminate_health_ok``; un healthy-200 a secas puede ser un
    sibling/clone del mismo código). Sin esa prueba el POST se saltea igual
    que siempre. Nunca tolera untrusted.
    """
    trust = _get_backend_trust()
    if trust.status == "indeterminate" and allow_indeterminate_healthy:
        if _indeterminate_health_ok():
            logger.info(
                "POST %s tolerado con probe indeterminado — health GET confirmó backend "
                "healthy con identidad de instancia probada (token match)",
                path,
            )
            return _post(path, timeout=timeout)
        logger.debug(
            "Skipping POST %s — probe indeterminado y health no confirmó un backend "
            "healthy de identidad probada (token de instancia)", path
        )
        return POST_SKIPPED_UNTRUSTED, None
    if trust.status != "trusted" or trust.pid is None:
        if trust.status == "free":
            logger.debug("Skipping POST %s because port 8000 is free", path)
        elif trust.status == "indeterminate":
            logger.debug("Skipping POST %s — estado de puerto 8000 indeterminado (probe falló)", path)
        return POST_SKIPPED_UNTRUSTED, None
    if expected_pid is not None and trust.pid != expected_pid:
        logger.debug(
            "Skipping POST %s because trusted port-8000 PID %d != expected PID %d",
            path,
            trust.pid,
            expected_pid,
        )
        return POST_SKIPPED_UNTRUSTED, None
    return _post(path, timeout=timeout)


# ── Process helpers ──────────────────────────────────────────────────────────
def _pid_liveness(pid: int) -> bool | None:
    """Tri-state Windows liveness probe (fixes C1).

    Returns:
        True  — the PID is present (``tasklist`` listed it).
        False — the PID is CONFIRMED absent (``tasklist`` ran cleanly with rc 0
                and the PID is not in the output).
        None  — liveness could NOT be determined: the subprocess raised / timed
                out, or ``tasklist`` returned a non-zero rc. Collapsing this into
                "dead" is the C1 bug — a transient tooling glitch would then read
                as "process gone" and let callers clear a still-tracked loop or
                mistake a failed kill for a successful one.

    NOTA de duplicación deliberada: ``backend/utils/process_liveness.py`` tiene
    la versión compartida y cross-platform de esta misma sonda (la consumen los
    writer markers de DepthL2RawRecorder/DepthHFRecorder, fix B1/B2). Este
    script es standalone y corre SIN el root del repo en ``sys.path`` (no puede
    importar ``backend.*``), así que mantiene su copia Windows-only. Semántica
    ESPEJO (W2): tasklist con ``/FO CSV`` + match EXACTO por campo PID (nunca
    substring del stdout — el PID 123 no debe matchear dentro de 12345 ni de
    una columna Mem Usage "50,123 K"), y rc 0 con stdout VACÍO ⇒ None (W1: un
    tasklist sano siempre imprime una fila CSV o la línea INFO de no-match).
    Si cambiás la semántica acá, revisá también la copia compartida (y
    viceversa)."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        logger.warning("_pid_liveness: PID inválido %r — liveness indeterminada", pid)
        return None
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
            capture_output=True, timeout=10,
            creationflags=CREATE_NO_WINDOW,
            # Decodificación explícita del codepage OEM de consola (W1).
            encoding="oem", errors="replace",
        )
    except Exception as exc:
        # W3 (JD r2): WARNING, no debug — el nivel default del proyecto es
        # INFO y la causa de una sonda indeterminada debe verse en un
        # incidente (paridad con backend/utils/process_liveness.py).
        logger.warning("tasklist falló para PID %d: %s — liveness indeterminada", pid, exc)
        return None
    if result.returncode != 0:
        logger.warning(
            "tasklist devolvió rc=%s para PID %d — liveness indeterminada",
            result.returncode, pid,
        )
        return None
    target = str(pid)
    saw_any_line = False
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        saw_any_line = True
        if not line.startswith('"'):
            continue  # línea informativa "INFO: No tasks..." (no-match confirmado)
        try:
            row = next(csv.reader(io.StringIO(line)))
        except (StopIteration, csv.Error):
            continue
        if len(row) >= 2 and row[1].strip() == target:
            return True
    if not saw_any_line:
        logger.warning(
            "tasklist rc=0 con stdout vacío para PID %d — liveness indeterminada", pid
        )
        return None
    return False


def _pid_alive(pid: int) -> bool:
    """Thin bool wrapper over ``_pid_liveness`` for its MANY existing call sites.

    Preserves the historical semantics EXACTLY: an indeterminate result (None)
    collapses to False, same as before ``_pid_liveness`` existed. Only the
    C1-sensitive call sites that must distinguish "unknown" from "dead"
    (``_poll_pid_dead``, the ``cmd_stop`` supervisor gate) call ``_pid_liveness``
    directly."""
    return _pid_liveness(pid) is True


def _kill_pid(pid: int, tree: bool = False) -> None:
    """Mata un proceso por PID (taskkill /F).

    Con ``tree=True`` agrega ``/T`` para reapear también la descendencia del
    proceso. Es necesario para el frontend: ``npm run dev`` lanza un hijo
    ``vite`` (node) que es quien realmente escucha en el puerto 5173, así que
    matar solo el PID del npm padre deja al hijo vite huérfano agarrando el
    puerto. ``tree=True`` SOLO debe usarse sobre un PID cuya pertenencia al
    proyecto ya fue validada (``/T`` mata a toda la descendencia)."""
    cmd = ["taskkill", "/PID", str(pid)]
    if tree:
        cmd.append("/T")
    cmd.append("/F")
    try:
        subprocess.run(
            cmd,
            capture_output=True, timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:
        logger.debug("taskkill falló para PID %d: %s", pid, exc)


def _poll_pid_dead(pid: int, max_wait_s: float = 5.0, interval_s: float = 0.25) -> bool:
    """Poll until ``pid`` is CONFIRMED not alive, up to ``max_wait_s``.

    Uses ``_pid_liveness`` (tri-state), NOT ``_pid_alive``: only a definitive
    False (``tasklist`` ran cleanly and the PID is absent) counts as dead. An
    indeterminate probe (None — subprocess glitch / non-zero rc) at the deadline
    returns False (NOT confirmed dead), so a transient tooling failure can never
    be mistaken for a successful kill or clear a still-tracked loop (C1).

    ``taskkill /F`` is not necessarily instantaneous, so callers that must know
    whether a kill actually took cannot assume the process is gone right after
    the call. Returns True as soon as liveness flips to a definitive False, False
    if the PID is still alive OR indeterminate when the deadline expires.
    """
    deadline = time.time() + max_wait_s
    while True:
        if _pid_liveness(pid) is False:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(interval_s)


def _get_process_info(pid: int) -> dict | None:
    """Return Win32_Process metadata for a PID, or None when unavailable."""
    if pid <= 0:
        return None
    ps_script = (
        f'Get-CimInstance Win32_Process -Filter "ProcessId = {pid}" '
        "| Select-Object ProcessId,ParentProcessId,CommandLine,ExecutablePath,"
        "@{n='CreationDate';e={$_.CreationDate.ToUniversalTime().ToString('o')}} "
        "| ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
        out = (result.stdout or "").strip()
        if not out:
            return None
        data = json.loads(out)
        return data if isinstance(data, dict) else None
    except Exception as exc:
        logger.debug("Get-CimInstance falló para PID %d: %s", pid, exc)
        return None


def _process_creation_token(info: dict | None) -> str | None:
    value = info.get("CreationDate") if info else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def _normalize_process_text(value: str) -> str:
    return value.replace("/", "\\").lower()


def _process_command_mentions_path(command_line: str, path: Path) -> bool:
    normalized_path = _normalize_process_text(str(path))
    normalized_cmd = _normalize_process_text(command_line)
    if not normalized_path:
        return False

    start = 0
    while True:
        match_idx = normalized_cmd.find(normalized_path, start)
        if match_idx < 0:
            return False

        before_ok = match_idx == 0 or normalized_cmd[match_idx - 1] in {'"', "'", ' ', '='}
        after_idx = match_idx + len(normalized_path)
        after_ok = after_idx == len(normalized_cmd) or normalized_cmd[after_idx] in {'\\', '"', "'", ' ', '='}
        if before_ok and after_ok:
            return True

        start = match_idx + 1


def _is_pid_trusted_frontend(pid: int, supervisor_pid: int | None = None) -> bool:
    """Validate that a PID still looks like this repo's tracked frontend process."""
    info = _get_process_info(pid)
    if not info:
        return False
    command_line = str(info.get("CommandLine") or "")
    normalized_cmd = _normalize_process_text(command_line)
    if "npm" not in normalized_cmd and "vite" not in normalized_cmd:
        return False
    if _process_command_mentions_path(command_line, FRONTEND_DIR):
        return True
    if supervisor_pid is None:
        return False
    try:
        parent_pid = int(info.get("ParentProcessId", 0))
    except (TypeError, ValueError):
        return False
    return parent_pid == supervisor_pid and _is_pid_trusted_supervisor(supervisor_pid)


def _supervisor_pid_ownership(pid: int) -> Literal["ours", "foreign", "unknown"]:
    """Tri-state ownership of a tracked supervisor PID (fixes C3).

    Splits the ambiguous FALSE of the old cmdline check into two OPPOSITE facts:
      - ``"ours"``    — WMI read the cmdline and it matches THIS project's
                        supervisor script or its recorded PID and creation time.
      - ``"foreign"`` — WMI read a NON-EMPTY cmdline and it is definitively NOT
                        our supervisor (e.g. an unrelated process the OS reused
                        the PID for).
      - ``"unknown"`` — WMI could not answer (``_get_process_info`` returned
                        None: PowerShell/WMI timeout, empty output, etc.), OR
                        it answered but the ``CommandLine`` field itself is
                        None/blank (WMI ran the query but could not READ the
                        cmdline — happens when the tracked loop runs at a
                        different integrity/elevation level than the caller).
                        A missing cmdline is an unreadable fact, not a positive
                        foreign identification, so it must NOT be conflated
                        with a genuine mismatch (fixes F2).

    The heartbeat may vouch for a kill ONLY when this is ``"unknown"`` — never
    when WMI positively says ``"foreign"``. Under PID reuse WMI reports the
    foreign process's real cmdline, so a heartbeat must not override it. See
    ``cmd_stop``'s kill chain."""
    info = _get_process_info(pid)
    if not info:
        return "unknown"
    command_line = str(info.get("CommandLine") or "")
    if not command_line.strip():
        return "unknown"
    normalized_cmd = _normalize_process_text(command_line)
    script_path = _normalize_process_text(str(Path(__file__).resolve()))
    if script_path in normalized_cmd:
        return "ours"
    if "scripts\\supervisor.py" in normalized_cmd and _process_command_mentions_path(command_line, ROOT_DIR):
        return "ours"
    token = _process_creation_token(info)
    if "supervisor.py" in normalized_cmd and token:
        try:
            state = _load_state()
            if state.get("supervisor_identity_pid") == pid and state.get("supervisor_identity_created") == token:
                return "ours"
        except Exception:
            pass
    return "foreign"


def _is_pid_trusted_supervisor(pid: int) -> bool:
    """Validate that a PID still looks like this repo's supervisor script.

    Thin wrapper over ``_supervisor_pid_ownership`` (== ``"ours"``) so its
    existing call sites and tests (frontend parent fallback, etc.) keep working
    unchanged."""
    return _supervisor_pid_ownership(pid) == "ours"


# ── Supervisor heartbeat (fixes E — positive ownership proof) ─────────────────
# NOTE: SUPERVISOR_LOOP_HEARTBEAT_STALE_S is the supervisor-LOOP staleness window
# and is DELIBERATELY distinct from HEARTBEAT_STALE_S in
# backend_nautilus/heartbeat_contract.py (invariant I-11) — that one is the
# unrelated live-trading-node freshness contract. Different concept, different
# value; do not conflate or share them (C11).
#
# The running loop stamps state["supervisor_heartbeat_at"/"_pid"] each health
# cycle AND around its long blocking waits (see _beat). A heartbeat that is BOTH
# recent AND self-reports this exact PID can only have been written by a live
# supervisor loop of THIS project. If the OS recycled the PID onto a foreign
# process after our loop died, nobody refreshes it and it goes stale.
#
# C5: the window must EXCEED the loop's own worst-case blocking time. A restart
# blocks the loop for the flush POST + confirm poll + _wait_for_backend (up to
# the cold-start budget) + RECORDER_WARM_WAIT_S. If the window were shorter than
# that, a perfectly healthy loop would look stale during restart churn (finding
# E's scenario), `status` would cry zombie and `stop` would lose its proof:
#   max(HEALTH_INTERVAL_S*3, BACKEND_COLD_START_WAIT_S + RECORDER_WARM_WAIT_S + 60)
#   = max(90, 120 + 10 + 60) = 190s by default.
# Widening this window is only safe BECAUSE C3 restricts heartbeat-vouching to
# the "unknown" ownership case (WMI silent): a reused PID that WMI can positively
# identify as foreign is NEVER killed on heartbeat alone, no matter how wide.
SUPERVISOR_LOOP_HEARTBEAT_STALE_S = max(
    HEALTH_INTERVAL_S * 3,
    BACKEND_COLD_START_WAIT_S + RECORDER_WARM_WAIT_S + 60,
)

# C10: a beat further in the FUTURE than this tolerance is treated as corrupt.
# Benign clock skew up to here is tolerated (still fresh); beyond it, a
# corrupted/forged future timestamp must NOT read as "fresh forever".
_HEARTBEAT_FUTURE_TOLERANCE_S = 2 * HEALTH_INTERVAL_S

# C4: disown margin. A tracked PID that WMI positively identifies as FOREIGN and
# whose heartbeat is stale beyond THIS (much wider) margin is provably not our
# loop — the reference is cleared WITHOUT killing anything. Set well above the
# loop-stale window so a merely-churning loop is never disowned; only a PID that
# has been foreign-and-silent for a long time is.
SUPERVISOR_DISOWN_STALE_S = SUPERVISOR_LOOP_HEARTBEAT_STALE_S * 4


def _supervisor_heartbeat_age_s(state: dict, pid: int) -> float | None:
    """Age in seconds of the tracked heartbeat for ``pid``, or None when it
    cannot be established (absent / malformed / pid mismatch / non-int pid).

    A None age means "no trustworthy beat for this pid" — callers combine it with
    the WMI ownership verdict to decide disown vs refuse. Never raises."""
    tracked_pid = _coerce_positive_int(state.get("supervisor_heartbeat_pid"))
    if tracked_pid is None or tracked_pid != pid:
        return None
    raw = state.get("supervisor_heartbeat_at")
    if not raw:
        return None
    try:
        beat = datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return None
    if beat.tzinfo is None:
        beat = beat.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - beat).total_seconds()


def _supervisor_heartbeat_is_fresh(state: dict, pid: int) -> bool:
    """True only when the tracked heartbeat self-reports ``pid`` AND is recent.

    Never raises. Edge cases:
      - pid mismatch / None / unparseable timestamp → not fresh.
      - a non-int tracked pid (corrupt state file) → not fresh (C12).
      - a small NEGATIVE age (the beat is slightly in the future — benign clock
        skew, within _HEARTBEAT_FUTURE_TOLERANCE_S) → still fresh.
      - a beat further in the future than _HEARTBEAT_FUTURE_TOLERANCE_S → NOT
        fresh: a corrupted/clock-skewed FUTURE timestamp must not authorise a
        kill forever (C10)."""
    age = _supervisor_heartbeat_age_s(state, pid)
    if age is None:
        return False
    if age < -_HEARTBEAT_FUTURE_TOLERANCE_S:
        return False  # too far in the future → corrupt, not fresh (C10)
    if age < 0:
        return True   # small skew → fresh
    return age < SUPERVISOR_LOOP_HEARTBEAT_STALE_S


def _supervisor_heartbeat_beyond_disown(state: dict, pid: int) -> bool:
    """True when the tracked loop's heartbeat is confidently stale beyond the
    (wide) disown margin — i.e. it is NOT our live loop (fixes C4).

    A missing / malformed / pid-mismatched beat counts as "beyond": combined with
    a FOREIGN WMI verdict there is no evidence of a live loop of ours, so clearing
    the stale reference (without killing) is safe. A fresh or merely-churning beat
    (age <= margin, including a benign future skew) is NOT beyond."""
    age = _supervisor_heartbeat_age_s(state, pid)
    if age is None:
        return True
    # A future-skewed beat (age < 0) is by definition recent, not beyond.
    return age > SUPERVISOR_DISOWN_STALE_S


# H1: sospecha de suspensión/caída del host. Reutiliza la MISMA ventana
# churn-safe que la vouching de heartbeat de arriba (190s por defecto) — un
# gap más chico que eso es indistinguible de un ciclo de health-check normal
# o de un restart de backend en curso (C5 ya cubre ese caso).
GAP_DETECT_THRESHOLD_S = SUPERVISOR_LOOP_HEARTBEAT_STALE_S

# Un gap más ancho que esto es sospechoso de ser un timestamp corrupto (reloj
# reseteado a epoch, o un valor basura) en vez de una suspensión real — se
# REPORTA igual (nunca se silencia: un gap real de 6.5h tiene que verse) pero
# el caller lo loguea con una advertencia adicional de "posible corrupción".
GAP_ABSURD_S = 30 * 86400  # 30 días


def _detect_heartbeat_gap(
    state: dict, now: datetime,
) -> tuple[datetime, datetime, float] | None:
    """Detecta un salto sospechoso entre el heartbeat PREVIO persistido y ``now``
    (fixes H1 — el supervisor no tenía forma de notar que él mismo dejó de latir,
    p.ej. porque el host Windows entró en suspensión y todo el stack murió de golpe).

    Debe llamarse ANTES de ``_stamp_session_boot(state)`` — ese sella un heartbeat
    NUEVO y pisa el que esta función necesita leer. Ver la integración en
    ``_run_supervisor_loop``.

    No hace I/O ni logging — es pura para ser test-eable de forma directa; el
    caller (``_report_detected_gap``) decide qué loguear y qué persistir.

    Retorna ``(last_beat, now, gap_s)`` cuando el gap es sospechoso, o ``None``:
      - sin heartbeat previo (primer arranque de siempre, o estado corrupto).
      - heartbeat no parseable (mismo criterio que ``_supervisor_heartbeat_age_s``:
        ``fromisoformat`` + coerción naive→UTC).
      - ``gap_s < GAP_DETECT_THRESHOLD_S`` (churn normal, no una caída real).
      - ``gap_s < 0`` (heartbeat en el futuro — reloj ajustado o estado corrupto;
        NUNCA se reporta como gap real, solo advertencia de clock-jump).

    Un gap absurdamente grande (``> GAP_ABSURD_S``) SÍ se retorna (nunca se
    suprime) — el caller decide agregar el flag de "posible timestamp corrupto"
    a partir de ``gap_s``, esta función no filtra por tamaño superior.
    """
    raw = state.get("supervisor_heartbeat_at")
    if not raw:
        return None
    try:
        last_beat = datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return None
    if last_beat.tzinfo is None:
        last_beat = last_beat.replace(tzinfo=timezone.utc)

    gap_s = (now - last_beat).total_seconds()

    if gap_s < 0:
        logger.warning(
            "heartbeat futuro — reloj ajustado o estado corrupto "
            "(último latido %s, ahora %s)", last_beat.isoformat(), now.isoformat(),
        )
        return None
    if gap_s < GAP_DETECT_THRESHOLD_S:
        return None
    return (last_beat, now, gap_s)


def _report_detected_gap(state: dict, gap_info: tuple[datetime, datetime, float]) -> None:
    """Loguea (WARNING, ancla grep-able) + persiste el gap detectado por
    ``_detect_heartbeat_gap``. Llamar DESPUÉS de ``_stamp_session_boot`` (para
    que el banner de boot salga primero en el log) pero con el ``gap_info`` ya
    calculado ANTES del stamp — ver ``_run_supervisor_loop``.

    Muta ``state["last_detected_gap"]`` y persiste (asume que el caller ya hizo
    su propio ``_save_state`` en ``_stamp_session_boot``; esta función hace su
    propio guardado adicional para no perder el campo si nada más lo persiste)."""
    last_beat, now, gap_s = gap_info
    gap_min = gap_s / 60.0
    absurd = gap_s > GAP_ABSURD_S
    logger.warning(
        "⚠️ POSIBLE SUSPENSIÓN/CAÍDA DEL HOST DETECTADA — el supervisor no "
        "latió durante %d min (%s → %s UTC). Posible pérdida de datos de "
        "mercado en esa ventana.%s",
        int(gap_min), last_beat.isoformat(), now.isoformat(),
        " [gap absurdo — posible timestamp corrupto]" if absurd else "",
    )
    state["last_detected_gap"] = {
        "gap_s": gap_s,
        "from": last_beat.isoformat(),
        "to": now.isoformat(),
        "detected_at": _now_iso(),
    }
    _save_state(state)


def _parse_heartbeat_ts(raw: object) -> datetime | None:
    """Parsea un ``supervisor_heartbeat_at`` persistido a datetime aware-UTC.

    Mismo criterio que ``_detect_heartbeat_gap`` / ``_supervisor_heartbeat_age_s``:
    ``fromisoformat`` + coerción naive→UTC; malformado/ausente → None."""
    if not raw:
        return None
    try:
        beat = datetime.fromisoformat(raw)  # type: ignore[arg-type]
    except (ValueError, TypeError):
        return None
    if beat.tzinfo is None:
        beat = beat.replace(tzinfo=timezone.utc)
    return beat


def _resync_heartbeat_from_disk(state: dict) -> None:
    """Adopta en ``state`` el fósil re-sellado en disco por un ``_beat(None)``
    anidado (B3-001 — dedup de gaps entre representaciones de estado).

    El registro autoritativo de "este gap ya se reportó" es el estado
    PERSISTIDO, no el dict en memoria del caller: ``_restart_backend`` retiene
    UN dict durante todo el restart, pero sus esperas anidadas
    (``_wait_for_backend`` / ``_wait_recorders_stop_settled``) laten vía
    ``_beat(None)``, cuyo round-trip de disco jamás toca ese dict. Adoptar el
    heartbeat más fresco del disco (junto con su ``last_detected_gap``) hace
    que la detección posterior vea el re-sello del anidado → el MISMO gap no
    se reporta dos veces, y el save del dict exterior no clobberea el registro.

    Solo adopta cuando el heartbeat persistido (a) fue escrito por ESTE
    proceso (mismo pid — un supervisor ajeno no debe suprimir nuestra
    detección) y (b) es estrictamente MÁS NUEVO que el del dict en memoria.
    Best-effort: nunca lanza (mismo contrato que ``_beat``)."""
    try:
        persisted = _load_state()
        if _coerce_positive_int(persisted.get("supervisor_heartbeat_pid")) != os.getpid():
            return
        disk_beat = _parse_heartbeat_ts(persisted.get("supervisor_heartbeat_at"))
        if disk_beat is None:
            return
        mem_beat = _parse_heartbeat_ts(state.get("supervisor_heartbeat_at"))
        if mem_beat is not None and disk_beat <= mem_beat:
            return
        state["supervisor_heartbeat_at"] = persisted.get("supervisor_heartbeat_at")
        state["last_detected_gap"] = persisted.get("last_detected_gap")
    except Exception as exc:  # noqa: BLE001 — un fallo de resync no debe romper el latido
        logger.debug("_resync_heartbeat_from_disk: %s", exc)


def _detect_stamp_and_report(
    state: dict, now: datetime,
) -> tuple[datetime, datetime, float] | None:
    """Secuencia compartida detect→stamp→report de un latido EN CALIENTE
    (B3-002 — un solo lugar para ``_beat`` y ``_beat_and_detect_loop_gap``).

    Compara ``now`` contra el fósil de ``state``, re-sella el heartbeat
    (así el MISMO congelamiento no se reporta dos veces desde el mismo dict),
    persiste, y reporta el gap si lo hubo. Retorna el ``gap_info`` crudo."""
    gap_info = _detect_heartbeat_gap(state, now)
    state["supervisor_heartbeat_pid"] = os.getpid()
    state["supervisor_heartbeat_at"] = _now_iso()
    _save_state(state)
    if gap_info:
        _report_detected_gap(state, gap_info)
    return gap_info


def _boot_detect_and_stamp(
    state: dict, now: datetime,
) -> tuple[datetime, datetime, float] | None:
    """Secuencia canónica de boot (H1/W7): detectar el gap contra el heartbeat
    PREVIO persistido → sellar la sesión nueva (``_stamp_session_boot`` pisa el
    heartbeat) → reportar/persistir el gap si lo hubo.

    El ORDEN es el invariante: si se sellara antes de detectar, el gap se
    calcularía contra el latido recién escrito (age ~0) y jamás se detectaría
    nada. Vive en un helper para que ``_run_supervisor_loop`` y los tests
    ejecuten EXACTAMENTE la misma secuencia (un reorder acá se caza en
    ``test_supervisor_gap_detection.py``)."""
    gap_info = _detect_heartbeat_gap(state, now)
    _stamp_session_boot(state)  # sella session-scoped fields + banner de boot
    if gap_info:
        _report_detected_gap(state, gap_info)  # WARNING + persiste last_detected_gap
    return gap_info


def _beat_and_detect_loop_gap(
    state: dict, now: datetime,
) -> tuple[datetime, datetime, float] | None:
    """Latido del loop EN CALIENTE + detección de congelamiento (C4).

    El boot-check de ``_boot_detect_and_stamp`` solo cubre el caso en que el
    supervisor MURIÓ y volvió a arrancar. Pero la suspensión normal de Windows
    SUSPENDE los procesos sin matarlos: el loop sobrevive al resume, el
    watchdog lo ve HEALTHY, y sin este chequeo la ventana entera sin grabar
    quedaba invisible (sin warning, sin ``last_detected_gap``).

    En cada iteración: compara ``now`` contra el heartbeat PREVIO — si el
    delta supera ``GAP_DETECT_THRESHOLD_S`` (190s por defecto; una iteración
    normal es ~30s, así que el churn jamás dispara), el loop estuvo congelado
    → mismo warning ``POSIBLE SUSPENSIÓN`` + persistencia que el boot-check.
    Después re-sella el heartbeat, así el MISMO congelamiento no se reporta
    dos veces (ni tampoco choca con el boot-check: el boot acaba de sellar un
    latido fresco, la primera iteración ve age ~30s).

    B3-001/B3-002: primero re-sincroniza el fósil contra el disco (un
    ``_beat(None)`` anidado durante la iteración anterior pudo haberlo
    re-sellado solo en disco) y delega en la misma secuencia compartida
    detect→stamp→report que usa ``_beat``."""
    _resync_heartbeat_from_disk(state)
    return _detect_stamp_and_report(state, now)


def _find_rtb_backend_pids(exclude_pid: int | None = None) -> list[int]:
    """Detecta TODOS los python.exe corriendo ``uvicorn backend.main:app``
    DENTRO de este proyecto.

    Resuelve el problema del "doble backend": cuando una sesión anterior dejó
    un python.exe corriendo el uvicorn pero perdió el puerto 8000 (porque otra
    instancia se lo tomó), su DepthRecorder sigue grabando snapshots a la misma
    DB en paralelo. El supervisor solo mira el puerto, así que no lo detecta.

    La detección usa dos criterios, ambos boundary-safe para evitar falsos
    positivos con clones/siblings del repositorio (ej. RTB-Flow-v1.0-clone):

    1. **PRIMARY** — Marcador ``--app-dir <ROOT_DIR>`` en CommandLine.
       Inyectado explícitamente por ``_start_uvicorn()``. La coincidencia usa
       regex con ``[regex]::Escape`` para exigir que ROOT_DIR aparezca como
       valor completo del flag, no como substring. Cubre tanto python de venv
       como python de sistema (donde ExecutablePath está fuera de ROOT_DIR).

    2. **SECONDARY** — ExecutablePath bajo ROOT_DIR (boundary-safe prefix).
       Usa ``-like '{ROOT_DIR}\\*'`` que exige el separador ``\\`` inmediatamente
       después de ROOT_DIR, impidiendo que ``RTB-Flow-v1.0-clone`` matchee.

    Args:
        exclude_pid: opcionalmente excluye un PID (típicamente el propio del
                     supervisor, para no auto-matarse).

    Returns:
        Lista de PIDs de procesos uvicorn backend.main:app encontrados.

    Ante cualquier fallo de la sonda retorna ``[]`` (contrato legacy); el
    tri-estado "certain vs indemostrable" vive en ``_scan_rtb_backend_pids``.
    """
    pids, _certain = _scan_rtb_backend_pids(exclude_pid)
    return pids


def _scan_rtb_backend_pids(exclude_pid: int | None = None) -> tuple[list[int], bool]:
    """Escaneo WMI de backends del proyecto. Retorna ``(pids, certain)``.

    ``certain=False`` cuando la sonda NO pudo correr (subprocess falló,
    timeout, rc != 0 o salida no parseable): la ausencia de PIDs en ese caso
    NO prueba que no haya backends. Un rc 0 con salida vacía es una respuesta
    sana sin matches (cierta). Los paths que necesitan distinguir "confirmado
    ausente" de "indemostrable" (identidad de un PID rastreado, fix B2)
    consumen este tri-estado; los consumidores legacy siguen usando
    ``_find_rtb_backend_pids``.
    """
    ps_args, ps_env = _build_find_rtb_backend_ps_invocation(str(ROOT_DIR))
    try:
        result = subprocess.run(
            ps_args,
            capture_output=True,
            text=True,
            timeout=20,
            env=ps_env,
            creationflags=CREATE_NO_WINDOW,
        )
        if result.returncode != 0:
            logger.debug(
                "Get-CimInstance rc=%s detectando uvicorn: %s",
                result.returncode, (result.stderr or "").strip()[:200],
            )
            return [], False
        out = (result.stdout or "").strip()
        if not out:
            # Corrida sana sin matches: ausencia de PIDs CONFIRMADA.
            return [], True
        data = json.loads(out)
        items = data if isinstance(data, list) else [data]
        pids: list[int] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                pid = int(item.get("ProcessId", 0))
            except (ValueError, TypeError):
                continue
            if pid > 0 and pid != exclude_pid:
                pids.append(pid)
        return pids, True
    except Exception as exc:
        logger.debug("Get-CimInstance falló detectando uvicorn: %s", exc)
        return [], False


def _backend_identity_probe(pid: int) -> bool | None:
    """Tri-estado de identidad de proyecto para ``pid`` (fix B2).

    Returns:
        True  — la sonda WMI corrió limpia y lista al PID como backend del
                proyecto (identidad probada).
        False — la sonda WMI corrió limpia y el PID NO es un backend del
                proyecto (ausencia CONFIRMADA: referencia stale o PID
                reutilizado por un proceso ajeno).
        None  — la sonda NO pudo determinar identidad (WMI degradado): nada
                queda probado; los callers deben fallar cerrado.

    El positivo pasa por ``_is_pid_trusted_backend`` (misma sonda): si el PID
    figura como backend, la identidad queda probada sin un segundo escaneo.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    if _is_pid_trusted_backend(pid):
        return True
    pids, certain = _scan_rtb_backend_pids(exclude_pid=os.getpid())
    if not certain:
        return None
    return pid in pids


def _build_find_rtb_backend_ps_invocation(root_dir: str) -> tuple[list[str], dict[str, str]]:
    """Build the PowerShell invocation without interpolating ROOT_DIR into source."""
    ps_script = (
        "$rootDir = $env:RTB_ROOT_DIR; "
        "if ([string]::IsNullOrWhiteSpace($rootDir)) { exit 0 }; "
        "$rootEscaped = [regex]::Escape($rootDir); "
        "$rootLiteral = $rootDir.Replace('[', '[[]').Replace(']', '[]]'); "
        "$rootPrefix = $rootLiteral.TrimEnd('\\') + '\\*'; "
        "$appDirPattern = \"--app-dir\\s+`\"?\" + $rootEscaped + \"`\"?(?:\\s|`$)\"; "
        "Get-CimInstance Win32_Process -Filter "
        "\"Name='python.exe' OR Name='python3.exe' OR Name='pythonw.exe'\" "
        "| Where-Object { "
        "(($_.CommandLine -like '*uvicorn*') -or ($_.CommandLine -like '*cooperative_backend.py*')) "
        "-and $_.CommandLine -like '*backend.main:app*' "
        "-and ("
        "  ($_.CommandLine -match $appDirPattern) "
        "-or "
        "  ($_.ExecutablePath -ne $null -and $_.ExecutablePath -like $rootPrefix)"
        ") } "
        "| Select-Object ProcessId,CommandLine "
        "| ConvertTo-Json -Compress"
    )
    env = os.environ.copy()
    env["RTB_ROOT_DIR"] = root_dir
    return ["powershell", "-NoProfile", "-Command", ps_script], env


def _is_pid_trusted_backend(pid: int) -> bool:
    """Check if the given PID belongs to a project-owned uvicorn backend.

    Uses ``_find_rtb_backend_pids()`` which verifies either:
      - ``--app-dir <ROOT_DIR>`` marker in CommandLine (primary), or
      - ExecutablePath under ROOT_DIR, boundary-safe prefix (secondary).

    Returns:
        True if the PID is trusted/project-owned and safe to manage/kill.
    """
    trusted_pids = _find_rtb_backend_pids(exclude_pid=os.getpid())
    return pid in trusted_pids


def _kill_all_rtb_backends(exclude_pid: int | None = None) -> int:
    """Mata todos los procesos uvicorn backend.main detectados.

    .. deprecated:: CS-02b
        Retirada de los caminos del supervisor para BACKEND: la parada de
        backends es ahora exclusivamente cooperativa (ver sección CS-02b
        abajo). La función queda definida solo por compatibilidad; los paths
        vivos ya NO la invocan para backends.

    Returns:
        Cantidad de PIDs terminados.
    """
    pids = _find_rtb_backend_pids(exclude_pid=exclude_pid)
    for pid in pids:
        logger.warning("Backend uvicorn huérfano detectado (PID %d) — matando", pid)
        _kill_pid(pid)
    return len(pids)


# ══════════════════════════════════════════════════════════════════════════════
# CS-02b: parada cooperativa del backend (scripts/cooperative_backend.py)
#
# El backend se lanza SIEMPRE vía el wrapper cooperativo. La parada de CUALQUIER
# backend de este proyecto es exclusivamente cooperativa: pedido atómico
# ``stop-<pid>.json`` (token compartido por env) en un control-dir local al
# worktree, espera ACOTADA de exit del PID + recibo ``receipt-<pid>.json`` con
# {pid, token, event} matching. NINGÚN path mata un backend (ni taskkill ni
# proc.kill ni --force): ante timeout, recibo ausente/inválido, proceso viejo
# sin credenciales, proceso unhealthy o dueño ambiguo → FAIL-CLOSED: abortar
# la acción destructiva (sin lanzar un segundo escritor, sin reportar éxito)
# y requerir intervención del operador. La excepción one-time de riesgo para
# el proceso viejo ya-corriendo es una ventana SEPARADA autorizada por el
# owner — no existe fallback implícito hacia ella.
#
# Caveat: el token vive en el state file persistido (ACL por defecto, no
# privada) — asumimos estación operador single-user; hardening ACL pendiente.
# El recibo prueba SOLO la finalización del lifespan de Uvicorn, NO la
# durabilidad de registros de recorders (gap a reportar en CS-03).
# ══════════════════════════════════════════════════════════════════════════════


def _env_positive_float(name: str, default: float) -> float:
    """Float > 0 FINITO desde env de PROCESO, si no el default.

    Rechaza explícitamente inf/-inf/nan y overflow a infinito (``1e400``):
    un ``RTB_COOP_STOP_TIMEOUT_S=inf`` convertiría toda espera acotada del
    stop cooperativo en una espera eterna. NaN además falla ``> 0`` por sí
    solo; el chequeo ``isfinite`` cubre ambas direcciones del infinito.
    """
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        parsed = float(raw.strip())
    except ValueError:
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        return default
    return parsed


COOP_WRAPPER_PATH = ROOT_DIR / "scripts" / "cooperative_backend.py"
COOP_CONTROL_DIR = LOGS_DIR / "cooperative_control"   # local al worktree, bajo logs/
COOP_STOP_EVENT = "cooperative_stop"
COOP_STOP_TIMEOUT_S = _env_positive_float("RTB_COOP_STOP_TIMEOUT_S", 30.0)
COOP_POLL_INTERVAL_S = 0.25
# Mismo límite fail-closed que el wrapper (MAX_CONTROL_FILE_BYTES).
COOP_CONTROL_MAX_BYTES = 4096


def _coop_pending_path(control_dir: Path | str, pid: int) -> Path:
    """Filename del pedido de parada, ligado al PID a detener (protocolo wrapper)."""
    return Path(control_dir) / f"stop-{pid}.json"


def _coop_receipt_path(control_dir: Path | str, pid: int) -> Path:
    """Filename del recibo de apagado cooperativo, ligado al mismo PID."""
    return Path(control_dir) / f"receipt-{pid}.json"


def _write_coop_stop_request(control_dir: Path | str, pid: int, token: str) -> None:
    """Escribe el pedido de parada atómico ``stop-<pid>.json`` (lado supervisor).

    Espeja ``cooperative_backend.write_stop_request``: mismo schema
    ``{"token": <secreto>}``, escritura tmp + ``os.replace`` atómica. El token
    NUNCA se loguea ni viaja por argv.
    """
    control_dir = Path(control_dir)
    control_dir.mkdir(parents=True, exist_ok=True)
    data = json.dumps({"token": token}, separators=(",", ":")).encode("utf-8")
    tmp_path = control_dir / f".tmp-stop-{pid}-{os.getpid()}.json"
    tmp_path.write_bytes(data)
    os.replace(tmp_path, _coop_pending_path(control_dir, pid))


def _read_coop_receipt(control_dir: Path | str, pid: int, token: str) -> bool:
    """True SOLO con recibo exacto ``{pid, token, event: cooperative_stop}``.

    Parseo fail-closed (espejo del wrapper): symlinks/reparse points
    rechazados, tamaño acotado, schema estricto de 3 keys, token comparado en
    tiempo constante. Cualquier duda → False (nunca se interpreta como recibo).
    """
    path = _coop_receipt_path(control_dir, pid)
    try:
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode):
            return False
        reparse_attr = getattr(st, "st_file_attributes", 0)
        if reparse_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
        if st.st_size > COOP_CONTROL_MAX_BYTES:
            return False
        raw = path.read_bytes()
        if len(raw) > COOP_CONTROL_MAX_BYTES:
            return False
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict) or set(obj.keys()) != {"pid", "token", "event"}:
            return False
        if obj.get("event") != COOP_STOP_EVENT:
            return False
        if not isinstance(obj.get("pid"), int) or isinstance(obj.get("pid"), bool):
            return False
        if obj.get("pid") != pid:
            return False
        provided = obj.get("token")
        if not isinstance(provided, str):
            return False
        return hmac.compare_digest(str(token).encode("utf-8"), provided.encode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, TypeError):
        return False


def _remove_stale_coop_files(control_dir: Path | str, pid: int) -> None:
    """Borra stop/receipt residuales de lanzamientos previos para ``pid``.

    Anti reutilización de PID (CS-02b hardening): un ``stop-<pid>.json`` o
    ``receipt-<pid>.json`` de un proceso ANTERIOR con el mismo PID no debe
    sobrevivir a un lanzamiento nuevo — un recibo viejo jamás debe poder
    hacerse pasar por el apagado de otro proceso. Borrado safe/best-effort:
    solo archivos regulares dentro de un directorio real (se rechazan
    symlinks/reparse points y directorios inexistentes); FileNotFoundError y
    OSError se tragan — una limpieza fallida jamás bloquea el lanzamiento ni
    el pedido (el match de token sigue siendo la prueba primaria).
    """
    try:
        cdir = Path(control_dir)
        if cdir.is_symlink() or not cdir.is_dir():
            return
        for path in (_coop_pending_path(cdir, pid), _coop_receipt_path(cdir, pid)):
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.debug(
                    "No se pudo borrar archivo de control cooperativo %s: %s", path, exc
                )
    except OSError as exc:
        logger.debug(
            "Limpieza de archivos cooperativos omitida para PID %d: %s", pid, exc
        )


def _coop_stop_confirmed(
    control_dir: Path | str | None,
    pid: int,
    token: str | None,
    liveness: bool | None,
) -> bool:
    """Predicado ÚNICO de "clean": recibo matching AND exit CONFIRMADO.

    Lo comparten el pre-chequeo y el loop de espera de
    ``_request_cooperative_backend_stop``. Exigir AMBAS pruebas en un solo
    lugar evita que las dos superficies diverjan: un recibo matching con el
    PID aún vivo, o con la sonda de liveness indeterminada (None), JAMÁS
    acredita un apagado limpio. Sin token/control-dir no hay recibo válido.
    """
    return (
        liveness is False
        and bool(token)
        and bool(control_dir)
        and _read_coop_receipt(control_dir, pid, token)
    )


def _request_cooperative_backend_stop(
    state: dict,
    pid: int,
    *,
    max_wait_s: float | None = None,
    port_pid: int | None = None,
) -> str:
    """Pide la parada cooperativa de ``pid`` y espera (acotado) exit + recibo.

    Retorna:
      - "clean"   : PID terminó (exit PROBADO) Y recibo matching {pid, token,
                    event}. Ambas condiciones son obligatorias: un recibo
                    temprano/residual con el proceso aún vivo (o con el PID
                    reutilizado por otro proceso) JAMÁS acredita un apagado
                    limpio.
      - "exited" : PID terminó sin recibo válido (apagado no cooperativo / ya
                    estaba muerto). NO se escribe pedido si ya estaba muerto.
      - "timeout": PID sigue vivo tras ``max_wait_s`` (default COOP_STOP_TIMEOUT_S)
                    — incluye el caso "recibo matching pero exit no probado".
      - "refused": fail-closed previo al pedido (sin credenciales = proceso
                    viejo, PID sin identidad de proyecto = posible reutilización,
                    o dueño del puerto ambiguo).

    JAMÁS mata nada: la única vía de parada es el wrapper (Uvicorn dueño del
    apagado). Antes de escribir el pedido revalida la identidad del PID contra
    ``_find_rtb_backend_pids`` (proyecto/root exactos) — anti reutilización de
    PID. ``port_pid`` (opcional) valida el candidato creado como dueño del
    puerto: si el puerto pasó a manos de OTRO PID se rechaza el pedido.
    Los archivos de control residuales de lanzamientos previos con el mismo
    PID se eliminan antes de escribir el pedido (anti reutilización); si ya
    existe un recibo matching para ESTE pid+token, el apagado ya fue pedido y
    reconocido: no se reescribe un segundo pedido, solo se espera el exit.

    Tri-estado (fix C1 en superficie cooperativa): la sonda de liveness es
    ``_pid_liveness``. SOLO un False CONFIRMADO habilita "exited" o "clean"
    (recibo + exit probado). Una sonda indeterminada (None) es un POSIBLE
    writer vivo: con identidad de proyecto probada se escribe el pedido y se
    espera hasta timeout; sin identidad probada se REFUSA. Jamás colapsa a
    "exited"/"clean" ni habilita relanzamientos sobre un posible escritor.
    """
    if max_wait_s is None:
        max_wait_s = COOP_STOP_TIMEOUT_S
    token = state.get("backend_coop_token")
    control_dir = state.get("backend_coop_control_dir")
    liveness = _pid_liveness(pid)
    if liveness is False:
        # Nada que detener: un PID CONFIRMADO muerto no recibe pedidos ni
        # recibe kills. Única excepción: un recibo matching acredita que ESTE
        # proceso (pid + token de ESTE lanzamiento) completó un apagado
        # cooperativo limpio antes de exit — jamás degradarlo a "exited".
        if _coop_stop_confirmed(control_dir, pid, token, liveness):
            return "clean"
        return "exited"
    if not token or not control_dir:
        logger.error(
            "Backend (PID %d) sin credenciales de parada cooperativa en el state "
            "(proceso viejo pre-CS-02b) — fail-closed: NO se mata. La parada del "
            "proceso viejo requiere la ventana de mantenimiento separada y "
            "explícitamente autorizada por el owner.",
            pid,
        )
        return "refused"
    # Revalidación de identidad ANTES del pedido: PID vivo pero ya no es un
    # backend de este proyecto (reutilización de PID) → jamás escribir pedido.
    if pid not in _find_rtb_backend_pids(exclude_pid=os.getpid()):
        logger.error(
            "PID %d ya NO corresponde a un backend de este proyecto (posible "
            "reutilización de PID) — pedido de parada cooperativa RECHAZADO.",
            pid,
        )
        return "refused"
    if port_pid is not None and port_pid != pid:
        logger.error(
            "Dueño del puerto 8000 ambiguo: se esperaba PID %d pero el puerto "
            "está en manos de PID %d — pedido de parada RECHAZADO (fail-closed).",
            pid, port_pid,
        )
        return "refused"
    if _read_coop_receipt(control_dir, pid, token):
        # Recibo ya presente para ESTE pid+token: el apagado cooperativo fue
        # pedido y reconocido por otra vía. NO se borra (no es stale) ni se
        # reescribe un segundo pedido — solo se espera exit. "clean" exige
        # recibo AND exit probado; el loop de abajo lo decide.
        logger.info(
            "Recibo cooperativo ya presente para el backend (PID %d) — esperando "
            "exit probado sin reescribir el pedido.", pid,
        )
    else:
        # F2: borrar stop/receipt residuales de un lanzamiento previo con el
        # mismo PID antes de escribir el pedido. Si un recibo aparece DESPUÉS
        # de esta limpieza es porque el wrapper de ESTE lanzamiento lo escribió.
        _remove_stale_coop_files(control_dir, pid)
        try:
            _write_coop_stop_request(control_dir, pid, token)
        except OSError as exc:
            # Fail-closed: el pedido no llegó al disco (control dir inaccesible,
            # permisos, path inválido). No se reintenta, no se mata nada y no se
            # escribe un segundo pedido: la operación destructiva se aborta.
            # El mensaje NO incluye el token (jamás se loguea el secreto).
            logger.error(
                "No se pudo escribir el pedido de parada cooperativa del backend "
                "(PID %d, control dir %s): %s — fail-closed: no se mata ningún "
                "proceso y se aborta la operación. Intervención del operador "
                "requerida.",
                pid, control_dir, exc,
            )
            return "refused"
    logger.info(
        "Pedido de parada cooperativa escrito para el backend (PID %d); "
        "esperando exit + recibo limpio (hasta %.0fs)...",
        pid, max_wait_s,
    )
    deadline = time.monotonic() + max_wait_s
    while True:
        # "clean" exige AMBAS pruebas: recibo matching Y exit CONFIRMADO del
        # PID (``_pid_liveness`` is False). Un recibo sin exit probado (wrapper
        # aún terminando, recibo residual, o sonda indeterminada) NUNCA retorna
        # "clean". Una sonda indeterminada (None) jamás colapsa a "exited":
        # solo un False confirmado lo habilita; None sigue esperando hasta
        # deadline ⇒ "timeout" (fail-closed, posible writer vivo).
        liveness = _pid_liveness(pid)
        if _coop_stop_confirmed(control_dir, pid, token, liveness):
            return "clean"
        if liveness is False:
            return "exited"
        if time.monotonic() >= deadline:
            return "timeout"
        time.sleep(COOP_POLL_INTERVAL_S)


def _resolve_tracked_backend_for_stop(state: dict) -> tuple[str, int | None]:
    """Clasifica el PID backend rastreado antes de una parada cooperativa.

    Único dueño del gate TRI-ESTADO (fix C1/B2) compartido por
    ``_graceful_shutdown`` y ``cmd_stop`` — evita que las dos superficies
    diverjan en el manejo de identidad/liveness indeterminadas.

    Returns:
        ``(outcome, backend_pid)`` con ``backend_pid`` = valor crudo del state
        (aunque el gate lo haya limpiado):
          - ``("absent", None|pid)``: sin PID rastreado, o liveness CONFIRMADA
            muerta (False). Nada que detener.
          - ``("proceed", pid)``: PID posiblemente vivo con identidad de
            proyecto PROBADA (True); el caller intenta la parada cooperativa.
          - ``("foreign", pid)``: PID posiblemente vivo pero identidad
            CONFIRMADA ajena (False); la referencia stale YA fue limpiada del
            state.
          - ``("uncertain", pid)``: PID posiblemente vivo con identidad
            INDETERMINADA (sonda WMI degradada); el caller debe abortar
            fail-closed SIN limpiar la referencia (posible writer vivo).

    Una liveness indeterminada (None) jamás se colapsa a muerto: se intenta
    probar identidad y, si tampoco se puede, el caller aborta.
    """
    backend_pid = state.get("backend_pid")
    liveness = _pid_liveness(backend_pid) if backend_pid else False
    if not backend_pid or liveness is False:
        return "absent", backend_pid
    identity = _backend_identity_probe(backend_pid)
    if identity is True:
        return "proceed", backend_pid
    if identity is False:
        state["backend_pid"] = None
        return "foreign", backend_pid
    return "uncertain", backend_pid


def _collect_backend_stop_candidates(state: dict, port_pid: int | None) -> list[int]:
    """PIDs backend vivos a detener: ocupante del puerto, rastreado y huérfanos.

    Dedup preservando orden (puerto → rastreado → huérfanos); solo vivos.
    ``port_pid`` viene de la trust-probe del caller (sin re-probe acá para no
    introducir consultas reales de netstat en paths determinísticos).

    Tri-estado (fix C1): solo un False CONFIRMADO excluye un PID. Una sonda
    indeterminada (None) es un POSIBLE escritor vivo: el PID se INCLUYE como
    candidato para recibir el intento de parada cooperativa (cuyo fallo
    fail-closed aborta el relanzamiento) — jamás se lo saltea como muerto.
    """
    candidates: list[int] = []
    if port_pid and _pid_liveness(port_pid) is not False:
        candidates.append(port_pid)
    tracked = state.get("backend_pid")
    if tracked and tracked not in candidates and _pid_liveness(tracked) is not False:
        candidates.append(tracked)
    for pid in _find_rtb_backend_pids(exclude_pid=os.getpid()):
        if pid not in candidates and _pid_liveness(pid) is not False:
            candidates.append(pid)
    return candidates


UNCLEAN_MARKER_PREFIX = "unclean-"
UNCLEAN_MARKER_ACKED_SUFFIX = ".acked.json"
UNCLEAN_MARKER_RETENTION = 20
_LOGGED_UNCLEAN_MARKERS: dict[Path, dict] = {}  # ERROR ya emitido, ack pendiente


def _unclean_marker_files(control_dir: Path | None = None) -> list[Path]:
    """Marcadores ``unclean-<pid>[.acked].json`` escritos por el wrapper al morir.

    El backend que sale sin recibo limpio (lifespan shutdown fallido o parada
    cooperativa sin recibo) deja su propio marcador en el control dir: la
    evidencia no depende de que el supervisor estuviera esperando ni de
    ``supervisor_state.json`` (sin escritores concurrentes). Orden: más nuevo
    primero (mtime). Errores de I/O degradan a lista vacía.
    """
    directory = Path(control_dir) if control_dir is not None else COOP_CONTROL_DIR
    try:
        files = [
            f for f in directory.glob(f"{UNCLEAN_MARKER_PREFIX}*.json")
            if f.is_file() and not f.is_symlink()
        ]
        return sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        return []


def _read_unclean_marker(path: Path) -> dict:
    try:
        if path.stat().st_size > 4096:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _consume_unclean_markers(control_dir: Path | None = None) -> list[dict]:
    """Loop del supervisor (ÚNICO consumidor): ERROR una vez por marcador nuevo
    y ack por rename atómico a ``.acked.json``; retención acotada de los acked.
    ``status``/``stop`` solo leen. Retorna los marcadores recién reconocidos."""
    consumed: list[dict] = []
    for path in _unclean_marker_files(control_dir):
        if path.name.endswith(UNCLEAN_MARKER_ACKED_SUFFIX):
            continue
        ack = path.with_name(path.name[: -len(".json")] + UNCLEAN_MARKER_ACKED_SUFFIX)
        try:
            os.replace(path, ack)
        except OSError as exc:
            record = _read_unclean_marker(path)
            if _LOGGED_UNCLEAN_MARKERS.get(path) == record:
                continue
            logger.warning("No se pudo reconocer el marcador %s: %s", path.name, exc)
            _LOGGED_UNCLEAN_MARKERS[path] = record
        else:
            # El PID puede haberse reutilizado. Leer el evento que realmente
            # movimos, no una versión previa del mismo nombre.
            record = _read_unclean_marker(ack)
            consumed.append(record)
            if _LOGGED_UNCLEAN_MARKERS.pop(path, None) == record:
                continue
        logger.error(
            "Parada NO limpia del backend (PID %s, %s, %s) — salió sin recibo: "
            "posible pérdida del buffer de recorders",
            record.get("pid", "?"), record.get("reason", "?"), record.get("at", "?"),
        )
    acked = [f for f in _unclean_marker_files(control_dir) if f.name.endswith(UNCLEAN_MARKER_ACKED_SUFFIX)]
    for old in acked[UNCLEAN_MARKER_RETENTION:]:
        with contextlib.suppress(OSError):
            old.unlink()
    return consumed


def _unclean_stop_warning(control_dir: Path | None = None) -> str | None:
    """Línea de alerta con el marcador más reciente (reconocido o no)."""
    files = _unclean_marker_files(control_dir)
    if not files:
        return None
    record = _read_unclean_marker(files[0])
    return (f"⚠️  Última parada NO limpia: {record.get('at', '?')} "
            f"(PID {record.get('pid', '?')}, {record.get('reason', '?')}) — "
            "posible pérdida de buffer de recorders")


def _stop_backend_processes_fail_closed(
    state: dict,
    pids: list[int],
    *,
    context: str,
    max_wait_s: float | None = None,
    port_pid: int | None = None,
) -> bool:
    """Detiene cooperativamente cada PID; True SOLO si TODOS terminaron "clean".

    Ante el primer fallo (timeout/exited/refused) loguea el motivo y retorna
    False SIN matar nada y SIN intentar los PIDs restantes: el caller debe
    abortar la acción destructiva. El chequeo de dueño del puerto aplica solo
    al candidato que es dueño del puerto (un huérfano sin puerto no se bloquea
    por él).
    """
    for pid in pids:
        result = _request_cooperative_backend_stop(
            state,
            pid,
            max_wait_s=max_wait_s,
            port_pid=port_pid if pid == port_pid else None,
        )
        if result != "clean":
            logger.error(
                "Backend (PID %d) NO terminó por vía cooperativa (%s) [contexto=%s] — "
                "fail-closed: no se mata ningún proceso y se aborta la operación "
                "destructiva. Intervención del operador requerida.",
                pid, result, context,
            )
            return False
    return True


def _sweep_orphan_backends_cooperative(
    state: dict,
    listening_pid: int | None,
    tracked_pid: int | None = None,
) -> list[int]:
    """Barrido de huérfanos SOLO cooperativo. Retorna los PIDs que SIGUEN vivos.

    Reemplaza el kill incondicional de huérfanos: cada huérfano del proyecto
    (uvicorn backend.main sin el puerto) recibe pedido cooperativo; los que no
    terminan limpio quedan listados como remaining y NUNCA se matan. El caller
    decide conservar el flag de barrido pendiente y avisar al operador.
    """
    orphans = [
        pid
        for pid in _find_rtb_backend_pids(exclude_pid=os.getpid())
        if pid != listening_pid and pid != tracked_pid
    ]
    remaining: list[int] = []
    for pid in orphans:
        result = _request_cooperative_backend_stop(state, pid)
        if result == "clean":
            logger.warning(
                "Backend huérfano del proyecto (PID %d) detenido cooperativamente", pid
            )
        else:
            logger.error(
                "Backend huérfano del proyecto (PID %d) NO detenido (%s) — fail-closed: "
                "la parada forzada de backends está deshabilitada (protocolo "
                "cooperativo); requiere intervención del operador",
                pid, result,
            )
            remaining.append(pid)
    return remaining


def _netstat_pid_for_port(port: int) -> int | None:
    """Parsea ``netstat -ano`` buscando el PID en LISTENING del puerto dado.

    Helper secundario de ``_probe_port``: identidad (PID) cuando la capa TCP
    ya probó ocupado, o resolución positiva del estado cuando la capa TCP
    falló (timeout/OSError — hosts con RST de loopback lento).
    Retorna ``None`` tanto si netstat corrió limpio y no matcheó (contradicción
    — ver ``_probe_port``) como si falló/timeouteó (el caller distingue por
    ``result.returncode``, no por este valor solo).
    """
    result = subprocess.run(
        ["netstat", "-ano"],
        capture_output=True, text=True, timeout=15,
        creationflags=CREATE_NO_WINDOW,
    )
    if result.returncode != 0:
        raise RuntimeError(f"netstat rc={result.returncode}: {result.stderr.strip()[:200]}")
    for line in result.stdout.splitlines():
        if "LISTENING" in line:
            parts = line.split()
            if len(parts) >= 5:
                local_addr = parts[1]
                try:
                    local_port = int(local_addr.rsplit(":", 1)[-1])
                    if local_port == port:
                        pid = int(parts[-1])
                        if pid > 4:
                            return pid
                except (ValueError, IndexError):
                    pass
    return None


# Timeout del connect TCP de _probe_port. NO bajar de ~5s: algunos hosts
# (medido en este host Windows, 6/6 trials) retrasan el RST de loopback ~2.05s
# — un connect a un puerto GENUINAMENTE libre recién recibe el
# ConnectionRefusedError después de ~2s. El timeout debe SUPERAR esa latencia
# con margen (5s ≈ 2.4x) para que un puerto libre se reconozca como libre
# (refused) y no se confunda con indeterminate (timeout). Con el viejo
# timeout=2 el connect timeouteaba ~40ms antes del refusal → indeterminate
# perpetuo → confirm_stop abortaba → el backend nunca arrancaba.
PORT_PROBE_TCP_TIMEOUT_S = 5.0


# F10 (R4-003): rate limit de los WARNINGs del probe — durante un blackout de
# netstat el probe corre cada ~30s (y varias veces por ciclo con los GETs
# tolerados); sin límite, cientos de líneas entierran el ERROR periódico del
# streak. Primera ocurrencia por categoría = WARNING; repeticiones dentro de
# la ventana = DEBUG. Wall-clock OK: código de supervisión, no de indicadores.
_PROBE_WARN_INTERVAL_S = 300.0
_probe_warn_last_ts: dict[str, float] = {}


def _probe_warn_rate_limited(key: str, msg: str, *args) -> None:
    """WARNING la primera vez (y cada _PROBE_WARN_INTERVAL_S); DEBUG entremedio."""
    now = time.monotonic()
    last = _probe_warn_last_ts.get(key)
    if last is None or (now - last) >= _PROBE_WARN_INTERVAL_S:
        _probe_warn_last_ts[key] = now
        logger.warning(msg, *args)
    else:
        logger.debug(msg, *args)


def _probe_port(port: int) -> PortProbe:
    """Sonda tri-state de ocupación de un puerto TCP local.

    Capa PRIMARIA: conexión TCP directa (``socket.create_connection``).
    ``ConnectionRefusedError`` prueba el puerto libre sin tocar netstat —
    inmune a la carga de netstat/subprocess. OJO: en hosts con RST de
    loopback lento el refusal puede tardar ~2s (medido), por eso el timeout
    es ``PORT_PROBE_TCP_TIMEOUT_S`` (con margen sobre esa latencia). Una
    conexión exitosa prueba ocupado y pasa a la capa SECUNDARIA (netstat)
    solo para identidad (PID). Timeout/otro OSError no-refused de la capa
    TCP ⇒ fallback a netstat para resolver POSITIVAMENTE el estado:
    netstat limpio sin LISTENING = libre confirmado; netstat limpio con
    LISTENING = ocupado (+PID); netstat falla/timeoutea = indeterminado
    (AMBAS señales fallaron — el único indeterminate verdadero). Un fallo
    de netstat solo NUNCA produce "libre" (ese colapso es el bug que este
    helper arregla, mismo patrón tri-state que ``_pid_liveness``).

    Returns:
        PortProbe(state="free", pid=None, ...) — TCP refused, o TCP-timeout + netstat limpio sin listener.
        PortProbe(state="occupied", pid=N, ...) — netstat confirmó el PID LISTENING.
        PortProbe(state="indeterminate", pid=None, ...) — la sonda no pudo determinar el estado.
    """
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=PORT_PROBE_TCP_TIMEOUT_S)
    except ConnectionRefusedError:
        return PortProbe(state="free", pid=None, reason=f"TCP connect refused on port {port}")
    except OSError as exc:
        # Fallback: la capa TCP no pudo decidir (timeout/OSError transitorio)
        # — se le pide a netstat una resolución POSITIVA del estado. Solo si
        # netstat TAMBIÉN falla el resultado es indeterminate.
        try:
            pid = _netstat_pid_for_port(port)
        except Exception as ns_exc:
            _probe_warn_rate_limited(
                f"tcp:{port}",
                "Puerto %d: probe TCP falló (%s) y netstat también (%s) — "
                "estado indeterminado, nunca se asume libre",
                port, exc, ns_exc,
            )
            return PortProbe(
                state="indeterminate", pid=None,
                reason=f"TCP probe failed ({exc}) and netstat fallback failed ({ns_exc})",
            )
        if pid is not None:
            return PortProbe(
                state="occupied", pid=pid,
                reason=f"TCP probe failed ({exc}) but netstat found LISTENING pid={pid}",
            )
        # netstat corrió LIMPIO y no vio ningún LISTENING en el puerto:
        # confirmación positiva de libre (no es el colapso except→free —
        # acá netstat SÍ respondió).
        return PortProbe(
            state="free", pid=None,
            reason=f"TCP probe failed ({exc}) but clean netstat saw no LISTENING on port {port}",
        )
    else:
        # F9 (A-004): un OSError en el close NO debe propagar — subiría por
        # _get_backend_trust hasta el while principal (sin guard top-level) y
        # mataría el supervisor 24/7. El socket ya cumplió su función (probar
        # ocupado); un close fallido es irrelevante para el resultado.
        try:
            sock.close()
        except OSError:
            logger.debug("Puerto %d: sock.close() falló tras probe exitoso — ignorado", port)

    # TCP connect succeeded — the port IS occupied. netstat is identity-only
    # from here: it can find the LISTENING pid, but its failure must NEVER
    # downgrade this "occupied" back to "free".
    try:
        pid = _netstat_pid_for_port(port)
    except Exception as exc:
        _probe_warn_rate_limited(
            f"netstat:{port}",
            "Puerto %d: TCP ocupado pero netstat falló identificando el PID (%s) — "
            "estado indeterminado (NUNCA se declara libre con un socket ocupado)",
            port, exc,
        )
        return PortProbe(state="indeterminate", pid=None, reason=f"netstat identity failed: {exc}")

    if pid is None:
        # Clean netstat run, no LISTENING match — the listener died between
        # the two probes (race). A contradiction, NOT proof of "free": the
        # TCP layer already proved occupied a moment ago.
        _probe_warn_rate_limited(
            f"nomatch:{port}",
            "Puerto %d: TCP conectó pero netstat no encontró el LISTENING match "
            "(listener puede haber muerto entre sondas) — estado indeterminado",
            port,
        )
        return PortProbe(state="indeterminate", pid=None, reason="netstat found no LISTENING match after TCP connect")

    return PortProbe(state="occupied", pid=pid, reason=f"TCP connected + netstat LISTENING pid={pid}")


def _get_pid_from_port(port: int) -> int | None:
    """Wrapper legacy: PID si el puerto está ocupado (confirmado), si no None.

    Preserva el contrato histórico para los call sites informativos/never-kill
    (``_kill_port``, chequeos del puerto 5173 del frontend, warnings de
    shutdown) — ninguno de ellos debe cambiar de comportamiento. Los paths de
    lifecycle del backend (``_get_backend_trust``, arranque, loop principal)
    usan ``_probe_port`` directamente para distinguir "libre" de
    "indeterminado".
    """
    probe = _probe_port(port)
    return probe.pid if probe.state == "occupied" else None


def _kill_port(port: int) -> int | None:
    """Mata el proceso en LISTENING en el puerto dado. Retorna PID si mató, None si no."""
    pid = _get_pid_from_port(port)
    if pid:
        _kill_pid(pid)
    return pid


def _is_port_8000_trusted() -> tuple[bool, int | None]:
    """Determine whether port 8000 is occupied by a trusted project backend.

    Used to gate ALL recorder control-plane calls (start/stop/status) — a
    sibling/clone RTB backend on port 8000 must never have its recorder
    started, stopped, or polled by this supervisor.

    Returns:
        (True, None) if port is free (no untrusted occupant).
        (True, pid) if port is occupied by a trusted backend.
        (False, pid) if port is occupied by an untrusted process.
        (False, None) if the probe is indeterminate — an honest "do not
        trust, do not query" answer. Collapsing an indeterminate probe into
        (True, None) ("free") would be the same tri-state collapse bug fixed
        for ``_get_backend_trust``/``_probe_port``.
    """
    probe = _probe_port(8000)
    if probe.state == "free":
        return True, None
    if probe.state == "indeterminate":
        return False, None
    port_pid = probe.pid
    if port_pid is not None and _is_pid_trusted_backend(port_pid):
        return True, port_pid
    return False, port_pid


def _should_query_trusted_backend(trusted: bool, occupant: int | None) -> bool:
    """HTTP control-plane calls require a trusted PID, not merely a free port."""
    return trusted and occupant is not None


def _normalize_writer_marker_metadata(metadata: object) -> tuple[dict | None, int | None]:
    """Validate writer-marker metadata shape and coerce PID safely."""
    if not isinstance(metadata, dict):
        return None, None
    raw_pid = metadata.get("pid")
    try:
        pid = int(raw_pid)
    except (TypeError, ValueError):
        return metadata, None
    if pid <= 0:
        return metadata, None
    return metadata, pid


def _get_backend_trust() -> BackendTrust:
    """Return the BackendTrust status for port 8000.

    Consolidated trust helper — all control-plane paths (restart, stop,
    flush, recorder, health) MUST gate through this function before acting
    on the port-8000 occupant.  Uses the boundary-safe ``--app-dir`` marker
    via ``_is_pid_trusted_backend()``.

    Returns:
        BackendTrust(status="free") — port is unoccupied (TCP connect refused, confirmed).
        BackendTrust(status="trusted") — port occupied by project-owned backend.
        BackendTrust(status="untrusted") — port occupied by a non-project process.
        BackendTrust(status="indeterminate") — the port probe itself failed
        (TCP timeout, or TCP occupied but netstat could not resolve the pid).
        NEVER collapsed into "free" — that collapse was the netstat tri-state
        bug (3 false backend restarts in a 10h prod monitor, see
        mem `sdd/supervisor-netstat-tristate`). Callers MUST route this
        status to the no-response backoff path, never an immediate restart.
    """
    probe = _probe_port(8000)
    if probe.state == "free":
        return BackendTrust(status="free", pid=None, reason="port 8000 is free")
    if probe.state == "indeterminate":
        return BackendTrust(status="indeterminate", pid=None, reason=probe.reason)
    port_pid = probe.pid
    if port_pid is not None and _is_pid_trusted_backend(port_pid):
        return BackendTrust(
            status="trusted",
            pid=port_pid,
            reason="project-owned uvicorn backend",
        )
    trust = BackendTrust(
        status="untrusted",
        pid=port_pid,
        reason="port 8000 occupied by a process that is not project-owned",
    )
    logger.error(
        "Trust gate blocked: reason=untrusted_occupant pid=%s detail=%s — waiting for operator; no control-plane action will be taken.",
        port_pid,
        trust.reason,
    )
    return trust


def _safe_kill_port_8000(state: dict) -> int | None:
    """Kills the process on port 8000 ONLY if it belongs to this project.

    ALWAYS revalidates project trust via _is_pid_trusted_backend() before
    any kill, even when port_pid matches state["backend_pid"].  PID reuse
    by the OS can cause a stale tracked_pid to point to an unrelated
    process — killing without revalidation would be collateral damage.

    If the tracked_pid is stale (alive but no longer trusted), the state
    reference is cleared so downstream code does not try to manage it.

    Returns:
        PID of killed process, or None if no kill was performed
        (port was free, or occupant was untrusted).
    """
    port_pid = _get_pid_from_port(8000)
    if port_pid is None:
        return None

    # Always revalidate trust — never skip because of a stale tracked_pid
    is_trusted = _is_pid_trusted_backend(port_pid)
    if is_trusted:
        _kill_pid(port_pid)
        return port_pid

    # Clear stale tracked PID if it matches the untrusted occupant
    tracked_pid = state.get("backend_pid")
    if port_pid == tracked_pid:
        logger.warning(
            "Puerto 8000 PID %d coincide con el PID rastreado pero YA NO pertenece "
            "al proyecto (posible reutilización de PID). Limpiando referencia sin matar.",
            port_pid,
        )
        state["backend_pid"] = None

    # Untrusted process on our port — do NOT kill
    logger.error(
        "⚠️  Puerto 8000 ocupado por PID %d que NO pertenece a este proyecto "
        "(RTB-Flow-v1.0 en %s). NO se va a matar. Liberá el puerto manualmente.",
        port_pid, ROOT_DIR,
    )
    return None


def _record_restart_attempt(state: dict, reason: str | None = None) -> None:
    """Actualiza el estado del supervisor tras un intento de reinicio del backend.

    Incrementa el histórico (restart_count) Y el de sesión
    (session_restart_count) en el MISMO sitio — nunca divergen en cadencia.
    """
    state["restart_count"] = state.get("restart_count", 0) + 1
    state["session_restart_count"] = state.get("session_restart_count", 0) + 1
    timestamps = state.get("restart_timestamps", [])
    timestamps = timestamps + [time.time()]
    state["restart_timestamps"] = timestamps
    state["last_restart"] = _now_iso()
    if reason is not None:
        state["last_restart_reason"] = reason
    _save_state(state)


# H3: rotación por LANZAMIENTO (una sesión del backend = un archivo rotado),
# ya no por tamaño — un backend.log chico acumulaba días y 19 reinicios
# mezclados sin rotar nunca. 10 backups × ~10 MB típicos ≈ ≤100 MB acotados.
BACKEND_LOG_BACKUPS = 10                  # mantener backend.log + 10 rotaciones

# C3 (JD round 1): en un crash loop sostenido, rotar por lanzamiento recicla
# los 10 slots (~2.2 h con cooldown) y expulsa la PRIMERA sesión del burst (la
# causa raíz) antes de que el operador despierte. La primera rotación de un
# burst preserva una copia en backend.first-crash.log, que NO se sobreescribe
# hasta que una sesión sana resetee el marcador (state).
BACKEND_FIRST_CRASH_LOG_NAME = "backend.first-crash.log"
# Umbral de "sesión sana": la sesión previa acumuló al menos este uptime con
# polls healthy (backend_last_healthy_at - backend_started_at). Igual a
# COOLDOWN_WINDOW_S: una sesión que sobrevive la ventana anti-loop completa no
# es parte de un burst. Deliberadamente NO usa el instante del relanzamiento
# (una pausa de cooldown de 30 min lo inflaría y "sanaría" un crash falsamente).
BACKEND_HEALTHY_SESSION_MIN_S = 600


def _prev_backend_session_was_healthy(state: dict) -> bool:
    """True si la sesión previa del backend corrió SANA (no fue un crash rápido).

    Sana ⇔ acumuló >= BACKEND_HEALTHY_SESSION_MIN_S entre su lanzamiento
    (``backend_started_at``) y su último poll healthy (``backend_last_healthy_at``,
    sellado por el loop en cada health check OK). Datos ausentes/malformados o
    un last_healthy anterior al launch (heredado de otra sesión) ⇒ False
    (conservador: capturar de más es inocuo, capturar de menos pierde evidencia).
    Nunca levanta.
    """
    raw_started = state.get("backend_started_at")
    raw_healthy = state.get("backend_last_healthy_at")
    if not raw_started or not raw_healthy:
        return False
    try:
        started = datetime.fromisoformat(raw_started)
        last_healthy = datetime.fromisoformat(raw_healthy)
    except (ValueError, TypeError):
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    if last_healthy.tzinfo is None:
        last_healthy = last_healthy.replace(tzinfo=timezone.utc)
    return (last_healthy - started).total_seconds() >= BACKEND_HEALTHY_SESSION_MIN_S


def _rotate_backend_log(capture_first_crash: bool = False) -> bool:
    """Rota backend.log en CADA lanzamiento de uvicorn (H3).

    Hace: backend.log.9 → backend.log.10 (borra el .10 previo), ..., .log → .1
    Solo rota si el archivo existe y tiene contenido (>0 bytes) — así un
    archivo rotado siempre corresponde a una sesión real del backend.

    Con ``capture_first_crash=True`` (C3: primera rotación de un crash burst),
    ANTES de rotar copia el log actual a ``backend.first-crash.log`` para que
    la causa raíz sobreviva aunque el burst recicle los 10 slots rodantes.
    Retorna True solo si esa captura se concretó.
    """
    if not BACKEND_LOG_PATH.exists():
        return False
    if BACKEND_LOG_PATH.stat().st_size == 0:
        return False
    captured = False
    if capture_first_crash:
        first_crash = BACKEND_LOG_PATH.with_name(BACKEND_FIRST_CRASH_LOG_NAME)
        try:
            first_crash.write_bytes(BACKEND_LOG_PATH.read_bytes())
            captured = True
            logger.warning(
                "Crash burst detectado: primera sesión del burst preservada en %s "
                "(no se sobreescribe hasta una sesión sana)",
                first_crash.name,
            )
        except Exception as exc:
            logger.warning(
                "No se pudo preservar %s: %s — la causa raíz puede salir de la "
                "ventana rodante",
                first_crash.name, exc,
            )
    # Rotar backups (del más antiguo al más reciente)
    try:
        for i in range(BACKEND_LOG_BACKUPS, 0, -1):
            src = BACKEND_LOG_PATH.with_suffix(f".log.{i}")
            dst = BACKEND_LOG_PATH.with_suffix(f".log.{i + 1}")
            if src.exists():
                if i == BACKEND_LOG_BACKUPS:
                    src.unlink()   # borrar el más antiguo
                else:
                    src.rename(dst)
    except Exception as exc:
        logger.warning("Error rotando backups antiguos de backend.log: %s", exc)
    # Mover .log → .log.1
    backup = BACKEND_LOG_PATH.with_suffix(".log.1")
    try:
        BACKEND_LOG_PATH.rename(backup)
    except Exception as exc:
        # Si la rotación falla el log sigue creciendo — al menos loguearlo
        logger.warning("No se pudo rotar backend.log → %s: %s — continuando con append", backup.name, exc)
    return captured


def _backend_python_executable(child_env: dict[str, str]) -> str:
    """Evita el redirector Windows sin cambiar el entorno virtual del hijo.

    CPython usa __PYVENV_LAUNCHER__ para conservar sys.executable/prefix y
    site-packages al ejecutar directamente el intérprete base. Así Popen.pid
    identifica al runtime, no a un launcher intermedio.
    """
    if sys.platform == "win32" and sys.prefix != sys.base_prefix:
        executable = getattr(sys, "_base_executable", None)
        if not executable:
            raise RuntimeError("No se puede lanzar el backend con identidad PID estable")
        child_env["__PYVENV_LAUNCHER__"] = sys.executable
        return executable
    return sys.executable


def _start_uvicorn(
    reason: str | None = None,
    session_restart_count: int = 0,
    state: dict | None = None,
) -> subprocess.Popen:
    """Lanza uvicorn como proceso hijo. Logs del backend van a logs/backend.log.

    Rota el log en CADA lanzamiento (H3 — un archivo rotado = una sesión del
    backend), escribe un banner grep-able de sesión nueva y cierra el handle
    anterior para evitar acumular file descriptors muertos.

    Args:
        reason: motivo del lanzamiento (boot/dead/degraded/rss_recycle/...),
            solo informativo para el banner.
        session_restart_count: número de reinicio DE ESTA SESIÓN que representa
            este lanzamiento, solo informativo para el banner.
        state: estado persistido del supervisor. Si se pasa, habilita la
            retención C3: si la sesión previa NO fue sana y aún no se capturó
            la primera sesión del burst, la rotación preserva
            ``backend.first-crash.log`` y sella el marcador
            ``backend_first_crash_captured`` (el caller persiste el state).
            Una sesión previa sana resetea el marcador. Sin state (None), la
            rotación es la legacy pura (sin captura). Si se pasa, también
            registra ``backend_instance_token`` (identidad de instancia, ver
            abajo) para que ``_indeterminate_health_ok`` pueda verificarlo.
    """
    global _backend_log_handle
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    # Cerrar handle anterior si existe (del restart previo). En ambos call
    # paths el uvicorn viejo ya está muerto acá (kill + PORT_KILL_WAIT_S antes
    # de llegar), así que el rename de la rotación no choca con nuestro handle.
    if _backend_log_handle is not None:
        try:
            _backend_log_handle.close()
        except Exception:
            pass
        _backend_log_handle = None

    # Rotar SIEMPRE que haya contenido de una sesión previa. C3: si venimos de
    # una sesión NO sana (crash rápido) y el burst todavía no tiene su primera
    # sesión preservada, capturarla antes de rotar.
    capture_first_crash = False
    if state is not None:
        if _prev_backend_session_was_healthy(state):
            # Una sesión sana cierra el burst: el próximo incidente recaptura.
            state["backend_first_crash_captured"] = False
        elif not state.get("backend_first_crash_captured", False):
            capture_first_crash = True
    if _rotate_backend_log(capture_first_crash=capture_first_crash) and state is not None:
        state["backend_first_crash_captured"] = True

    _backend_log_handle = open(BACKEND_LOG_PATH, "a", encoding="utf-8")
    # Banner de sesión directamente en el handle (no vía logger): garantiza el
    # boundary grep-able incluso en el fallback degradado a append cuando el
    # rename de la rotación falló por un lock ajeno (PermissionError).
    _backend_log_handle.write(
        f"=== NUEVA SESIÓN BACKEND {_now_iso()} (supervisor PID {os.getpid()}, "
        f"reinicio de sesión #{session_restart_count}, motivo={reason}) ===\n"
    )
    _backend_log_handle.flush()
    # ``--app-dir`` es un marcador de identidad de proyecto inyectado en la
    # línea de comandos.  Sirve para que ``_find_rtb_backend_pids()`` pueda
    # detectar de forma inequívoca los backends que pertenecen a ESTE proyecto,
    # incluso cuando el python.exe del sistema tiene ExecutablePath fuera de
    # ROOT_DIR.  uvicorn >=0.19.0 lo soporta; requerimos >=0.27.0.
    #
    # Token de identidad de instancia: aleatorio POR LANZAMIENTO, inyectado
    # por env al hijo y persistido en el state. /health/hot-path lo devuelve
    # (backend/api/routes.py) y ``_indeterminate_health_ok`` lo compara para
    # probar SIN netstat que quien responde en el 8000 es ESTE uvicorn y no
    # un sibling/clone del mismo código (probe indeterminado).
    instance_token = secrets.token_hex(16)
    if state is not None:
        state["backend_instance_token"] = instance_token
    # CS-02b: token de parada cooperativa — aleatorio POR LANZAMIENTO (256
    # bits), inyectado SOLO por env (jamás argv ni logs) y persistido en el
    # state para que CUALQUIER supervisor de este worktree (esta sesión o la
    # siguiente) pueda pedir la parada cooperativa del hijo.
    coop_token = secrets.token_hex(32)
    if state is not None:
        state["backend_coop_token"] = coop_token
        state["backend_coop_control_dir"] = str(COOP_CONTROL_DIR)
    child_env = os.environ.copy()
    if state is not None and state.get("split_mode") is True:
        child_env["RTB_LAB_EXTERNAL"] = "1"
        saved = state.get("split_environment")
        if not isinstance(saved, dict):
            saved = {}
        for name in _SPLIT_ENV_NAMES:
            if isinstance(saved.get(name), str):
                child_env[name] = saved[name]
        child_env[SPLIT_L2_CAP_ENV] = split_l2_cap(
            saved.get(SPLIT_L2_CAP_ENV, child_env.get(SPLIT_L2_CAP_ENV)),
        )
    child_env["RTB_BACKEND_INSTANCE_TOKEN"] = instance_token
    child_env["RTB_BACKEND_STOP_TOKEN"] = coop_token
    # CS-02b: el hijo es el wrapper cooperativo (mismo cwd/app-dir/host/port;
    # CREATE_NO_WINDOW preservado). El wrapper replica --app-dir en su argv,
    # así que _find_rtb_backend_pids() sigue detectando la identidad del
    # proyecto (su filtro también matchea '*cooperative_backend.py*').
    executable = _backend_python_executable(child_env)
    proc = subprocess.Popen(
        [
            executable, str(COOP_WRAPPER_PATH),
            "--app", "backend.main:app",
            "--app-dir", str(ROOT_DIR),
            "--host", "0.0.0.0", "--port", "8000",
            "--control-dir", str(COOP_CONTROL_DIR),
        ],
        cwd=str(ROOT_DIR),
        stdout=_backend_log_handle,
        stderr=_backend_log_handle,
        env=child_env,
        creationflags=CREATE_NO_WINDOW,
    )
    # CS-02b hardening: borrar stop/receipt residuales para el PID del hijo.
    # Un archivo de un proceso previo que reutilizó este PID jamás debe poder
    # hacerse pasar por el apagado de ESTE lanzamiento (el recibo de ESTE
    # lanzamiento requiere el token recién generado; borrar los viejos evita
    # que un recibo residual sin exit probado confunda la acreditación).
    _remove_stale_coop_files(COOP_CONTROL_DIR, proc.pid)
    return proc


def _start_frontend(split: bool = False) -> subprocess.Popen | None:
    """Lanza `npm run dev` desde frontend/. Logs sobreescriben logs/frontend.log.

    Retorna el Popen si arrancó, None si npm no está disponible o falló.
    Cierra el handle anterior para evitar file descriptor leaks.
    """
    global _frontend_log_handle
    if not FRONTEND_DIR.exists():
        logger.warning("Frontend: directorio '%s' no encontrado — omitiendo", FRONTEND_DIR)
        return None
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    # Cerrar handle anterior si existe
    if _frontend_log_handle is not None:
        try:
            _frontend_log_handle.close()
        except Exception:
            pass
        _frontend_log_handle = None

    try:
        _frontend_log_handle = open(FRONTEND_LOG_PATH, "w", encoding="utf-8")  # overwrite
        frontend_env = {**os.environ, "VITE_APP_PROFILE": "data"} if split else None
        extra = {"env": frontend_env} if split else {}
        proc = subprocess.Popen(
            ["npm", "run", "dev", "--", "--port", "5174", "--strictPort"] if split else ["npm", "run", "dev"],
            cwd=str(FRONTEND_DIR),
            stdin=subprocess.DEVNULL,
            stdout=_frontend_log_handle,
            stderr=_frontend_log_handle,
            shell=True,  # necesario en Windows: npm es un .cmd, no un ejecutable
            creationflags=CREATE_NO_WINDOW,
            **extra,
        )
        return proc
    except Exception as exc:
        logger.warning("Frontend: error al lanzar npm run dev — %s", exc)
        if _frontend_log_handle is not None:
            try:
                _frontend_log_handle.close()
            except Exception:
                pass
            _frontend_log_handle = None
        return None


# ── Core supervisor logic ────────────────────────────────────────────────────
def _wait_for_backend(max_wait_s: float = BACKEND_STARTUP_WAIT_S, backend_pid: int | None = None) -> bool:
    """Polling until the backend responds with ``healthy: true`` or deadline expires.

    Uses /health/hot-path.  Requires ``healthy: true`` in the response body —
    a bare HTTP 200 or a degraded response (``healthy: false``, missing key)
    is NOT sufficient.  This prevents the supervisor from declaring the backend
    ready before all critical subsystems (WS, indicator scheduler, recorder) are
    initialised.
    """
    deadline = time.time() + max_wait_s
    # F5: this uses time.time() (wall-clock), which IS correct here — this is
    # supervisor process-management/beat-throttling code, not indicator/backtest
    # logic, so the project's sim-time-only rule (CLAUDE.md "Fidelity") does not
    # apply. Do not "fix" this to sim-time.
    last_beat_at: float | None = None
    while time.time() < deadline:
        # C5: keep the loop heartbeat fresh during this long (up to cold-start
        # budget) blocking wait, so a healthy loop mid-restart is never misread as
        # stale. No state dict in scope here → _beat() does its own load/save
        # round-trip touching only the heartbeat keys.
        # F5: throttled to at most once every ~10s (the poll interval is 2s, so
        # unthrottled this was ~60 full state-file rewrites per cold start — the
        # heartbeat only needs to stay fresh relative to
        # SUPERVISOR_LOOP_HEARTBEAT_STALE_S (190s), not every single poll tick).
        # Always beat on the very first iteration.
        now = time.time()
        if last_beat_at is None or (now - last_beat_at) >= 10.0:
            _beat()
            last_beat_at = now
        # F3: use _pid_liveness (tri-state), NOT _pid_alive — only a definitive
        # False (tasklist ran cleanly and the PID is confirmed gone) aborts the
        # wait. An indeterminate probe (None, transient tasklist glitch) must
        # keep polling instead of declaring a possibly-healthy, still-seeding
        # uvicorn dead and having the caller proc.kill() it.
        if backend_pid and _pid_liveness(backend_pid) is False:
            logger.error("El proceso uvicorn (PID %d) terminó inesperadamente", backend_pid)
            return False
        if backend_pid is not None:
            trust = _get_backend_trust()
            # F1 (A-001): tolerar `indeterminate` con el MISMO criterio que
            # _get_hot_path_if_trusted — durante un blackout de netstat el
            # uvicorn recién lanzado sondea indeterminado (TCP conecta pero
            # netstat no resuelve identidad); gatear el poll en "trusted"
            # hacía que el wait jamás consultara health, expirara el budget y
            # el caller matara un backend SANO (churn start/kill durante todo
            # el blackout). El GET read-only de abajo decide: un 200 healthy
            # en loopback prueba que nuestro backend está arriba aunque la
            # identidad del puerto sea indemostrable.
            if trust.status != "indeterminate" and (
                trust.status != "trusted" or trust.pid != backend_pid
            ):
                time.sleep(2)
                continue
        data = _get("/health/hot-path")
        if data is not None and data.get("healthy", False):
            return True
        time.sleep(2)
    return False


def _get_hot_path_if_trusted(timeout: float = HEALTH_TIMEOUT_S) -> tuple[BackendTrust, dict | None]:
    """Trust-gate the hot-path query so untrusted occupants receive no HTTP calls.

    Exception: ``indeterminate`` still performs the READ-ONLY loopback health
    GET. A netstat probe failure says nothing about whether a healthy backend
    is actually listening on 8000 — a harmless GET is the only way a genuinely
    healthy backend survives a netstat blackout without a false restart.
    Mutating calls (POST /start /stop /flatten, recorder control) require
    PROVEN instance identity: on ``indeterminate`` they fire only when the
    health response's ``instance_token`` matches the token this supervisor
    injected at launch (``_indeterminate_health_ok``) — a bare health-200 is
    NEVER enough (a same-code sibling/clone would also answer healthy).
    """
    trust = _get_backend_trust()
    if trust.status == "indeterminate":
        return trust, _get("/health/hot-path", timeout=timeout)
    if trust.status != "trusted" or trust.pid is None:
        return trust, None
    return trust, _get("/health/hot-path", timeout=timeout)


def _ensure_recorder(state: dict, *, allow_indeterminate_healthy: bool = False) -> bool:
    """Inicia el HFRecorder si no está corriendo. Reintenta hasta RECORDER_RETRY_COUNT veces.

    Gated behind _is_port_8000_trusted(): never starts or polls a recorder
    on an untrusted sibling/clone backend occupying port 8000.

    ``allow_indeterminate_healthy`` (F3/R4-001): con probe indeterminado pero
    backend confirmado healthy vía GET read-only, el monitoreo del recorder
    NO se pausa — el status GET se tolera y el POST /start queda gateado por
    la confirmación de health dentro de _trusted_post. Nunca aplica a untrusted.
    """
    trusted, occupant = _is_port_8000_trusted()
    if not _should_query_trusted_backend(trusted, occupant):
        indeterminate = (not trusted) and (occupant is None)
        if not (indeterminate and allow_indeterminate_healthy):
            if occupant is not None:
                logger.warning(
                    "HFRecorder: puerto 8000 ocupado por PID %d que NO pertenece a este "
                    "proyecto (%s). Omitiendo inicio/control del recorder.",
                    occupant, ROOT_DIR,
                )
            return False

    for attempt in range(1, RECORDER_RETRY_COUNT + 1):
        data = _trusted_get(
            "/recorder/depth-hf/status",
            **_ind_kw(allow_indeterminate_healthy),
        )
        if data is None:
            logger.warning(
                "HFRecorder: backend no disponible (intento %d/%d)", attempt, RECORDER_RETRY_COUNT
            )
            if attempt < RECORDER_RETRY_COUNT:
                time.sleep(RECORDER_RETRY_WAIT_S)
            continue

        if data.get("running"):
            if attempt == 1:
                logger.info("HFRecorder: ya está grabando")
            return True

        code, _ = _trusted_post(
            "/recorder/depth-hf/start",
            **_ind_kw(allow_indeterminate_healthy),
        )
        if code == 200:
            logger.info("HFRecorder: iniciado exitosamente")
            return True
        elif code == 409:
            logger.info("HFRecorder: ya estaba activo (409)")
            return True
        else:
            logger.warning(
                "HFRecorder: fallo al iniciar (%s, intento %d/%d)",
                _fmt_post_code(code), attempt, RECORDER_RETRY_COUNT,
            )
            if attempt < RECORDER_RETRY_COUNT:
                time.sleep(RECORDER_RETRY_WAIT_S)

    logger.error("HFRecorder: no se pudo iniciar después de %d intentos", RECORDER_RETRY_COUNT)
    return False


def _ensure_l2_raw_recorder(state: dict, *, allow_indeterminate_healthy: bool = False) -> bool:
    """Inicia el DepthL2RawRecorder si no está corriendo. Reintenta hasta RECORDER_RETRY_COUNT veces.

    Mirror de ``_ensure_recorder`` (HFRecorder) para el L2RawRecorder. Este
    recorder es manual-start por diseño (``backend/api/routes.py`` lo
    instancia recién ante el primer POST /start) — el supervisor es lo que
    convierte eso en auto-start, para que el operador no tenga que acordarse
    de arrancarlo a mano en cada boot del backend.

    Gated behind _is_port_8000_trusted(): never starts or polls a recorder
    on an untrusted sibling/clone backend occupying port 8000.

    ``allow_indeterminate_healthy`` (F3/R4-001): mismo opt-in que
    ``_ensure_recorder`` — ver docstring ahí.
    """
    trusted, occupant = _is_port_8000_trusted()
    if not _should_query_trusted_backend(trusted, occupant):
        indeterminate = (not trusted) and (occupant is None)
        if not (indeterminate and allow_indeterminate_healthy):
            if occupant is not None:
                logger.warning(
                    "L2RawRecorder: puerto 8000 ocupado por PID %d que NO pertenece a este "
                    "proyecto (%s). Omitiendo inicio/control del recorder.",
                    occupant, ROOT_DIR,
                )
            return False

    for attempt in range(1, RECORDER_RETRY_COUNT + 1):
        data = _trusted_get(
            "/recorder/depth-l2-raw/status",
            **_ind_kw(allow_indeterminate_healthy),
        )
        if data is None:
            logger.warning(
                "L2RawRecorder: backend no disponible (intento %d/%d)", attempt, RECORDER_RETRY_COUNT
            )
            if attempt < RECORDER_RETRY_COUNT:
                time.sleep(RECORDER_RETRY_WAIT_S)
            continue

        if data.get("running"):
            if attempt == 1:
                logger.info("L2RawRecorder: ya está grabando")
            return True

        code, _ = _trusted_post(
            "/recorder/depth-l2-raw/start",
            **_ind_kw(allow_indeterminate_healthy),
        )
        if code == 200:
            logger.info("L2RawRecorder: iniciado exitosamente")
            return True
        elif code == 409:
            logger.info("L2RawRecorder: ya estaba activo (409)")
            return True
        else:
            logger.warning(
                "L2RawRecorder: fallo al iniciar (%s, intento %d/%d)",
                _fmt_post_code(code), attempt, RECORDER_RETRY_COUNT,
            )
            if attempt < RECORDER_RETRY_COUNT:
                time.sleep(RECORDER_RETRY_WAIT_S)

    logger.error("L2RawRecorder: no se pudo iniciar después de %d intentos", RECORDER_RETRY_COUNT)
    return False


def _monitor_recorders(state: dict, *, allow_indeterminate_healthy: bool = False) -> None:
    """Watchdog de liveness de AMBOS recorders (HF + L2) con debounce.

    Extraído del branch healthy del loop principal para poder correr TAMBIÉN
    durante un streak indeterminate-but-healthy (F3/R4-001): los recorders son
    capture-or-lose-forever y su monitoreo no debe pausarse solo porque netstat
    no pueda probar la identidad del puerto — el backend ya respondió healthy
    200, así que sus endpoints de status son alcanzables read-only. Lo único
    que se suspende en ese estado es el lifecycle DESTRUCTIVO del backend
    (restart/RSS-recycle/degraded-strikes), nunca este watchdog.
    """
    rec_data = _trusted_get(
        "/recorder/depth-hf/status", timeout=3,
        **_ind_kw(allow_indeterminate_healthy),
    )
    if rec_data is not None and rec_data.get("running"):
        # Recorder confirma que está grabando — resetear todos los contadores
        if state.get("recorder_not_running_count", 0) > 0:
            state["recorder_not_running_count"] = 0
            _save_state(state)
        if state.get("recorder_status_timeout_count", 0) > 0:
            state["recorder_status_timeout_count"] = 0
            _save_state(state)
    elif rec_data is None:
        # Timeout del endpoint — backend busy (LLM run, backtest, lag de event loop)
        # Track separately from running=false to distinguish load from crash.
        fails = state.get("recorder_status_timeout_count", 0) + 1
        state["recorder_status_timeout_count"] = fails
        _save_state(state)
        logger.debug(
            "HFRecorder: timeout en status check (%d/%d) — backend ocupado, no se reinicia",
            fails, RECORDER_RESTART_CONSECUTIVE_FAILS,
        )
        if fails >= RECORDER_RESTART_CONSECUTIVE_FAILS:
            logger.warning(
                "HFRecorder: timeout en %d ciclos consecutivos — reiniciando recorder",
                fails,
            )
            state["recorder_status_timeout_count"] = 0
            _save_state(state)
            _ensure_recorder(state, **_ind_kw(allow_indeterminate_healthy))
    else:
        # rec_data disponible pero running=False — recorder realmente detenido
        fails = state.get("recorder_not_running_count", 0) + 1
        state["recorder_not_running_count"] = fails
        _save_state(state)
        if fails >= RECORDER_RESTART_CONSECUTIVE_FAILS:
            logger.warning(
                "HFRecorder detenido (%d ciclos consecutivos) — reiniciando...",
                fails,
            )
            state["recorder_not_running_count"] = 0
            _save_state(state)
            _ensure_recorder(state, **_ind_kw(allow_indeterminate_healthy))
        else:
            logger.info(
                "HFRecorder: running=false (ciclo %d/%d) — esperando confirmación antes de reiniciar",
                fails, RECORDER_RESTART_CONSECUTIVE_FAILS,
            )

    # ── L2RawRecorder monitor (independent debounce, mirrors HFRecorder above) ──
    l2_rec_data = _trusted_get(
        "/recorder/depth-l2-raw/status", timeout=3,
        **_ind_kw(allow_indeterminate_healthy),
    )
    if l2_rec_data is not None and l2_rec_data.get("running"):
        # Recorder confirma que está grabando — resetear todos los contadores
        if state.get("l2_recorder_not_running_count", 0) > 0:
            state["l2_recorder_not_running_count"] = 0
            _save_state(state)
        if state.get("l2_recorder_status_timeout_count", 0) > 0:
            state["l2_recorder_status_timeout_count"] = 0
            _save_state(state)
    elif l2_rec_data is None:
        # Timeout del endpoint — backend busy (LLM run, backtest, lag de event loop)
        fails = state.get("l2_recorder_status_timeout_count", 0) + 1
        state["l2_recorder_status_timeout_count"] = fails
        _save_state(state)
        logger.debug(
            "L2RawRecorder: timeout en status check (%d/%d) — backend ocupado, no se reinicia",
            fails, L2_RECORDER_RESTART_CONSECUTIVE_FAILS,
        )
        if fails >= L2_RECORDER_RESTART_CONSECUTIVE_FAILS:
            logger.warning(
                "L2RawRecorder: timeout en %d ciclos consecutivos — reiniciando recorder",
                fails,
            )
            state["l2_recorder_status_timeout_count"] = 0
            _save_state(state)
            _ensure_l2_raw_recorder(state, **_ind_kw(allow_indeterminate_healthy))
    else:
        # l2_rec_data disponible pero running=False — recorder realmente detenido.
        # Silent death = pérdida permanente del stream (capture-or-lose-forever),
        # por eso el mismo debounce/relanzamiento que el HFRecorder.
        fails = state.get("l2_recorder_not_running_count", 0) + 1
        state["l2_recorder_not_running_count"] = fails
        _save_state(state)
        if fails >= L2_RECORDER_RESTART_CONSECUTIVE_FAILS:
            logger.warning(
                "L2RawRecorder detenido (%d ciclos consecutivos) — reiniciando...",
                fails,
            )
            state["l2_recorder_not_running_count"] = 0
            _save_state(state)
            _ensure_l2_raw_recorder(state, **_ind_kw(allow_indeterminate_healthy))
        else:
            logger.info(
                "L2RawRecorder: running=false (ciclo %d/%d) — esperando confirmación antes de reiniciar",
                fails, L2_RECORDER_RESTART_CONSECUTIVE_FAILS,
            )


def _ensure_frontend(state: dict) -> None:
    """Arranca el frontend si el puerto 5173 no está ocupado.

    Solo se llama una vez al inicio. No se reinicia si se cae.
    """
    split = state.get("split_mode") is True
    port = 5174 if split else 5173
    existing_pid = _get_pid_from_port(port)
    if existing_pid:
        tracked_pid = state.get("frontend_pid")
        if tracked_pid and tracked_pid == existing_pid and _pid_alive(existing_pid):
            state["frontend_pid"] = existing_pid
            logger.info("Frontend: ya corriendo en puerto %d (PID %d) — no se arranca de nuevo", port, existing_pid)
        else:
            state["frontend_pid"] = None
            logger.warning(
                "Frontend: puerto %d ocupado por PID %d no rastreado por este supervisor — no se va a adoptar ni matar.",
                port, existing_pid,
            )
        return

    logger.info("Frontend: arrancando npm run dev (logs en %s)...", FRONTEND_LOG_PATH.name)
    proc = _start_frontend(split=True) if split else _start_frontend()
    if proc:
        state["frontend_pid"] = proc.pid
        logger.info("Frontend: lanzado (PID %d) → http://localhost:%d", proc.pid, port)
    else:
        state["frontend_pid"] = None
        logger.warning("Frontend: no se pudo arrancar (no crítico — backend y recorder siguen activos)")


def _best_effort_flush_recorders(state: dict, max_wait_s: float = 6.0) -> None:
    """Best-effort flush of BOTH capture-or-lose-forever recorders before a
    forced kill, then a bounded wait for each to reach a SAFE-stopped state so
    the kill can't truncate a parquet mid-write.

    Used only by the forced-recycle path (fixes B): when confirm_stop keeps
    aborting we still try to salvage both the HFRecorder AND the L2RawRecorder
    (either can be the stream that wedged confirm_stop), but NEVER block the
    recycle — after the stop POSTs and a short poll we proceed regardless and
    log the actual unconfirmed pending counts so the operator can audit the loss.
    """
    for path, label in (
        ("/recorder/depth-hf/stop", "HFRecorder"),
        ("/recorder/depth-l2-raw/stop", "L2RawRecorder"),
    ):
        try:
            code, _ = _trusted_post(path, timeout=8)
            logger.warning(
                "forced recycle: flush best-effort de %s (%s)", label, _fmt_post_code(code)
            )
        except Exception as e:  # noqa: BLE001 — best effort, must not block the recycle
            logger.warning("forced recycle: flush best-effort de %s falló: %s", label, e)

    # Give the writers a moment to finish so the kill doesn't truncate a parquet.
    deadline = time.time() + max_wait_s
    hf = l2 = None
    while time.time() < deadline:
        hf = _trusted_get("/recorder/depth-hf/status", timeout=2)
        l2 = _trusted_get("/recorder/depth-l2-raw/status", timeout=2)
        if _is_safe_recorder_stopped_status(hf) and _is_safe_l2_recorder_stopped_status(l2):
            logger.warning("forced recycle: ambos recorders en estado seguro pre-kill")
            return
        time.sleep(1.0)
    logger.error(
        "forced recycle: recorders NO confirmaron estado seguro en %ds — matando igual "
        "(posible pérdida/truncado: HF pending=%s, L2 pending_diff=%s pending_ckpt=%s)",
        int(max_wait_s),
        (hf or {}).get("pending_buffer_count") if isinstance(hf, dict) else "?",
        (l2 or {}).get("pending_diff_count") if isinstance(l2, dict) else "?",
        (l2 or {}).get("pending_checkpoint_count") if isinstance(l2, dict) else "?",
    )


def _restart_backend(state: dict, initial_startup: bool = False, reason: str | None = None) -> bool:
    """Ciclo completo: flush recorder → matar → esperar → lanzar → verificar.

    Args:
        state: Estado del supervisor (mutado in-place).
        initial_startup: Si es True, NO se incrementan los contadores de
            reinicio ni se registra timestamp para el cooldown. Solo debe
            usarse en el arranque inicial del supervisor, no en reinicios
            por degradación/fallo.

    Retorna True si el backend responde."""
    logger.info("Iniciando secuencia de reinicio del backend...")
    _beat(state)  # C5: refresh heartbeat before the long, loop-blocking restart

    if not initial_startup and reason is not None:
        state["last_restart_reason"] = reason
        _save_state(state)

    trust = _get_backend_trust()
    tracked_pid = state.get("backend_pid")
    tracked_backend_active = False
    if tracked_pid:
        # B2: el PID rastreado se resuelve por identidad TRI-STATE antes de
        # decidir nada. Un PID reutilizado por un proceso ajeno jamás recibe
        # un pedido de parada cooperativa (el revalidador lo rechazaría con
        # "refused" y bloquearía el reinicio para siempre): la referencia
        # stale se limpia y el ciclo prosigue. Con identidad INCIERTA (WMI
        # degradado) sobre un PID posiblemente vivo, fail-closed: se preserva
        # la referencia y el reinicio aborta (jamás un segundo escritor).
        tracked_identity = _backend_identity_probe(tracked_pid)
        if tracked_identity is False:
            logger.warning(
                "PID rastreado %d ya NO es un backend de este proyecto "
                "(referencia stale o reutilización de PID por un proceso "
                "ajeno) — limpiando la referencia sin enviar pedido de parada",
                tracked_pid,
            )
            state["backend_pid"] = None
            _save_state(state)
            tracked_pid = None
        elif tracked_identity is None:
            if _pid_liveness(tracked_pid) is False:
                logger.info(
                    "PID rastreado %d confirmado muerto (identidad indemostrable "
                    "por sonda degradada) — limpiando la referencia stale",
                    tracked_pid,
                )
                state["backend_pid"] = None
                _save_state(state)
                tracked_pid = None
            else:
                logger.error(
                    "Identidad del PID rastreado %d INDETERMINADA (sonda WMI "
                    "degradada) y el PID posiblemente sigue vivo — fail-closed: "
                    "abortando el reinicio, la referencia se preserva (posible "
                    "writer vivo). Reintentar cuando la sonda se recupere.",
                    tracked_pid,
                )
                return False
        else:
            tracked_backend_active = True
    orphan_backend_pids, orphan_scan_certain = _scan_rtb_backend_pids(exclude_pid=os.getpid())
    if trust.status == "free" and not orphan_scan_certain:
        logger.error(
            "Escaneo de procesos no concluyente con el puerto 8000 libre — no se "
            "lanza un backend (posible escritor vivo sin listener); se reintenta "
            "en el próximo ciclo"
        )
        return False
    # Lost listener (incidente 2026-11-29): el backend sigue vivo pero ya no
    # escucha en 8000 (p.ej. WinError 64 cerró el socket del accept). El flush
    # HTTP de confirm_stop es IMPOSIBLE con el puerto libre — exigirlo abortaba
    # cada ciclo para siempre. La parada cooperativa por archivo (abajo) sigue
    # siendo fail-closed: solo un recibo limpio — escrito tras el lifespan
    # shutdown, que cierra los recorders — habilita el relanzamiento.
    lost_listener = trust.status == "free" and (
        tracked_backend_active or bool(orphan_backend_pids)
    )
    needs_confirm_stop = trust.status != "free"
    if lost_listener:
        logger.warning(
            "Puerto 8000 libre con backend vivo (PID rastreado=%s, huérfanos=%s) — "
            "listener perdido: se omite el flush HTTP de recorders (imposible) y se "
            "exige parada cooperativa con recibo (el lifespan cierra los recorders)",
            tracked_pid, orphan_backend_pids,
        )

    # ── confirm_stop: flush de los recorders + confirmar detenido antes de matar ──
    if needs_confirm_stop:
        # W2: presupuesto = el ceiling completo del stop POST (30s). Con 15s el
        # min(ceiling, max_wait_s) dejaba el ceiling documentado sin efecto
        # (10s→15s reales) — y la evidencia de campo (~16/20 recycles abortados
        # por stop >10s, con drain de flushes + flush parquet final síncrono en
        # un backend bloated) pide el presupuesto completo. Mismo valor que el
        # teardown manual (cmd_stop). El peor caso del path de restart sigue
        # dentro del heartbeat-stale de 190s gracias a los beats (W13).
        if confirm_stop(state, max_wait_s=RECORDER_STOP_POST_TIMEOUT_CEILING_S):
            # Persist the reset NOW: state is reloaded from disk each loop
            # iteration, so an in-memory-only reset would be lost if a later stage
            # (kill/relaunch) fails before the end-of-function save.
            state["confirm_stop_abort_streak"] = 0
            _save_state(state)
        else:
            streak = state.get("confirm_stop_abort_streak", 0) + 1
            state["confirm_stop_abort_streak"] = streak
            _save_state(state)
            if streak < FORCED_RECYCLE_ABORT_THRESHOLD:
                logger.error(
                    "confirm_stop no confirmó un estado seguro del recorder — "
                    "abortando reinicio destructivo del backend (abort %d/%d)",
                    streak, FORCED_RECYCLE_ABORT_THRESHOLD,
                )
                # Fix C: confirm_stop may have already STOPPED the recorders (HF
                # flush succeeds, then the L2 flush fails) before aborting; if the
                # backend is still ALIVE, re-ensure them NOW instead of leaving a
                # multi-minute recording gap until the watchdog notices. Guard on
                # liveness so a fully-hung/dead backend doesn't cost useless
                # retries here. Both _ensure_* are idempotent.
                backend_pid = state.get("backend_pid")
                if backend_pid and _pid_alive(backend_pid):
                    _beat(state)  # W13: settle-wait + ensures bloquean el loop
                    # F3c/W7: gate por ESTADO, no por sabor del abort. Un stop
                    # POST que falla con connection-reset DESPUÉS de que el
                    # server recibió el request mapea a "unreachable", pero el
                    # stop() server-side puede seguir corriendo sosteniendo el
                    # writer_lock — re-POSTear /start ahí es el mismo race
                    # (HTTP 500) que el sabor "timeout". El settle-wait es
                    # barato y seguro para todo sabor donde un stop pudo llegar
                    # a NUESTRO backend (timeout/unreachable/unsafe/
                    # unconfirmed): si no hay stop en vuelo, el primer poll ya
                    # devuelve settled.
                    # F4 (JD r2): EXCEPTO 'untrusted' — ahí el trust gate
                    # short-circuitea cada poll a GET_NO_ANSWER (quemaría los
                    # 20s enteros sin información) y ningún stop() nuestro
                    # puede estar en vuelo detrás de un ocupante ajeno del
                    # puerto. Re-asegurar de inmediato, como antes: los
                    # _ensure_* son idempotentes y trust-gated por sí mismos.
                    # F8 (B-003): 'indeterminate' NO es 'untrusted' — la
                    # premisa "un ajeno posee el puerto" no está probada y un
                    # stop() nuestro SÍ pudo quedar en vuelo. El settle-wait
                    # corre con los GETs read-only tolerados para que los
                    # polls informen en vez de quemar el presupuesto.
                    last_abort = state.get("confirm_stop_last_abort")
                    allow_ind = last_abort == "indeterminate"
                    if (last_abort == "untrusted"
                            or _wait_recorders_stop_settled(
                                **_ind_kw(allow_ind))):
                        _ensure_recorder(state, **_ind_kw(allow_ind))
                        _ensure_l2_raw_recorder(state, **_ind_kw(allow_ind))
                    else:
                        logger.warning(
                            "confirm_stop abortó: los recorders no asentaron su "
                            "stop en %.0fs — NO se re-arrancan ahora (el watchdog "
                            "del loop los re-asegura en el próximo ciclo)",
                            RECORDER_STOP_SETTLE_WAIT_S,
                        )
                return False
            # Fix B: the graceful path is deadlocked — a backend too degraded to
            # flush its recorders can never restart gracefully, so it would only
            # recycle by fully crashing after hours of degraded live data. Force
            # the recycle. CONSUME the strikes now (persist 0) so a failed forced
            # relaunch can't leave a sticky >=threshold streak that would escalate
            # a future unrelated incident on its very first abort.
            # CS-02b: Fix B RETIRADO — el recycle forzado mataba el backend
            # (taskkill) y ya no existe fallback implícito: fail-closed. El
            # streak NO se consume (queda visible para el operador) y NO se
            # registra last_forced_recycle_at porque no hubo recycle forzado.
            logger.error(
                "confirm_stop abortó %d veces seguidas — recycle FORZADO "
                "deshabilitado bajo el protocolo de parada cooperativa "
                "(fail-closed: nunca se mata un backend). Abortando el reinicio: "
                "el backend degradado queda corriendo y requiere intervención "
                "del operador.",
                streak,
            )
            _best_effort_flush_recorders(state)
            return False

    # W13: confirm_stop pudo consumir hasta ~2 min (POST + poll por recorder) —
    # refrescar el heartbeat antes de seguir con el kill/relaunch para que un
    # recycle largo no se reporte como loop-stale justo durante el incidente.
    _beat(state)

    # CS-02b: parada cooperativa fail-closed de TODO backend del proyecto —
    # ocupante del puerto (trust probe), PID rastreado y huérfanos. Ningún
    # taskkill: ante timeout, recibo ausente/inválido, proceso viejo sin
    # credenciales o dueño ambiguo, el reinicio ABORTA acá — jamás se lanza un
    # segundo escritor con un backend vivo sin parada limpia.
    stop_candidates = _collect_backend_stop_candidates(state, port_pid=trust.pid)
    rescan_pids: list[int] = []
    if trust.status == "free":
        rescan_pids, rescan_certain = _scan_rtb_backend_pids(exclude_pid=os.getpid())
        if not rescan_certain:
            logger.error(
                "Re-escaneo de procesos no concluyente con el puerto 8000 libre — "
                "no se lanza un backend; se reintenta en el próximo ciclo"
            )
            return False
    # Preserve PIDs observed before the second scan: a failed scan cannot
    # establish their exit. The stop gate revalidates identity and liveness.
    # Same for PIDs only the final re-scan found (the collect scan can fail
    # silently): positive evidence of a possible writer always joins the set.
    stop_candidates = list(dict.fromkeys([*stop_candidates, *orphan_backend_pids, *rescan_pids]))
    if stop_candidates and not _stop_backend_processes_fail_closed(
        state, stop_candidates, context="restart", port_pid=trust.pid
    ):
        return False
    if lost_listener and state.get("confirm_stop_abort_streak", 0):
        # El recibo limpio resolvió el incidente: no dejar una racha pegajosa
        # que escale el próximo incidente no relacionado.
        state["confirm_stop_abort_streak"] = 0
        _save_state(state)

    time.sleep(PORT_KILL_WAIT_S)

    # Lanzar nuevo uvicorn
    if _consume_unclean_markers():
        logger.error("Relanzando el backend tras una parada NO limpia (ver ERROR previo)")
    logger.info("Lanzando uvicorn (logs en %s)...", BACKEND_LOG_PATH.name)
    # Para el banner de sesión del backend.log: en boot inicial el contador de
    # sesión se queda como está (0 recién sellado); en un reinicio real este
    # lanzamiento SERÁ el reinicio N+1 (el increment de _record_restart_attempt
    # corre más abajo).
    proc = _start_uvicorn(
        reason="boot" if initial_startup else (reason or "restart"),
        session_restart_count=(
            state.get("session_restart_count", 0)
            + (0 if initial_startup else 1)
        ),
        state=state,  # C3: retención first-crash del burst (flag persistido abajo)
    )
    state["backend_pid"] = proc.pid
    state["backend_started_at"] = _now_iso()  # for the RSS-recycle uptime grace
    # F4: persist NOW, before the long (up to cold-start budget) blocking wait.
    # _beat()'s own load/save round-trips during that wait would otherwise keep
    # re-persisting the STALE, already-killed backend_pid — so a `status` run
    # (or the loop itself, if it crashes mid-wait) reads a dead PID while the
    # new uvicorn is actively starting.
    _save_state(state)
    logger.info("Uvicorn lanzado (PID %d)", proc.pid)
    if not initial_startup:
        if reason is None:
            _record_restart_attempt(state)
        else:
            _record_restart_attempt(state, reason=reason)

    # Esperar a que responda. EVERY restart spawns a fresh uvicorn that re-runs
    # initialize() → full klines/OI seeding (no skip-if-seeded guard), so the
    # steady-state budget already covers seeding. The cold-start budget is larger
    # ONLY for first-boot cold-cache / import overhead, NOT because steady-state
    # skips seeding — it does not (fixes F, corrected in C2).
    startup_budget = (
        BACKEND_COLD_START_WAIT_S if initial_startup else BACKEND_STARTUP_WAIT_S
    )
    if not _wait_for_backend(startup_budget, backend_pid=proc.pid):
        logger.error("Backend no respondió en %ds — reinicio fallido", startup_budget)
        # CS-02b: nada de proc.kill() — pedido cooperativo al hijo (el watcher
        # del wrapper solo corre dentro del loop de serve; un hijo colgado
        # pre-listen puede no consumirlo → timeout → fail-closed, queda
        # rastreado para el reintento cooperativo del próximo ciclo).
        stop_result = _request_cooperative_backend_stop(
            state, proc.pid, max_wait_s=COOP_STOP_TIMEOUT_S
        )
        if stop_result in ("clean", "exited"):
            state["backend_pid"] = None
        else:
            logger.error(
                "El hijo recién lanzado (PID %d) NO terminó por vía cooperativa "
                "(%s) — fail-closed: no se mata; queda rastreado para el "
                "reintento cooperativo.",
                proc.pid, stop_result,
            )
        return False

    logger.info(
        "Backend responde OK — esperando %ds para conexiones WS de Binance...",
        RECORDER_WARM_WAIT_S,
    )
    _beat(state)  # C5: refresh before the warm-wait sleep so the loop stays fresh
    time.sleep(RECORDER_WARM_WAIT_S)
    _beat(state)
    state["confirm_stop_abort_streak"] = 0  # a completed restart clears the streak
    _save_state(state)
    return True


def _check_and_update_cooldown(state: dict) -> tuple[bool, float]:
    """Verifica cooldown activo o si debemos activarlo.

    Retorna (in_cooldown, seconds_remaining).
    """
    now = time.time()

    # ¿Ya estamos en cooldown?
    if state.get("in_cooldown") and state.get("cooldown_until"):
        try:
            until_ts = datetime.fromisoformat(state["cooldown_until"]).timestamp()
            if now < until_ts:
                return True, until_ts - now
            # Cooldown expiró
            state["in_cooldown"] = False
            state["cooldown_until"] = None
            state["restart_timestamps"] = []
            logger.info("Cooldown terminado — reanudando operación normal")
            _save_state(state)
        except Exception:
            pass
        return False, 0.0

    # ¿Hay que activar cooldown?
    window_start = now - COOLDOWN_WINDOW_S
    recent = [ts for ts in state.get("restart_timestamps", []) if ts > window_start]
    state["restart_timestamps"] = recent  # limpiar timestamps viejos

    if len(recent) >= COOLDOWN_RESTARTS:
        state["in_cooldown"] = True
        state["cooldown_count"] = state.get("cooldown_count", 0) + 1
        until_dt = datetime.fromtimestamp(now + COOLDOWN_DURATION_S, tz=timezone.utc)
        state["cooldown_until"] = until_dt.isoformat(timespec="seconds")
        logger.warning(
            "ALERTA: Múltiples reinicios detectados (%d en últimos %d min). "
            "Backend inestable. Cooldown %d min.",
            len(recent),
            COOLDOWN_WINDOW_S // 60,
            COOLDOWN_DURATION_S // 60,
        )
        _save_state(state)
        return True, float(COOLDOWN_DURATION_S)

    return False, 0.0


def _log_periodic_status(state: dict, *, indeterminate_healthy: bool = False) -> None:
    """Log de estado compacto cada STATUS_LOG_INTERVAL_S segundos.

    Recorder status poll is gated behind _is_port_8000_trusted() to avoid
    querying a recorder on an untrusted sibling/clone backend.

    ``indeterminate_healthy`` (F7/B-001): el ciclo actual del loop YA confirmó
    /health/hot-path healthy con probe indeterminado — el status NO debe
    contradecirlo con "Backend no disponible" por re-sondear por su cuenta.
    Los GETs read-only se toleran y la línea declara el estado honesto.
    """
    trusted, occupant = _is_port_8000_trusted()
    if not _should_query_trusted_backend(trusted, occupant):
        indeterminate = (not trusted) and (occupant is None)
        if indeterminate and indeterminate_healthy:
            logger.info(
                "[STATUS] Backend sano (identidad de puerto 8000 indeterminada — "
                "netstat degradado)"
            )
            # seguir: los GETs read-only de abajo se toleran con el flag
        elif occupant is not None:
            logger.info(
                "[STATUS] Backend no disponible — puerto 8000 ocupado por PID %d "
                "que NO pertenece al proyecto", occupant,
            )
            return
        else:
            logger.info("[STATUS] Backend no disponible")
            return

    data = _trusted_get(
        "/recorder/depth-hf/status", timeout=10,
        **_ind_kw(indeterminate_healthy),
    )
    if data is None:
        if indeterminate_healthy:
            logger.info(
                "[STATUS] Backend sano (probe indeterminado) — status del recorder sin respuesta"
            )
        else:
            logger.info("[STATUS] Backend no disponible")
        return

    l2_data = _trusted_get(
        "/recorder/depth-l2-raw/status", timeout=10,
        **_ind_kw(indeterminate_healthy),
    )
    scheduler_data = _trusted_get(
        "/scheduler/stats", timeout=5,
        **_ind_kw(indeterminate_healthy),
    )

    running = data.get("running", False)
    if running:
        dur = data.get("current_session_duration_minutes", 0)
        h, m = int(dur // 60), int(dur % 60)
        dur_str = f"{h}h {m:02d}min" if h else f"{m}min"
        session_snaps = data.get("current_session_snapshots", 0)
    else:
        dur_str = "—"
        session_snaps = 0

    total_snaps = data.get("total_snapshots", 0)
    total_mb = data.get("total_size_mb", 0.0)
    fe_pid = state.get("frontend_pid")
    fe_alive = fe_pid and _pid_alive(fe_pid)
    scheduler_status = "N/A"
    if scheduler_data and scheduler_data.get("running"):
        scheduler_status = (
            f"avg={float(scheduler_data.get('avg_cycle_ms', 0.0)):.1f}ms "
            f"max={float(scheduler_data.get('max_cycle_ms', 0.0)):.1f}ms "
            f"cycles={int(scheduler_data.get('cycles_total', 0))}"
        )

    l2_disk_gb = l2_data.get("disk_total_gb") if l2_data is not None else None
    l2_cap_gb = (l2_data.get("config") or {}).get("max_gb") if l2_data is not None else None
    if l2_data is not None and l2_data.get("running"):
        disk_part = ""
        if l2_disk_gb is not None and l2_cap_gb:
            disk_part = f", {l2_disk_gb:.1f}/{l2_cap_gb:.0f} GB disco"
        l2_status_str = (
            f"GRABANDO ({l2_data.get('current_session_diffs', 0)} diffs, "
            f"{l2_data.get('current_session_checkpoints', 0)} ckpts{disk_part})"
        )
    elif l2_data is not None:
        l2_status_str = "DETENIDO"
    else:
        l2_status_str = "desconocido"

    logger.info(
        "[STATUS] Recorder: %s | Sesión: %s (%d snaps) | Total: %d snaps (%.1f MB) | "
        "L2RawRecorder: %s | Frontend: %s | Scheduler: %s | "
        "Reinicios: %d (histórico: %d)",
        "GRABANDO" if running else "DETENIDO",
        dur_str,
        session_snaps,
        total_snaps,
        total_mb,
        l2_status_str,
        f"PID {fe_pid}" if fe_alive else "no disponible",
        scheduler_status,
        state.get("session_restart_count", 0),
        state.get("restart_count", 0),
    )

    # Heads-up en la terminal del supervisor cuando el L2 se acerca al cap de peso:
    # la purga por peso borrará los días más viejos al cruzarlo (no es un error).
    if l2_disk_gb is not None and l2_cap_gb and l2_cap_gb > 0 and l2_disk_gb >= 0.9 * l2_cap_gb:
        logger.warning(
            "L2RawRecorder: %.1f GB en disco (%.0f%% del cap %.0f GB) — la purga por peso "
            "borrará los días más viejos al cruzar el cap",
            l2_disk_gb, 100 * l2_disk_gb / l2_cap_gb, l2_cap_gb,
        )


# ── No-response backoff helper ────────────────────────────────────────────────
def _compute_no_response_backoff(consecutive_failures: int) -> float:
    """Compute exponential backoff for consecutive no-response cycles.

    Returns the backoff duration in seconds.  Capped at
    NO_RESPONSE_BACKOFF_CEILING_S.  While the result is below the ceiling,
    the backend is considered BUSY; at the ceiling it is considered DEAD and
    a restart may be triggered.
    """
    import math
    backoff = NO_RESPONSE_BACKOFF_BASE_S * (2 ** (consecutive_failures - 1))
    return min(backoff, NO_RESPONSE_BACKOFF_CEILING_S)


# ── confirm_stop (unified flush-before-teardown) ─────────────────────────────
def confirm_stop(state: dict, max_wait_s: float = 15.0) -> bool:
    """Flush del DepthHF recorder + DepthL2Raw recorder y confirmar detenidos antes del teardown.

    Unified helper that replaces the scattered flush + wait-for-stop patterns
    in _restart_backend and _graceful_shutdown.  Gates behind port trust:
    never flushes or controls a recorder on an untrusted occupant.

    Flushes BOTH capture-or-lose-forever streams sequentially — HFRecorder
    first (unchanged), then L2RawRecorder — and only reports success if BOTH
    confirm a safe stopped state. If the HF flush fails/unsafe, the L2 flush
    is skipped entirely (short-circuit, same as before this recorder existed).

    Returns:
        True if both recorders confirmed stopped (or were not running).
        False if untrusted, unresponsive, or either recorder times out / is unsafe.
    """
    trusted, occupant = _is_port_8000_trusted()
    if not _should_query_trusted_backend(trusted, occupant):
        # F8 (B-003): distinguir indeterminate ((False, None)) de untrusted —
        # con probe indeterminado NADIE probó que un ajeno posea el puerto;
        # nuestro propio backend podría estar mid-stop. _restart_backend lee
        # este reason para decidir el settle-wait: "untrusted" lo saltea bajo
        # la premisa "un ajeno tiene el puerto", que acá sería falsa.
        if (not trusted) and occupant is None:
            logger.warning(
                "confirm_stop: probe del puerto 8000 indeterminado — no se puede "
                "confirmar la identidad del ocupante; abortando flush SIN asumir "
                "ocupante ajeno."
            )
            state["confirm_stop_last_abort"] = "indeterminate"
            return False
        if occupant is not None:
            logger.warning(
                "confirm_stop: puerto 8000 ocupado por PID %d que NO pertenece al "
                "proyecto (%s). Omitiendo flush.",
                occupant, ROOT_DIR,
            )
        state["confirm_stop_last_abort"] = "untrusted"
        return False

    if not _confirm_stop_hf_recorder(state, max_wait_s):
        return False

    if not _confirm_stop_l2_raw_recorder(state, max_wait_s):
        return False

    state["confirm_stop_last_abort"] = None
    return True


def _confirm_stop_hf_recorder(state: dict, max_wait_s: float) -> bool:
    """Flush the DepthHF recorder and confirm it has stopped before teardown.

    Body extracted from the previous single-recorder confirm_stop() — logic
    unchanged. The outer port-trust gate lives in confirm_stop(); per-call
    trust revalidation still happens naturally inside _trusted_get/_trusted_post.
    """

    def _is_safe_stopped_status(data: dict | None) -> bool:
        return _is_safe_recorder_stopped_status(data)

    # Attempt stop. F3b: the stop endpoint drains flush tasks + runs a final
    # synchronous flush — budget the POST proportionally to max_wait_s (hard
    # ceiling RECORDER_STOP_POST_TIMEOUT_CEILING_S) instead of an arbitrary 10s.
    stop_post_timeout = min(RECORDER_STOP_POST_TIMEOUT_CEILING_S, max_wait_s)
    stop_timed_out = False
    code, body = _trusted_post("/recorder/depth-hf/stop", timeout=stop_post_timeout)
    if code == 200:
        if (body or {}).get("status") != "stopped":
            logger.warning(
                "confirm_stop: stop devolvió éxito HTTP pero status inseguro=%s",
                (body or {}).get("status"),
            )
            state["confirm_stop_last_abort"] = "unsafe"
            return False
        snaps = (body or {}).get("session_snapshots", 0)
        logger.info("confirm_stop: recorder flush exitoso (%d snapshots)", snaps)
    elif code in (404, 409):
        logger.debug("confirm_stop: recorder no estaba activo")
    elif code == POST_TIMEOUT:
        # F3b: el backend está VIVO (respondió /status hace segundos) pero el
        # stop tardó más que el timeout del cliente. El stop server-side puede
        # completar igual — el poll de /status de abajo es la confirmación
        # autoritativa. NO loguear "backend no disponible": es falso.
        stop_timed_out = True
        logger.warning(
            "confirm_stop: stop del recorder excedió el timeout del cliente (%.0fs) — "
            "backend vivo pero lento; confirmando por /status",
            stop_post_timeout,
        )
    elif code == POST_SKIPPED_UNTRUSTED:
        logger.warning(
            "confirm_stop: trust gate rechazó el stop del recorder (no se envió request)"
        )
        state["confirm_stop_last_abort"] = "untrusted"
        return False
    elif code == POST_UNREACHABLE:
        logger.warning("confirm_stop: backend no disponible para flush")
        state["confirm_stop_last_abort"] = "unreachable"
        return False
    else:
        logger.warning(
            "confirm_stop: stop devolvió HTTP %d (status=%s)",
            code,
            (body or {}).get("status"),
        )
        state["confirm_stop_last_abort"] = "unsafe"
        return False

    # Poll until recorder confirms stopped or deadline expires
    deadline = time.time() + max_wait_s
    backend_pid = state.get("backend_pid")
    while time.time() < deadline:
        if backend_pid and not _pid_alive(backend_pid):
            logger.debug("confirm_stop: backend murió durante la espera")
            state["confirm_stop_last_abort"] = "unreachable"
            return False
        data = _trusted_get("/recorder/depth-hf/status", timeout=3)
        if _is_safe_stopped_status(data):
            logger.info("confirm_stop: recorder confirmó detenido")
            return True
        if data is not None and not data.get("running", True):
            logger.warning(
                "confirm_stop: recorder reporta detenido pero en estado inseguro "
                "(status=%s, writer_lock=%s, dirty_buffer=%s, pending_buffer_count=%s)",
                data.get("status"),
                data.get("writer_lock"),
                data.get("dirty_buffer"),
                data.get("pending_buffer_count"),
            )
            state["confirm_stop_last_abort"] = "unsafe"
            return False
        if data is None:
            logger.debug("confirm_stop: esperando status del recorder...")
        time.sleep(1.5)
    logger.warning(
        "confirm_stop: recorder no confirmó parada en %ds — continuando",
        int(max_wait_s),
    )
    state["confirm_stop_last_abort"] = "timeout" if stop_timed_out else "unconfirmed"
    return False


def _confirm_stop_l2_raw_recorder(state: dict, max_wait_s: float) -> bool:
    """Flush the DepthL2Raw recorder and confirm it has stopped before teardown.

    Mirrors _confirm_stop_hf_recorder(). The L2RawRecorder is manual-start /
    lazily instantiated (backend/api/routes.py), so if it was never started
    its /stop endpoint returns 503 (not-initialized). A 503 can ALSO mean a
    retriable stop_failed (final flush failed, buffer dirty) — that case is
    not treated as fatal here either, but the poll loop below confirms the
    real post-stop state via GET /status (dirty_buffer/pending counts), so
    an unsafe stop still surfaces as a failed confirm_stop.
    """
    # F3b: this stop cancels the timer, drains in-flight flush tasks and runs a
    # final SYNCHRONOUS parquet flush — on a bloated backend that exceeds the
    # old 10s cap routinely (field evidence: ~16/20 RSS-recycle aborts). Budget
    # the POST proportionally to max_wait_s (hard-capped) and, if it still
    # times out client-side, trust the /status poll below instead: the
    # server-side stop usually completes moments after the client gives up.
    stop_post_timeout = min(RECORDER_STOP_POST_TIMEOUT_CEILING_S, max_wait_s)
    stop_timed_out = False
    code, body = _trusted_post("/recorder/depth-l2-raw/stop", timeout=stop_post_timeout)
    if code == 200:
        if (body or {}).get("status") != "stopped":
            logger.warning(
                "confirm_stop: L2RawRecorder stop devolvió éxito HTTP pero status inseguro=%s",
                (body or {}).get("status"),
            )
            state["confirm_stop_last_abort"] = "unsafe"
            return False
        diffs = (body or {}).get("session_diffs", 0)
        ckpts = (body or {}).get("session_checkpoints", 0)
        logger.info(
            "confirm_stop: L2RawRecorder flush exitoso (%d diffs, %d checkpoints)", diffs, ckpts
        )
    elif code in (404, 409, 503):
        logger.debug("confirm_stop: L2RawRecorder no estaba activo/inicializado")
    elif code == POST_TIMEOUT:
        stop_timed_out = True
        logger.warning(
            "confirm_stop: stop del L2RawRecorder excedió el timeout del cliente (%.0fs) — "
            "backend vivo pero lento; confirmando por /status",
            stop_post_timeout,
        )
    elif code == POST_SKIPPED_UNTRUSTED:
        logger.warning(
            "confirm_stop: trust gate rechazó el stop del L2RawRecorder (no se envió request)"
        )
        state["confirm_stop_last_abort"] = "untrusted"
        return False
    elif code == POST_UNREACHABLE:
        logger.warning("confirm_stop: backend no disponible para flush del L2RawRecorder")
        state["confirm_stop_last_abort"] = "unreachable"
        return False
    else:
        logger.warning(
            "confirm_stop: L2RawRecorder stop devolvió HTTP %d (status=%s)",
            code,
            (body or {}).get("status"),
        )
        state["confirm_stop_last_abort"] = "unsafe"
        return False

    deadline = time.time() + max_wait_s
    backend_pid = state.get("backend_pid")
    while time.time() < deadline:
        if backend_pid and not _pid_alive(backend_pid):
            logger.debug("confirm_stop: backend murió durante la espera del L2RawRecorder")
            state["confirm_stop_last_abort"] = "unreachable"
            return False
        data = _trusted_get("/recorder/depth-l2-raw/status", timeout=3)
        if _is_safe_l2_recorder_stopped_status(data):
            logger.info("confirm_stop: L2RawRecorder confirmó detenido")
            return True
        if data is not None and not data.get("running", True):
            logger.warning(
                "confirm_stop: L2RawRecorder reporta detenido pero en estado inseguro "
                "(status=%s, writer_lock=%s, dirty_buffer=%s, pending_diff_count=%s, "
                "pending_checkpoint_count=%s)",
                data.get("status"),
                data.get("writer_lock"),
                data.get("dirty_buffer"),
                data.get("pending_diff_count"),
                data.get("pending_checkpoint_count"),
            )
            state["confirm_stop_last_abort"] = "unsafe"
            return False
        if data is None:
            logger.debug("confirm_stop: esperando status del L2RawRecorder...")
        time.sleep(1.5)
    logger.warning(
        "confirm_stop: L2RawRecorder no confirmó parada en %ds — continuando",
        int(max_wait_s),
    )
    state["confirm_stop_last_abort"] = "timeout" if stop_timed_out else "unconfirmed"
    return False


def _recorder_stop_settled(data: dict | None) -> bool:
    """True when a recorder's /status shows no server-side stop() in flight.

    Settled = still running (the stop never took effect — restarting is a
    no-op) OR stopped with the writer_lock released (the stop completed).
    NOT settled = no answer, or stopped-shaped status with the writer_lock
    still held (final flush in progress — a /start now would 500).
    """
    if data is None:
        return False
    if data.get("running"):
        return True
    return not bool(data.get("writer_lock"))


def _wait_recorders_stop_settled(
    max_wait_s: float = RECORDER_STOP_SETTLE_WAIT_S,
    *,
    allow_indeterminate_healthy: bool = False,
) -> bool:
    """F3c: poll both recorders' /status until any in-flight stop() settles.

    Used by the aborted-restart path when the abort may have left a server-side
    stop() in flight: re-POSTing /start while it still holds the writer_lock
    races it and fails with HTTP 500. Bounded by max_wait_s; returns False on
    deadline.

    W6: un recorder NUNCA inicializado esta sesión cuenta como settled — no
    hay stop() posible en vuelo. El HFRecorder responde 503 en ese caso
    (detail explícito, a diferencia del L2 que devuelve 200 + not_initialized).
    Un 503 genérico NO prueba ausencia; se exige el contrato del recorder.
    Sin distinguir la ausencia explícita de "sin respuesta", el wait quemaba el presupuesto entero
    y se salteaba el re-ensure sin motivo. W13: refresca el heartbeat en cada
    iteración — esta espera corre dentro del path de restart que bloquea el
    loop principal.
    """

    def _settled(path: str, code: int, data: dict | None) -> bool:
        if uninitialized_recorder_status(path, code, data) is not None:
            return True
        # Una etiqueta contradictoria tampoco puede caer al path de "stopped".
        if isinstance(data, dict) and data.get("status") == "not_initialized":
            return False
        return _recorder_stop_settled(data if code == 200 else None)

    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        _beat()  # W13: el loop principal está bloqueado en este wait
        hf_code, hf = _trusted_get_with_status(
            "/recorder/depth-hf/status", timeout=3,
            **_ind_kw(allow_indeterminate_healthy),
        )
        l2_code, l2 = _trusted_get_with_status(
            "/recorder/depth-l2-raw/status", timeout=3,
            **_ind_kw(allow_indeterminate_healthy),
        )
        if (_settled("/recorder/depth-hf/status", hf_code, hf)
                and _settled("/recorder/depth-l2-raw/status", l2_code, l2)):
            return True
        time.sleep(1.5)
    return False


def _is_safe_recorder_stopped_status(data: dict | None) -> bool:
    """True only when the recorder is stopped and no unsafe persistence state remains."""
    if not data or data.get("running", True):
        return False
    pending_buffer_count = data.get("pending_buffer_count", 0) or 0
    dirty_buffer = bool(data.get("dirty_buffer")) or pending_buffer_count > 0
    stop_failed = bool(data.get("stop_failed")) or data.get("status") == "stop_failed"
    writer_lock = bool(data.get("writer_lock"))
    return not (dirty_buffer or stop_failed or writer_lock)


def _is_safe_l2_recorder_stopped_status(data: dict | None) -> bool:
    """True only when the L2RawRecorder is stopped and no unsafe persistence state remains.

    Mirrors _is_safe_recorder_stopped_status() but checks the L2RawRecorder's
    two-buffer shape (pending_diff_count + pending_checkpoint_count) instead
    of the HFRecorder's single pending_buffer_count key.
    """
    if not data or data.get("running", True):
        return False
    pending_diff_count = data.get("pending_diff_count", 0) or 0
    pending_checkpoint_count = data.get("pending_checkpoint_count", 0) or 0
    dirty_buffer = (
        bool(data.get("dirty_buffer")) or (pending_diff_count + pending_checkpoint_count) > 0
    )
    stop_failed = bool(data.get("stop_failed")) or data.get("status") == "stop_failed"
    writer_lock = bool(data.get("writer_lock"))
    return not (dirty_buffer or stop_failed or writer_lock)


# ── Orphan sweep ─────────────────────────────────────────────────────────────
@contextlib.contextmanager
def _reclaim_lock(lock_path: str):
    """Lock exclusivo inter-proceso del reclaim de writer markers (C2, JD r2).

    Copia deliberada de ``backend/utils/reclaim_lock.py::reclaim_lock`` —
    este script es standalone y no puede importar ``backend.*`` (misma razón
    que ``_pid_liveness``). Ambas copias DEBEN lockear el mismo path
    (``<marker>.reclaim``) con el mismo primitivo (msvcrt.locking en Windows,
    flock en POSIX); si cambiás la semántica acá, revisá la copia compartida.

    Yields True si se adquirió; False ⇒ otro reclaim (backend o supervisor)
    está corriendo AHORA — el caller debe fail-closed (no tocar el marker).
    Adquisición no bloqueante, un solo intento. El lock file NUNCA se borra
    (unlink-vs-open race); residual es inocuo — el SO libera el lock cuando
    el holder muere.
    """
    fd: int | None = None
    acquired = False
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        acquired = True
    except OSError as exc:
        logger.warning(
            "reclaim lock %s NO adquirido (%s) — otro reclaim en curso; fail-closed",
            lock_path, exc,
        )
    try:
        yield acquired
    finally:
        if fd is not None:
            if acquired:
                try:
                    if os.name == "nt":
                        import msvcrt
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            os.close(fd)


def _locked_compare_and_unlink(marker_path: Path, probed_raw: str | None, label: str) -> int:
    """Unlink del marker SOLO si sigue byte-idéntico a lo sondeado, bajo el
    reclaim lock inter-proceso (C2, JD round 2).

    Cierra el TOCTOU del sweep: entre la lectura y la sonda (ventana de hasta
    10s de tasklist) un backend huérfano/ya corriendo pudo reclamar el marker
    stale y escribir uno FRESCO con su PID vivo — un unlink ciego lo borraría
    y habilitaría dos writers. El re-read bajo el MISMO lock que usan los
    recorders (``.writer_lock.reclaim``) garantiza que solo se borra
    exactamente lo que se sondeó muerto.

    Returns:
        1 si se borró el marker sondeado; 0 en cualquier otro caso (fail-closed).
    """
    if probed_raw is None:
        logger.error(
            "%s writer marker ilegible en la primera lectura — fail-closed, no se borra",
            label,
        )
        return 0
    with _reclaim_lock(str(marker_path) + ".reclaim") as acquired:
        if not acquired:
            logger.error(
                "%s writer marker: reclaim lock ocupado (otro reclaim en curso) — se preserva %s",
                label, marker_path,
            )
            return 0
        try:
            current_raw = marker_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return 0  # ya no está — otro reclaim lo resolvió; nada que limpiar
        except OSError:
            logger.error(
                "%s writer marker: no re-legible tras la sonda — fail-closed, se preserva %s",
                label, marker_path,
            )
            return 0
        if current_raw != probed_raw:
            logger.warning(
                "%s writer marker cambió durante la sonda (un writer nuevo lo "
                "re-adquirió) — se preserva %s",
                label, marker_path,
            )
            return 0
        try:
            marker_path.unlink()
        except OSError:
            return 0
        return 1


def _sweep_stale_depthhf_marker(state: dict) -> int:
    """Remove stale DepthHF writer marker when the holder PID is dead.

    The writer marker (.writer_lock) in depth_snapshots/ contains the PID of
    the writer that created it.  If that PID is CONFIRMED dead, the marker
    is stale and can be safely removed so a new writer can start.

    FAIL-CLOSED (C2, JD round 1): usa `_pid_liveness` (tri-estado) directo,
    NO `_pid_alive` — ese wrapper colapsa None (sonda indeterminada) en
    "muerto", y este sweep corre en CADA boot del supervisor: un glitch
    transitorio de tasklist borraría el marker de un writer posiblemente
    vivo (dos writers ⇒ parquet irrecuperable). Solo un False confirmado
    habilita el unlink; None ⇒ preservar y avisar al operador.

    C2 (JD round 2): el unlink post-sonda NO es ciego — pasa por
    `_locked_compare_and_unlink` (re-read bajo el reclaim lock inter-proceso,
    borra solo si el contenido sigue byte-idéntico a lo sondeado). Sin eso,
    un backend que reclamara el marker DURANTE la ventana de la sonda perdería
    su marker fresco.

    Returns:
        Number of stale markers cleaned (0 or 1).
    """
    depth_dir = ROOT_DIR / "data" / "btcusdt" / "depth_snapshots"
    marker_path = depth_dir / ".writer_lock"
    if not marker_path.exists():
        return 0

    raw_text: str | None = None
    metadata: dict | None = None
    pid: int | None = None
    try:
        raw_text = marker_path.read_text(encoding="utf-8")
        raw_metadata = json.loads(raw_text)
        metadata, pid = _normalize_writer_marker_metadata(raw_metadata)
        if pid is not None:
            liveness = _pid_liveness(pid)
            if liveness is False:
                logger.warning(
                    "DepthHF writer marker stale (PID %d está muerto desde %s) — limpiando",
                    pid, (metadata or {}).get("started_at", "desconocido"),
                )
                return _locked_compare_and_unlink(marker_path, raw_text, "DepthHF")
            if liveness is None:
                logger.error(
                    "DepthHF writer marker: liveness del PID holder %d INDETERMINADA "
                    "(tasklist falló/rc!=0/stdout vacío) — fail-closed: se preserva %s. "
                    "Si confirmás a mano que no hay writer vivo, usá "
                    "`python scripts/supervisor.py clear-hf-marker --force`.",
                    pid, marker_path,
                )
            return 0
        metadata = None
    except (json.JSONDecodeError, OSError, ValueError, KeyError, TypeError):
        metadata = None

    if metadata is None:
        try:
            age_s = max(0.0, time.time() - marker_path.stat().st_mtime)
        except OSError:
            age_s = WRITER_MARKER_CORRUPT_GRACE_S
        if age_s < WRITER_MARKER_CORRUPT_GRACE_S:
            logger.warning(
                "DepthHF writer marker corrupto/parcial pero fresco (%.1fs) — preservando hasta que expire la gracia",
                age_s,
            )
            return 0
        # Corrupt marker — remove it safely (compare-and-delete bajo lock,
        # C2 r2: si un writer nuevo lo reemplazó, preservar; si la primera
        # lectura falló (raw_text=None), fail-closed).
        logger.warning("DepthHF writer marker corrupto — removiendo")
        return _locked_compare_and_unlink(marker_path, raw_text, "DepthHF")
    return 0


def _sweep_stale_l2_raw_marker(state: dict) -> int:
    """Remove stale L2RawRecorder writer marker when the holder PID is dead.

    D4 escape hatch: mirror of _sweep_stale_depthhf_marker() for
    depth_l2_raw/.writer_lock. Handles the sibling-clone zombie case (a
    different checkout/process crashed without releasing the marker, or
    left a marker whose PID no longer exists) — safe by construction:
    only clears when the marker's PID is CONFIRMED dead (`_pid_liveness`
    is False — tri-estado, fail-closed C2: None/indeterminado preserva),
    or the marker is corrupt/partial AND older than
    WRITER_MARKER_CORRUPT_GRACE_S. A marker held by a live PID is NEVER
    touched. C2 (JD round 2): el unlink post-sonda pasa por
    `_locked_compare_and_unlink` — nunca es ciego (ver el sweep HF).

    Returns:
        Number of stale markers cleaned (0 or 1).
    """
    l2_dir = ROOT_DIR / "data" / "btcusdt" / "depth_l2_raw"
    marker_path = l2_dir / ".writer_lock"
    if not marker_path.exists():
        return 0

    raw_text: str | None = None
    metadata: dict | None = None
    pid: int | None = None
    try:
        raw_text = marker_path.read_text(encoding="utf-8")
        raw_metadata = json.loads(raw_text)
        metadata, pid = _normalize_writer_marker_metadata(raw_metadata)
        if pid is not None:
            liveness = _pid_liveness(pid)
            if liveness is False:
                logger.warning(
                    "L2RawRecorder writer marker stale (PID %d está muerto desde %s) — limpiando",
                    pid, (metadata or {}).get("started_at", "desconocido"),
                )
                return _locked_compare_and_unlink(marker_path, raw_text, "L2RawRecorder")
            if liveness is None:
                logger.error(
                    "L2RawRecorder writer marker: liveness del PID holder %d INDETERMINADA "
                    "(tasklist falló/rc!=0/stdout vacío) — fail-closed: se preserva %s. "
                    "Si confirmás a mano que no hay writer vivo, usá "
                    "`python scripts/supervisor.py clear-l2-marker --force`.",
                    pid, marker_path,
                )
            return 0
        metadata = None
    except (json.JSONDecodeError, OSError, ValueError, KeyError, TypeError):
        metadata = None

    if metadata is None:
        try:
            age_s = max(0.0, time.time() - marker_path.stat().st_mtime)
        except OSError:
            age_s = WRITER_MARKER_CORRUPT_GRACE_S
        if age_s < WRITER_MARKER_CORRUPT_GRACE_S:
            logger.warning(
                "L2RawRecorder writer marker corrupto/parcial pero fresco (%.1fs) — preservando hasta que expire la gracia",
                age_s,
            )
            return 0
        logger.warning("L2RawRecorder writer marker corrupto — removiendo")
        return _locked_compare_and_unlink(marker_path, raw_text, "L2RawRecorder")
    return 0


def _cmd_clear_marker(label: str, marker_path: Path, sweep_fn, force_cmd: str, force: bool) -> None:
    """Cuerpo común de los escape hatches clear-{l2,hf}-marker (C2/W3).

    Default (sin ``force``): reusa el sweep fail-closed — solo limpia si el
    PID holder está CONFIRMADO muerto; liveness indeterminada o PID vivo
    preservan el marker y se le explica al operador cómo proceder.

    ``force=True`` es el override manual DELIBERADO: borra incondicionalmente
    (avisando fuerte). Existe porque el fail-closed convirtió "corrupción
    silenciosa" en "outage sin salida" ante causas de None permanentes
    (tasklist deshabilitado, PID absurdo de un marker corrupto) y ante PID
    reuse (un PID reciclado por el SO lee "vivo" para siempre — desambiguar
    por process-start-time queda fuera de alcance; este hatch + la alarma
    son la mitigación acordada).
    """
    if not marker_path.exists():
        print(f"No hay writer marker de {label} — nada que limpiar.")
        return
    if force:
        # W2 (JD r2): sondear ANTES del borrado forzado y anunciar el
        # veredicto FUERTE — no cambia el comportamiento (borra igual, es el
        # override deliberado), pero atrapa al operador que force-clearea el
        # árbol equivocado con un writer vivo encima.
        holder_pid: int | None = None
        try:
            raw_metadata = json.loads(marker_path.read_text(encoding="utf-8"))
            _, holder_pid = _normalize_writer_marker_metadata(raw_metadata)
        except (json.JSONDecodeError, OSError, ValueError, KeyError, TypeError):
            holder_pid = None
        if holder_pid is None:
            verdict = "marker ilegible/corrupto (sin PID legible) — no se pudo sondear"
        else:
            liveness = _pid_liveness(holder_pid)
            if liveness is True:
                verdict = (
                    f"🔴 el PID holder {holder_pid} está VIVO AHORA MISMO — se borra igual "
                    "(override deliberado). Si ese proceso está grabando sobre este árbol, "
                    "esto habilita DOS writers (corrupción irrecuperable)."
                )
            elif liveness is False:
                verdict = f"PID holder {holder_pid} confirmado muerto (marker huérfano)"
            else:
                verdict = f"liveness del PID holder {holder_pid} INDETERMINADA (sonda falló)"
        print("⚠️  --force: override manual — se borra el marker SIN respetar el fail-closed.")
        print(f"    Veredicto de la sonda antes de borrar: {verdict}")
        print("    Si un writer sigue vivo sobre este árbol, esto habilita DOS writers (corrupción).")
        print("    Asegurate de haber verificado a mano que ningún proceso está grabando.")
        try:
            marker_path.unlink()
        except OSError as exc:
            print(f"No se pudo borrar el marker: {exc}")
            return
        print(f"{label} writer marker borrado por --force: {marker_path}")
        return
    cleaned = sweep_fn({})
    if cleaned:
        print(f"{label} writer marker huérfano limpiado: {marker_path}")
    else:
        print(f"{label} writer marker NO se limpió (PID holder vivo o liveness indeterminada): {marker_path}")
        print(f"Verificá a mano que no haya writer activo; si confirmás que no lo hay (ej. PID")
        print(f"reciclado por el SO, tasklist roto), forzá con: python scripts/supervisor.py {force_cmd} --force")


def cmd_clear_l2_marker(force: bool = False) -> None:
    """CLI manual: limpia el writer marker huérfano del L2RawRecorder (D4).

    Escape hatch para el caso "sibling-clone zombie": otro checkout/proceso
    dejó `data/btcusdt/depth_l2_raw/.writer_lock` en disco con un PID que ya
    no existe, y por eso `POST /recorder/depth-l2-raw/start` rechaza el
    arranque (writer_lock ocupado) aunque en verdad no hay ningún writer
    activo. Sin --force reusa `_sweep_stale_l2_raw_marker()` (fail-closed:
    NUNCA borra un marker cuyo PID sigue vivo o cuya liveness es
    indeterminada); --force borra incondicionalmente (ver _cmd_clear_marker).
    """
    _cmd_clear_marker(
        "L2RawRecorder",
        ROOT_DIR / "data" / "btcusdt" / "depth_l2_raw" / ".writer_lock",
        _sweep_stale_l2_raw_marker,
        "clear-l2-marker",
        force,
    )


def cmd_clear_hf_marker(force: bool = False) -> None:
    """CLI manual: limpia el writer marker huérfano del DepthHFRecorder (W3).

    Espejo de `cmd_clear_l2_marker` para `depth_snapshots/.writer_lock` — el
    HF no tenía escape hatch propio y el fail-closed B1 podía dejarlo sin
    grabar para siempre ante causas de None permanentes. Misma semántica:
    default fail-closed vía `_sweep_stale_depthhf_marker()`, --force borra
    incondicionalmente con aviso fuerte.
    """
    _cmd_clear_marker(
        "DepthHF",
        ROOT_DIR / "data" / "btcusdt" / "depth_snapshots" / ".writer_lock",
        _sweep_stale_depthhf_marker,
        "clear-hf-marker",
        force,
    )


# ── Supervisor loop ──────────────────────────────────────────────────────────
_stop_flag = False


def _on_stop_signal(signum: int, frame: object) -> None:
    global _stop_flag
    logger.info("Señal de stop recibida (%d) — iniciando apagado limpio...", signum)
    _stop_flag = True


def _wait_for_recorder_stopped(
    state: dict, max_wait_s: float = 30, *, allow_indeterminate_healthy: bool = False
) -> bool:
    """Polling hasta confirmar que el HFRecorder dejó de grabar o se agota el tiempo.

    Evita el sleep fijo de 5s que no garantiza que el flush completó.
    Cada poll cada 2s; si el backend no responde o da timeout, continuamos
    esperando hasta agotar el tiempo límite o detectar que el backend murió.
    """
    backend_pid = state.get("backend_pid")
    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        if backend_pid and not _pid_alive(backend_pid):
            logger.info("El proceso backend (PID %d) ya no está corriendo — omitiendo espera", backend_pid)
            return False
        data = _trusted_get(
            "/recorder/depth-hf/status", timeout=5,
            **_ind_kw(allow_indeterminate_healthy),
        )
        if _is_safe_recorder_stopped_status(data):
            logger.info("HFRecorder confirmó estado detenido")
            return True
        if data is not None and not data.get("running", True):
            logger.warning(
                "HFRecorder reporta detenido pero en estado inseguro "
                "(status=%s, writer_lock=%s, dirty_buffer=%s, pending_buffer_count=%s)",
                data.get("status"),
                data.get("writer_lock"),
                data.get("dirty_buffer"),
                data.get("pending_buffer_count"),
            )
            return False
        if data is None:
            logger.debug("Esperando respuesta de status del recorder (backend ocupado flusheando)...")
        time.sleep(2)
    logger.warning("HFRecorder no confirmó parada en %ds — continuando apagado", int(max_wait_s))
    return False


def _wait_for_l2_raw_recorder_stopped(
    state: dict, max_wait_s: float = 30, *, allow_indeterminate_healthy: bool = False
) -> bool:
    """Polling hasta confirmar que el L2RawRecorder dejó de grabar o se agota el tiempo.

    Mirror de _wait_for_recorder_stopped() para el L2RawRecorder — usado por
    cmd_stop() (CLI manual `stop`) tras el flush del HFRecorder.
    """
    backend_pid = state.get("backend_pid")
    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        if backend_pid and not _pid_alive(backend_pid):
            logger.info("El proceso backend (PID %d) ya no está corriendo — omitiendo espera", backend_pid)
            return False
        data = _trusted_get(
            "/recorder/depth-l2-raw/status", timeout=5,
            **_ind_kw(allow_indeterminate_healthy),
        )
        if _is_safe_l2_recorder_stopped_status(data):
            logger.info("L2RawRecorder confirmó estado detenido")
            return True
        if data is not None and not data.get("running", True):
            logger.warning(
                "L2RawRecorder reporta detenido pero en estado inseguro "
                "(status=%s, writer_lock=%s, dirty_buffer=%s, pending_diff_count=%s, "
                "pending_checkpoint_count=%s)",
                data.get("status"),
                data.get("writer_lock"),
                data.get("dirty_buffer"),
                data.get("pending_diff_count"),
                data.get("pending_checkpoint_count"),
            )
            return False
        if data is None:
            logger.debug("Esperando respuesta de status del L2RawRecorder (backend ocupado flusheando)...")
        time.sleep(2)
    logger.warning("L2RawRecorder no confirmó parada en %ds — continuando apagado", int(max_wait_s))
    return False


def _graceful_shutdown(state: dict) -> bool:
    """Flush del recorder → parada cooperativa del backend → kill frontend.

    CS-02b: el backend se detiene PRIMERO y SOLO por vía cooperativa (con
    recibo limpio); si falla, el teardown aborta sin tocar frontend/supervisor.
    Uses confirm_stop() unified helper: gates behind port trust,
    flushes the DepthHF recorder, and polls until confirmed stopped.
    """
    if not confirm_stop(state, max_wait_s=30.0):
        logger.error(
            "confirm_stop no confirmó un estado seguro del recorder — abortando teardown destructivo para evitar pérdida del buffer DepthHF"
        )
        return False

    # CS-02b: backend PRIMERO y SOLO por vía cooperativa — el frontend nunca
    # se detiene antes de un backend vivo sin parada limpia. Si la parada
    # cooperativa falla (timeout/recibo ausente/proceso viejo), el teardown se
    # aborta SIN tocar frontend ni supervisor: el stack sigue arriba y el
    # watchdog puede seguir actuando.
    # Tri-estado (fix C1/B2): la decisión vive en
    # ``_resolve_tracked_backend_for_stop`` para que teardown y ``cmd_stop`` no
    # diverjan. Solo un False CONFIRMADO trata al backend como muerto; una
    # sonda indeterminada es un POSIBLE writer vivo (fail-closed, la referencia
    # se preserva).
    tracked_outcome, backend_pid = _resolve_tracked_backend_for_stop(state)
    if tracked_outcome == "proceed":
        if not _stop_backend_processes_fail_closed(
            state, [backend_pid], context="teardown"
        ):
            logger.error(
                "Backend (PID %d) sigue vivo sin parada cooperativa limpia — "
                "abortando teardown destructivo: el frontend NO se detiene y "
                "el estado del supervisor se preserva.",
                backend_pid,
            )
            return False
    elif tracked_outcome == "foreign":
        logger.warning(
            "PID rastreado %d sigue vivo pero NO pertenece a este proyecto "
            "(posible reutilización de PID o estado obsoleto). Limpiando referencia sin matar.",
            backend_pid,
        )
    elif tracked_outcome == "uncertain":
        # Identidad INDETERMINADA (sonda WMI degradada) + PID posiblemente
        # vivo: nada está probado. Fail-closed — NO se limpia la referencia
        # de un posible writer vivo, NO se envía pedido de parada (el
        # revalidador tampoco puede probar identidad) y NO se continúa el
        # teardown destructivo.
        logger.error(
            "Identidad del PID rastreado %d INDETERMINADA (sonda WMI "
            "degradada) y el PID posiblemente sigue vivo — fail-closed: "
            "abortando teardown destructivo, la referencia se preserva "
            "(posible writer vivo). Reintentar cuando la sonda se recupere.",
            backend_pid,
        )
        return False
    # B1: gate final TRI-STATE. El viejo wrapper ``_get_pid_from_port``
    # colapsaba un probe indeterminado (incl. TCP conectado + netstat fallido)
    # en None="libre" y dejaba proseguir el teardown destructivo sobre un
    # posible backend vivo. Free confirmado y ocupado confirmado se manejan
    # como antes; indeterminado aborta fail-closed.
    port_probe = _probe_port(8000)
    if port_probe.state == "indeterminate":
        logger.error(
            "Puerto 8000: probe final INDETERMINADO tras el apagado del backend "
            "— abortando teardown destructivo: el frontend NO se detiene y el "
            "estado del supervisor se preserva. Reintentar cuando la sonda del "
            "puerto se recupere."
        )
        return False
    if port_probe.state == "occupied":
        # CS-02b hardening (F3): ocupado tras el apagado del backend → abortar
        # ANTES del teardown destructivo: el frontend NO se toca y el estado
        # del supervisor se preserva (el watchdog sigue actuando; un teardown
        # abortado deja el stack arriba a propósito). El exit limpio del
        # backend ya fue probado por el recibo cooperativo: un ocupante
        # residual solo puede ser un proceso ajeno a este apagado.
        logger.error(
            "Puerto 8000 sigue ocupado por PID %s tras el apagado del backend "
            "— abortando teardown destructivo: el frontend NO se detiene y el "
            "estado del supervisor se preserva. Intervención del operador "
            "requerida (identificar/liberar el ocupante del puerto).",
            port_probe.pid,
        )
        return False

    # CS-02b hardening (F3): huérfanos del proyecto ANTES del teardown global —
    # un huérfano inparable aborta todo el teardown (fail-closed).
    remaining_orphans = _sweep_orphan_backends_cooperative(
        state, listening_pid=None, tracked_pid=backend_pid
    )
    if remaining_orphans:
        logger.error(
            "Backend(s) huérfano(s) %s sin parada cooperativa limpia "
            "— abortando teardown destructivo: el frontend NO se detiene y el "
            "estado del supervisor se preserva. Intervención del operador requerida.",
            remaining_orphans,
        )
        return False

    # Kill frontend
    fe_pid = state.get("frontend_pid")
    supervisor_pid = state.get("supervisor_pid")
    if fe_pid and _pid_alive(fe_pid):
        if _is_pid_trusted_frontend(fe_pid, supervisor_pid=supervisor_pid):
            _kill_pid(fe_pid, tree=True)
            logger.info("Frontend (PID %d) terminado", fe_pid)
        else:
            logger.warning(
                "PID frontend rastreado %d sigue vivo pero NO pertenece a este supervisor/proyecto "
                "(posible reutilización de PID o estado obsoleto). Limpiando referencia sin matar.",
                fe_pid,
            )
    listening_fe_pid = _get_pid_from_port(5173)
    if listening_fe_pid and fe_pid and listening_fe_pid == fe_pid:
        logger.warning(
            "Puerto 5173 sigue ocupado por el PID frontend rastreado %d tras shutdown — no se mata por puerto sin revalidación adicional.",
            listening_fe_pid,
        )
    elif listening_fe_pid:
        logger.warning(
            "Puerto 5173 sigue ocupado por PID %d no rastreado por este supervisor — omitiendo kill.",
            listening_fe_pid,
        )

    # CS-02b: el bloque de kill del backend (taskkill + _safe_kill_port_8000)
    # fue retirado — la parada cooperativa de arriba es la única vía. Solo
    # queda el aviso si el puerto sigue ocupado.

    state["backend_pid"] = None
    state["frontend_pid"] = None
    state["in_cooldown"] = False
    state["cooldown_until"] = None
    # C5: mismo bookkeeping de clean-shutdown que cmd_stop — un Ctrl+C/SIGTERM
    # deliberado NO debe dejar supervisor_pid/heartbeat vivos en el estado
    # (el watchdog lo relanzaría a los ≤3 min y el próximo boot manual
    # dispararía un falso "POSIBLE SUSPENSIÓN"). El marker C1 mantiene el
    # stack abajo hasta un start real. Nota: un crash/kill que NO corre este
    # teardown deja el estado sucio A PROPÓSITO — eso SÍ es un gap real y el
    # watchdog SÍ debe relanzar. (El early-return de confirm_stop de arriba
    # tampoco llega acá: teardown abortado = stack aún arriba = el watchdog
    # debe poder seguir supervisando.)
    state["supervisor_pid"] = None
    state["supervisor_identity_pid"] = None
    state["supervisor_identity_created"] = None
    state["supervisor_heartbeat_at"] = None
    state["supervisor_heartbeat_pid"] = None
    state["supervisor_intentionally_stopped"] = True
    state["stopped_at"] = _now_iso()
    _save_state(state)

    # Cerrar file handles de logs de procesos hijos
    for handle in (_backend_log_handle, _frontend_log_handle):
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass
    return True


def _get_process_rss_mb(pid: int) -> float | None:
    """Return the process resident set size in MB via PowerShell Get-Process, or
    None if it can't be read.

    Emits the RAW int64 byte count and divides in Python — NOT PowerShell's
    ``[math]::Round(.../1MB,1)``, whose output uses the system culture's decimal
    separator (a comma-decimal locale like es-* yields ``"2600,5"`` and breaks
    float(), silently disabling the whole safety net on the owner's machine).
    Read-only; logs at DEBUG on failure; never raises."""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"$p = Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue; "
             "if ($p) {$p.WorkingSet64}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        out = (r.stdout or "").strip()
        if not out:
            logger.debug("RSS: Get-Process sin datos para PID %s (rc=%s)", pid, r.returncode)
            return None
        return int(out) / (1024 * 1024)  # int64 bytes → MB, locale-independent
    except Exception as e:  # noqa: BLE001 — a metrics read must never break the loop
        logger.debug("RSS: no se pudo leer el RSS del PID %s: %s", pid, e)
        return None


def _maybe_rss_recycle(state: dict) -> bool:
    """Attempt cooperative recycling under high RSS (defense in depth).

    Returns True after a completed recycle; the caller should then continue.
    No-op when disabled, below uptime grace, or RSS cannot be measured. Runs
    only in the HEALTHY branch; restart still requires stop confirmation.
    High RSS alone does not establish an ongoing retained-object leak.
    """
    if BACKEND_RSS_RECYCLE_MB <= 0:
        return False
    backend_pid = state.get("backend_pid")
    if (not backend_pid or not _pid_alive(backend_pid)
            or not _is_pid_trusted_backend(backend_pid)):
        return False  # only ever recycle a live, project-owned backend
    # Uptime grace — FAIL-SAFE: an unknown/unparsable start time means we cannot
    # prove the backend is old enough, so we do NOT recycle (never cycle blindly).
    started_at = state.get("backend_started_at")
    if not started_at:
        return False
    try:
        age_s = time.time() - datetime.fromisoformat(started_at).timestamp()
    except (ValueError, TypeError):
        return False
    if age_s < BACKEND_RSS_RECYCLE_MIN_UPTIME_S:
        return False
    rss_mb = _get_process_rss_mb(backend_pid)
    if rss_mb is None or rss_mb < BACKEND_RSS_RECYCLE_MB:
        return False

    logger.warning(
        "Backend RSS %.0fMB ≥ umbral %dMB — reciclando proactivamente (red de "
        "seguridad anti-leak; restart graceful mientras el backend aún responde)",
        rss_mb, BACKEND_RSS_RECYCLE_MB,
    )
    state["last_restart_reason"] = "rss_recycle"
    _save_state(state)
    if _restart_backend(state, reason="rss_recycle"):
        # Record only on SUCCESS. rss_recycle_count is the operator's leak signal:
        # a rising count = the underlying leak is still there (see `status`).
        state["last_rss_recycle_at"] = _now_iso()
        state["rss_recycle_count"] = state.get("rss_recycle_count", 0) + 1
        _save_state(state)
        logger.info(
            "Backend reciclado por RSS exitosamente (reinicio #%d de esta sesión, "
            "histórico #%d, recycle RSS #%d, RSS previo %.0fMB)",
            state.get("session_restart_count", 0), state.get("restart_count", 0),
            state["rss_recycle_count"], rss_mb,
        )
        _ensure_recorder(state)
        _ensure_l2_raw_recorder(state)
    else:
        logger.error(
            "Recycle por RSS: reinicio fallido — se reintentará en el siguiente ciclo"
        )
        _save_state(state)
    return True


def _stamp_session_boot(state: dict) -> None:
    """Sella el estado en el arranque de un proceso supervisor NUEVO.

    Es el ÚNICO boundary de sesión: acá (y solo acá) se resetean los campos
    session-scoped. Cargar el estado (_load_state) nunca los resetea.
    Muta ``state`` in-place y lo persiste.
    """
    state["launch_nonce"] = os.environ.pop("RTB_SUPERVISOR_LAUNCH_NONCE", None)
    state["supervisor_pid"] = os.getpid()
    state["supervisor_identity_pid"] = os.getpid()
    state["supervisor_identity_created"] = _process_creation_token(_get_process_info(os.getpid()))
    state["started_at"] = _now_iso()
    # Positive ownership proof (fixes E): stamp the heartbeat at loop init so
    # `stop`/`status` can identify THIS loop even when the WMI cmdline check is
    # unavailable. Refreshed once per iteration of the loop.
    state["supervisor_heartbeat_pid"] = os.getpid()
    state["supervisor_heartbeat_at"] = _now_iso()
    # C1: un start REAL significa que el operador lo quiere corriendo — el
    # boot SIEMPRE limpia el marker de stop intencional (si no, el watchdog
    # nunca volvería a supervisar tras un stop+start manual).
    state["supervisor_intentionally_stopped"] = False
    state["stopped_at"] = None
    # Session-scoped: never carry a confirm_stop abort streak across supervisor
    # boots (else one transient abort post-boot could jump straight to a forced
    # recycle without 3 real consecutive aborts of the CURRENT backend).
    state["confirm_stop_abort_streak"] = 0
    # Session-scoped (H2): el contador de reinicios de ESTA sesión arranca en 0
    # en cada boot del supervisor. restart_count (histórico) NO se toca.
    state["session_restart_count"] = 0
    _save_state(state)

    # Banner de boot (H3): literal fijo "NUEVA SESIÓN DEL SUPERVISOR" = ancla
    # grep-able del boundary de sesión en supervisor.log.
    logger.info("=" * 52)
    logger.info(
        "RTB-Flow Supervisor — NUEVA SESIÓN DEL SUPERVISOR %s PID %d",
        _now_iso(), os.getpid(),
    )
    logger.info("Directorio raíz: %s", ROOT_DIR)
    # C2 (JD round 1): nombrar SIEMPRE los paths resueltos de logs/estado en el
    # boot — un override accidental tiene que ser visible en el log que lee el
    # operador, no solo deducible.
    logger.info("Logs: %s · Estado: %s", LOGS_DIR, STATE_PATH)
    logger.info("=" * 52)
    if os.environ.get("RTB_SUPERVISOR_LOGS_DIR"):
        logger.warning(
            "RTB_SUPERVISOR_LOGS_DIR está seteada — LOGS_DIR/STATE_PATH "
            "redirigidos a %s. Este override es SOLO para tests/herramientas: "
            "un supervisor de PRODUCCIÓN con esta var parte logs+estado en dos "
            "(split-brain) — `stop`/`status` desde una shell normal leen el "
            "estado default, no pueden probar pertenencia, y un segundo `start` "
            "puede armar un segundo supervisor peleando por el puerto 8000 y "
            "los writer markers. Si esto es producción, apagá y relanzá SIN la "
            "var.",
            LOGS_DIR,
        )


_SPLIT_ENV_NAMES = ("RTB_DB_PATH", "RTB_DATA_RESEARCH_INPUTS", "RTB_DATA_AI_INPUTS", "RTB_DATA_ALLOWED_NETWORKS")


def _record_split_environment(state: dict, split: bool) -> None:
    if split:
        saved = {name: os.environ[name] for name in _SPLIT_ENV_NAMES if name in os.environ}
        saved[SPLIT_L2_CAP_ENV] = split_l2_cap(os.environ.get(SPLIT_L2_CAP_ENV))
        state["split_environment"] = saved
    else:
        state.pop("split_environment", None)


def _run_supervisor_loop(split: bool | None = None) -> None:
    """Bucle principal: health check cada 30s, reinicio automático, cooldown."""
    global _stop_flag

    signal.signal(signal.SIGINT, _on_stop_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_stop_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _on_stop_signal)

    state = _load_state()
    if split is not None:
        state["split_mode"] = split
        _record_split_environment(state, split)
    # H1/W7: detectar el gap ANTES de sellar un heartbeat nuevo — la secuencia
    # detect→stamp→report vive en _boot_detect_and_stamp (helper testeado; el
    # orden es el invariante crítico: sellar primero mataría la detección).
    _boot_detect_and_stamp(state, datetime.now(timezone.utc))

    last_status_log_ts = time.time()

    # ── Verificación / arranque inicial ──
    logger.info("Verificando estado inicial del backend...")

    # Clean stale DepthHF writer markers before anything else.
    # A crashed backend from a previous session leaves a .writer_lock that
    # blocks the recorder on the next start.  The orphan sweep resolves this.
    stale_swept = _sweep_stale_depthhf_marker(state)
    if stale_swept:
        logger.info("DepthHF writer marker(s) huérfanos limpiados al arranque: %d", stale_swept)

    # Antes que nada: cazar uvicorn huérfanos. Si hay backends ya corriendo
    # de sesiones previas no rastreadas (o un manual `python -m uvicorn`),
    # los matamos para evitar el "doble backend" que corrompe la DB.
    #
    # SECOND netstat tri-state hazard: si la sonda del puerto 8000 es
    # indeterminada, NO podemos saber cuál PID (si alguno) está en LISTENING
    # ahí — `listening_pid=None` haría que un backend sano y ya rastreado se
    # clasifique como "huérfano" y se mate. Mismo colapso que el bug de
    # restart inmediato, pero del lado del kill: se salta el sweep ENTERO
    # para esta pasada en vez de arriesgar un kill de un proceso legítimo.
    startup_probe = _probe_port(8000)
    if startup_probe.state == "indeterminate":
        logger.warning(
            "Puerto 8000: probe indeterminado al arranque (%s) — salteando el barrido de "
            "huérfanos esta pasada (nunca se clasifica un PID posiblemente-en-uso como huérfano)",
            startup_probe.reason,
        )
        # F5 (A-002): el skip NO puede dejar un huérfano real (doble-writer)
        # vivo indefinidamente — marcar el barrido como pendiente; el loop
        # principal lo completa apenas el probe se resuelva (nunca en
        # indeterminate). El reintento acotado es el propio ciclo de 30s.
        state["startup_orphan_sweep_pending"] = True
        _save_state(state)
        listening_pid = None
    else:
        listening_pid = startup_probe.pid
        all_backend_pids = _find_rtb_backend_pids(exclude_pid=os.getpid())
        orphans = [pid for pid in all_backend_pids if pid != listening_pid]
        if orphans:
            logger.warning(
                "Detectados %d backend(s) uvicorn huérfanos al arranque: %s — "
                "parada cooperativa (CS-02b: nunca taskkill)",
                len(orphans), orphans,
            )
            # CS-02b: parada cooperativa, fail-closed. Los que no terminen
            # limpio quedan en remaining: no se matan, el barrido queda
            # pendiente y el operador debe intervenir. El relanzamiento de un
            # segundo escritor queda bloqueado por los candidatos del propio
            # _restart_backend (los huérfanos vivos abortan el reinicio).
            remaining_orphans = _sweep_orphan_backends_cooperative(
                state, listening_pid
            )
            time.sleep(PORT_KILL_WAIT_S)
            # Tras la parada, re-verificar el estado del backend válido
            listening_pid = _get_pid_from_port(8000)
            if remaining_orphans:
                state["startup_orphan_sweep_pending"] = True
                _save_state(state)
                logger.error(
                    "Backend(s) huérfano(s) %s sin parada cooperativa "
                    "— fail-closed: no se matan; el barrido pendiente se conserva "
                    "y se reintentará en el próximo ciclo",
                    remaining_orphans,
                )

    backend_trust, data = _get_hot_path_if_trusted()
    if data is not None and data.get("healthy", False):
        if backend_trust.status == "trusted" and listening_pid:
                state["backend_pid"] = listening_pid
                # Adoption time as the uptime baseline for the RSS-recycle grace:
                # we don't know when this pre-existing backend actually started, so
                # give it a fresh grace window (conservative — never less grace).
                state["backend_started_at"] = _now_iso()
                # Backend adoptado (NO lanzado por este supervisor): un token
                # de una sesión previa no prueba NADA sobre este proceso —
                # limpiarlo. Consecuencia honesta: durante un blackout de
                # netstat los POSTs mutantes quedan bloqueados hasta el
                # próximo lanzamiento propio (fail-closed, acotado).
                state["backend_instance_token"] = None
                _save_state(state)
                logger.info("Backend ya corriendo (PID %d) — no se necesita reinicio", listening_pid)
                _ensure_recorder(state)
                _ensure_l2_raw_recorder(state)
        elif backend_trust.status == "untrusted":
            logger.warning(
                "PID %d en puerto 8000 responde /health/hot-path pero NO pertenece a este "
                "proyecto (%s). NO se va a adoptar ni gestionar. "
                "Si es un backend de otro proyecto, ignorá esta advertencia.",
                backend_trust.pid if backend_trust.pid is not None else -1,
                ROOT_DIR,
            )
            logger.error(
                "Startup blocked: reason=untrusted_occupant pid=%d responded healthy on port 8000 — omitiendo adopción/control y esperando operador.",
                backend_trust.pid if backend_trust.pid is not None else -1,
            )
            # Do NOT call _ensure_recorder() against an untrusted listener
        else:
            logger.info("Backend ya corriendo (sin PID rastreado) — no se necesita reinicio")
            _ensure_recorder(state)
            _ensure_l2_raw_recorder(state)
    elif data is not None:
        # Trust gate: skip restart if the degraded backend on port 8000 is not
        # project-owned (e.g. sibling clone or manual launch without --app-dir).
        if backend_trust.status == "untrusted":
            logger.warning(
                "PID %d en puerto 8000 responde /health/hot-path (degradado) pero "
                "NO pertenece a este proyecto (%s). Omitiendo reinicio.",
                backend_trust.pid if backend_trust.pid is not None else -1,
                ROOT_DIR,
            )
            logger.error(
                "Startup blocked: reason=untrusted_occupant pid=%d responded degraded on port 8000 — omitiendo reinicio y esperando operador.",
                backend_trust.pid if backend_trust.pid is not None else -1,
            )
        else:
            issues = data.get("issues") or ["sin detalles"]
            if backend_trust.status == "indeterminate":
                logger.warning(
                    "Puerto 8000: probe indeterminado con hot-path degradado al arranque (%s) — "
                    "omitiendo reinicio esta pasada, el loop principal lo maneja vía backoff",
                    "; ".join(issues),
                )
            else:
                logger.warning(
                    "Backend responde pero hot path está degradado al inicio — reiniciando (%s)",
                    "; ".join(issues),
                )
                state["last_restart_reason"] = "degraded"
                _save_state(state)
                if _restart_backend(state, reason="degraded"):
                    state["last_restart"] = _now_iso()
                    _save_state(state)
                    _ensure_recorder(state)
                    _ensure_l2_raw_recorder(state)
                else:
                    logger.error(
                        "No se pudo reiniciar el backend degradado en el arranque — se reintentará en el próximo ciclo"
                    )
    else:
        if backend_trust.status == "untrusted":
            logger.error(
                "Startup blocked: reason=untrusted_occupant pid=%d holds port 8000 without a health response — omitiendo arranque/reinicio y esperando operador.",
                backend_trust.pid if backend_trust.pid is not None else -1,
            )
        elif backend_trust.status == "indeterminate":
            # SECOND netstat tri-state hazard (start branch): a single
            # indeterminate probe at startup must not blind-start a second
            # uvicorn on top of a possibly-healthy one. Retry the probe a
            # few times before deciding.
            resolved_trust = backend_trust
            resolved_data = data
            for attempt in range(1, 4):
                logger.warning(
                    "Puerto 8000: probe indeterminado al arranque (intento %d/3, %s) — "
                    "reintentando antes de decidir arrancar",
                    attempt, resolved_trust.reason,
                )
                time.sleep(2)
                resolved_trust, resolved_data = _get_hot_path_if_trusted()
                if resolved_trust.status != "indeterminate":
                    break
            if resolved_trust.status == "indeterminate" and resolved_data is not None and resolved_data.get("healthy", False):
                logger.warning(
                    "Puerto 8000 sigue indeterminado tras reintentos pero /health/hot-path respondió "
                    "healthy — NO se arranca un segundo uvicorn; esperando que el probe se resuelva."
                )
            elif resolved_trust.status == "indeterminate":
                logger.warning(
                    "Puerto 8000 sigue indeterminado tras reintentos y sin respuesta healthy — "
                    "arrancando backend (mismo criterio que 'no disponible')"
                )
                if _restart_backend(state, initial_startup=True):
                    state["last_restart"] = _now_iso()
                    _save_state(state)
                    _ensure_recorder(state)
                    _ensure_l2_raw_recorder(state)
                else:
                    logger.error("No se pudo iniciar el backend en el arranque — se reintentará en el próximo ciclo")
            else:
                # The probe resolved during the retry loop — re-evaluate is
                # out of scope for this startup pass; the main loop's next
                # cycle will pick up the now-determinate state cleanly.
                logger.info(
                    "Puerto 8000: probe resuelto tras reintento (%s) — se deja al próximo ciclo del loop principal",
                    resolved_trust.status,
                )
        else:
            logger.info("Backend no disponible — arrancando...")
            # El arranque inicial NO cuenta como restart para el cooldown:
            # el cooldown mide inestabilidad del backend, no el arranque del supervisor.
            if _restart_backend(state, initial_startup=True):
                state["last_restart"] = _now_iso()
                _save_state(state)
                _ensure_recorder(state)
                _ensure_l2_raw_recorder(state)
            else:
                logger.error("No se pudo iniciar el backend en el arranque — se reintentará en el próximo ciclo")

    # Arrancar frontend una sola vez (después del backend)
    _ensure_frontend(state)
    _save_state(state)

    # ── Bucle principal ──
    while True:
        if _stop_flag:
            logger.info("Iniciando apagado limpio...")
            state = _load_state()
            if split is not None:
                # The requested mode is authoritative even if a state write was skipped.
                state["split_mode"] = split
            if _graceful_shutdown(state):
                logger.info("Supervisor detenido.")
                return
            # El pedido falló: no abandonar un stack vivo sin supervisión.
            # Los helpers de recorder conservan sus gates de confianza.
            _stop_flag = False
            logger.error("Apagado rechazado — se reanuda la supervisión.")
            _ensure_recorder(state)
            _ensure_l2_raw_recorder(state)

        # Paradas NO limpias que el backend dejó registradas al morir (aunque el
        # supervisor ya no estuviera esperando): ERROR una vez + ack.
        _consume_unclean_markers()

        # Dormir en fragmentos de 1s para responder rápido a Ctrl+C
        for _ in range(HEALTH_INTERVAL_S):
            if _stop_flag:
                break
            time.sleep(1)

        if _stop_flag:
            continue

        state = _load_state()
        if split is not None:
            # The requested mode is authoritative even if a state write was skipped.
            state["split_mode"] = split

        # Refresh the ownership heartbeat every cycle, BEFORE any `continue`
        # (fixes E). The cooldown branch below `continue`s early — the heartbeat
        # must still be written on those cycles, otherwise a supervisor in
        # cooldown looks dead and `stop` could not prove ownership of it.
        # C4: el mismo helper detecta ANTES de re-sellar si el loop estuvo
        # CONGELADO (suspensión de Windows sin kill — el boot-check jamás
        # correría porque no hubo boot) y dispara el warning POSIBLE SUSPENSIÓN.
        _beat_and_detect_loop_gap(state, datetime.now(timezone.utc))

        # Verificar / activar cooldown
        in_cooldown, remaining = _check_and_update_cooldown(state)
        if in_cooldown:
            logger.info("En cooldown — %d min restantes", int(remaining // 60))
            continue

        # Health check — usa /health/hot-path (200 = backend OK, cualquier otro = caído)
        backend_trust, data = _get_hot_path_if_trusted()
        now = time.time()

        # ── Chronic-probe-failure telemetry ──────────────────────────────
        # Track consecutive indeterminate port-8000 probes independently of
        # the lifecycle branches below — an operator needs to know netstat is
        # chronically failing even on cycles where a healthy-response skip
        # keeps everything else quiet.
        if backend_trust.status == "indeterminate":
            streak = state.get("port_probe_indeterminate_streak", 0) + 1
            state["port_probe_indeterminate_streak"] = streak
            _save_state(state)
            # F6a (A-003): durante el streak, forzar periódicamente un intento
            # DIRECTO de identidad via netstat (bypass del probe compuesto).
            # Cubre el modo "TCP falla" donde el probe normal ni corre netstat:
            # apenas netstat se recupere, la identidad del ocupante se resuelve
            # y un ajeno respondiendo 200 en el 8000 deja de pasar inadvertido.
            if streak % 10 == 0:
                try:
                    identity_pid = _netstat_pid_for_port(8000)
                except Exception:
                    identity_pid = None
                if identity_pid is not None:
                    if _is_pid_trusted_backend(identity_pid):
                        logger.info(
                            "Puerto 8000: netstat recuperó identidad durante el streak "
                            "indeterminado — PID %d es de este proyecto",
                            identity_pid,
                        )
                    else:
                        logger.error(
                            "Puerto 8000: netstat recuperó identidad durante el streak "
                            "indeterminado y el PID %d NO pertenece al proyecto — un "
                            "proceso ajeno puede estar respondiendo healthy en el 8000. "
                            "Intervención del operador requerida.",
                            identity_pid,
                        )
            if streak % 20 == 0:
                # F6b (R4-002): texto honesto — tras F3, el monitoreo de los
                # recorders SIGUE corriendo (GETs read-only tolerados); lo que
                # está suspendido es el lifecycle destructivo del backend.
                logger.error(
                    "Puerto 8000: %d ciclos consecutivos (~%d min) con probe indeterminado — "
                    "netstat parece estar fallando crónicamente. Suspendido: lifecycle "
                    "destructivo del backend (restart/RSS-recycle/degraded-strikes). "
                    "Sigue corriendo: health check y monitoreo de recorders (read-only). "
                    "La identidad del ocupante del 8000 es INDEMOSTRABLE hasta que netstat "
                    "se recupere.",
                    streak, streak * HEALTH_INTERVAL_S // 60,
                )
        elif state.get("port_probe_indeterminate_streak", 0) != 0:
            state["port_probe_indeterminate_streak"] = 0
            _save_state(state)

        # ── F5 (A-002): barrido de huérfanos diferido del arranque ────────
        # Si el sweep inicial se salteó por probe indeterminado, re-intentarlo
        # apenas el probe se resuelva (occupied o free) — un huérfano real
        # (doble-writer) no puede quedar vivo indefinidamente. Se excluye el
        # listener actual Y el backend rastreado (pudo arrancarse DESPUÉS del
        # skip inicial y aún no estar en LISTENING). Nunca se barre en
        # indeterminate (mismo principio: no matar sin identidad probada).
        if (
            state.get("startup_orphan_sweep_pending")
            and backend_trust.status != "indeterminate"
        ):
            listening_pid = backend_trust.pid  # None si el puerto está libre
            tracked_pid = state.get("backend_pid")
            deferred_orphans = [
                pid
                for pid in _find_rtb_backend_pids(exclude_pid=os.getpid())
                if pid != listening_pid and pid != tracked_pid
            ]
            if deferred_orphans:
                logger.warning(
                    "Probe del puerto 8000 resuelto (%s) — completando el barrido de "
                    "huérfanos diferido del arranque: %s",
                    backend_trust.status, deferred_orphans,
                )
                # CS-02b: parada cooperativa, fail-closed. Si algún huérfano
                # no termina limpio NO se mata: el flag pendiente se conserva
                # para reintentar en el próximo ciclo y avisar al operador.
                remaining_orphans = _sweep_orphan_backends_cooperative(
                    state, listening_pid, tracked_pid=tracked_pid
                )
                if remaining_orphans:
                    logger.error(
                        "Backend(s) huérfano(s) %s sin parada "
                        "cooperativa — fail-closed: no se matan; el barrido "
                        "pendiente se conserva para reintentar",
                        remaining_orphans,
                    )
                    state["startup_orphan_sweep_pending"] = True
                    _save_state(state)
            if not deferred_orphans or not remaining_orphans:
                state["startup_orphan_sweep_pending"] = False
                _save_state(state)

        # ── Indeterminate port-8000 probe: NEVER treat as "free" ─────────
        # The 16:59/20:00/01:04 UTC false-restart bug was exactly this
        # collapse (indeterminate → "free" → immediate destructive restart
        # of a backend that was answering HTTP 200). A read-only health GET
        # is still allowed through the trust gate (see
        # `_get_hot_path_if_trusted`) — that is the ONLY signal that can
        # rescue a genuinely healthy backend from a netstat blackout.
        if backend_trust.status == "indeterminate":
            if data is not None and data.get("healthy", False):
                state["backend_no_response_count"] = 0
                _save_state(state)
                # F10 (R4-003): WARNING solo en la PRIMERA ocurrencia del
                # streak y luego cada 10 ciclos (el ERROR de escalación cada
                # 20 sigue aparte) — sin esto, un blackout largo entierra el
                # ERROR periódico bajo cientos de WARNINGs idénticos.
                streak_now = state.get("port_probe_indeterminate_streak", 0)
                skip_msg = (
                    "Puerto 8000 en estado indeterminado (probe falló) pero /health/hot-path "
                    "respondió healthy — omitiendo lifecycle destructivo este ciclo "
                    "(el monitoreo de recorders sigue corriendo)"
                )
                if streak_now <= 1 or streak_now % 10 == 0:
                    logger.warning(skip_msg)
                else:
                    logger.debug(skip_msg)
                # Deliberately NOT sealing backend_last_healthy_at here: probe
                # identity is unproven, so this poll cannot anchor the
                # "healthy session" recency window used elsewhere.
                # F3 (R4-001): el backend respondió healthy 200 — sus endpoints
                # de recorder son alcanzables read-only. El watchdog de los
                # recorders NO se pausa; solo el lifecycle destructivo.
                _monitor_recorders(state, allow_indeterminate_healthy=True)
                if now - last_status_log_ts >= STATUS_LOG_INTERVAL_S:
                    _log_periodic_status(state, indeterminate_healthy=True)
                    last_status_log_ts = now
                continue

            # Health degraded or absent — fall through to the SAME
            # exponential-backoff path used for a fully unresponsive trusted
            # backend. Never an immediate restart; only the backoff ceiling
            # (~3 min) may declare it dead.
            no_resp = state.get("backend_no_response_count", 0) + 1
            state["backend_no_response_count"] = no_resp
            state["recorder_status_timeout_count"] = 0
            state["recorder_not_running_count"] = 0
            state["l2_recorder_status_timeout_count"] = 0
            state["l2_recorder_not_running_count"] = 0
            _save_state(state)

            backoff_s = _compute_no_response_backoff(no_resp)
            if backoff_s < NO_RESPONSE_BACKOFF_CEILING_S:
                logger.warning(
                    "Puerto 8000 indeterminado y sin respuesta healthy (%d ciclo(s) consecutivos, "
                    "backoff %.0fs) — esperando",
                    no_resp, backoff_s,
                )
                continue

            logger.error(
                "Puerto 8000 indeterminado y sin respuesta healthy tras %d ciclos (~%ds de backoff) "
                "— declarado muerto, reiniciando",
                no_resp, int(backoff_s),
            )
            state["backend_no_response_count"] = 0
            state["last_restart_reason"] = "dead"
            _save_state(state)
            if _restart_backend(state, reason="dead"):
                logger.info(
                    "Backend reiniciado exitosamente (reinicio #%d de esta sesión, "
                    "histórico #%d)",
                    state.get("session_restart_count", 0), state["restart_count"]
                )
                _ensure_recorder(state)
                _ensure_l2_raw_recorder(state)
            else:
                logger.error("Reinicio del backend fallido — se reintentará en el siguiente ciclo")
                _save_state(state)
            continue

        if data is not None:
            # ── Trust gate (TOP-LEVEL): verify port 8000 occupant is project-owned
            # BEFORE applying any healthy/degraded lifecycle logic.  An untrusted
            # occupant (sibling clone, manual launch without --app-dir) must never
            # trigger degradation counters, restart, cooldown, or recorder control.
            trusted_port = backend_trust.status != "untrusted"
            occupant_port = backend_trust.pid
            if not trusted_port:
                logger.debug(
                    "Health response from untrusted port 8000 occupant (PID %s) — "
                    "omitiendo lógica de ciclo de vida en esta iteración",
                    occupant_port if occupant_port is not None else "desconocido",
                )
                logger.error(
                    "Lifecycle blocked: reason=untrusted_occupant pid=%d responded on port 8000 — omitiendo lógica de ciclo de vida en esta iteración.",
                    occupant_port if occupant_port is not None else -1,
                )
                # Still check periodic status (has its own trust gate)
                if now - last_status_log_ts >= STATUS_LOG_INTERVAL_S:
                    _log_periodic_status(state)
                    last_status_log_ts = now
                continue

            healthy = data.get("healthy", False)
            if healthy:
                state["hot_path_degraded_count"] = 0
                state["backend_no_response_count"] = 0  # reset — we got a response
                # C3: sellar el último poll healthy de ESTA sesión del backend.
                # (last_healthy - started) >= umbral define "sesión sana" para
                # la retención first-crash — robusto a pausas de cooldown.
                state["backend_last_healthy_at"] = _now_iso()
                _save_state(state)

                # Fix A: recycle a bloated-but-still-responsive backend BEFORE
                # clearing the abort streak, so a recycle whose confirm_stop keeps
                # aborting still accumulates toward the Fix-B forced recycle instead
                # of resetting to 0 on every healthy poll (would loop forever).
                # Pre-empts the heap-leak → hot-path degradation → crash spiral.
                if _maybe_rss_recycle(state):
                    continue
                state["confirm_stop_abort_streak"] = 0  # healthy & not recycling → deadlock over
                _save_state(state)

                # ── Recorder control (port already confirmed trusted above) ──
                # NOTE: the inner _is_port_8000_trusted() gate from previous
                # iterations is now redundant with the top-level gate above,
                # kept for defense-in-depth.
                if not trusted_port:
                    logger.debug(
                        "Recorder status skip: puerto 8000 PID %s — "
                        "no es de confianza. Omitiendo control del recorder.",
                        occupant_port if occupant_port is not None else "desconocido",
                    )
                    # Still log periodic status (has its own trust gate)
                    if now - last_status_log_ts >= STATUS_LOG_INTERVAL_S:
                        _log_periodic_status(state)
                        last_status_log_ts = now
                    continue

                _monitor_recorders(state)

                if now - last_status_log_ts >= STATUS_LOG_INTERVAL_S:
                    _log_periodic_status(state)
                    last_status_log_ts = now
            else:
                issues = data.get("issues") or []
                issue_summary = "; ".join(issues) if issues else "sin detalles"
                degraded = state.get("hot_path_degraded_count", 0) + 1
                state["hot_path_degraded_count"] = degraded
                state["backend_no_response_count"] = 0  # got a response, reset no-response
                _save_state(state)
                logger.warning(
                    "Hot path degradado (%d/3) — %s",
                    degraded,
                    issue_summary,
                )
                if degraded >= 3:
                    logger.warning("Hot path degradado 3 veces seguidas — reiniciando backend")
                    state["hot_path_degraded_count"] = 0
                    state["backend_no_response_count"] = 0
                    state["last_restart_reason"] = "degraded"
                    _save_state(state)
                    if _restart_backend(state, reason="degraded"):
                        logger.info(
                            "Backend reiniciado exitosamente (reinicio #%d de esta sesión, "
                            "histórico #%d)",
                            state.get("session_restart_count", 0), state["restart_count"]
                        )
                        _ensure_recorder(state)
                        _ensure_l2_raw_recorder(state)
                    else:
                        logger.error("Reinicio del backend fallido — se reintentará en el siguiente ciclo")
                        _save_state(state)
                continue
        else:
            if backend_trust.status == "untrusted":
                logger.error(
                    "Lifecycle blocked: reason=untrusted_occupant pid=%d on port 8000 returned no health response — omitiendo restart/start/cooldown y esperando operador.",
                    backend_trust.pid if backend_trust.pid is not None else -1,
                )
                if now - last_status_log_ts >= STATUS_LOG_INTERVAL_S:
                    _log_periodic_status(state)
                    last_status_log_ts = now
                continue

            if backend_trust.status == "free":
                # F4 (R4-005/R4-004): "free" acá es SIEMPRE un TCP refusal
                # confirmado (indeterminate se intercepta arriba) — evidencia
                # fuerte de muerte. El guard anterior de 2 ciclos wall-clock
                # (solo si "recently healthy") le cobraba +30-60s a CADA crash
                # real (un backend que acaba de crashear estuvo healthy por
                # definición) y además expiraba en silencio tras un streak
                # indeterminado >60s (backend_last_healthy_at no se sella ahí)
                # — inconsistente. Reemplazo: re-confirmación INMEDIATA en el
                # mismo ciclo (~1s), INCONDICIONAL: protege el race puntual de
                # un TCP refusal espurio (ventana de restart estrechísima) con
                # un costo de ~1s por crash genuino, y aplica igual venga o no
                # de un streak (no depende del sello de last_healthy).
                time.sleep(1)
                reprobe = _probe_port(8000)
                if reprobe.state != "free":
                    logger.warning(
                        "Puerto 8000 libre (TCP refused) en la primera sonda pero '%s' en la "
                        "re-confirmación inmediata — lectura espuria; omitiendo restart este ciclo",
                        reprobe.state,
                    )
                    continue

                logger.error(
                    "Backend esperado ausente y puerto 8000 libre — declarado caído, reiniciando inmediatamente"
                )
                state["backend_no_response_count"] = 0
                state["recorder_status_timeout_count"] = 0
                state["recorder_not_running_count"] = 0
                state["l2_recorder_status_timeout_count"] = 0
                state["l2_recorder_not_running_count"] = 0
                state["last_restart_reason"] = "dead"
                _save_state(state)
                if _restart_backend(state, reason="dead"):
                    logger.info(
                        "Backend reiniciado exitosamente (reinicio #%d de esta sesión, "
                            "histórico #%d)",
                            state.get("session_restart_count", 0), state["restart_count"]
                    )
                    _ensure_recorder(state)
                    _ensure_l2_raw_recorder(state)
                else:
                    logger.error("Reinicio del backend fallido — se reintentará en el siguiente ciclo")
                    _save_state(state)
                continue

            # ── Backend completamente no-responsivo ──
            # Apply exponential backoff to distinguish busy (transient load)
            # from dead (crash).  Do NOT restart within the backoff window.
            no_resp = state.get("backend_no_response_count", 0) + 1
            state["backend_no_response_count"] = no_resp
            # Reset recorder counters: we can't reach the recorder if the
            # backend is down — stale counts would trigger false restarts.
            # Applies equally to L2 (independent counters, same reasoning).
            state["recorder_status_timeout_count"] = 0
            state["recorder_not_running_count"] = 0
            state["l2_recorder_status_timeout_count"] = 0
            state["l2_recorder_not_running_count"] = 0
            _save_state(state)

            backoff_s = _compute_no_response_backoff(no_resp)
            if backoff_s < NO_RESPONSE_BACKOFF_CEILING_S:
                logger.warning(
                    "Backend no responde (%d ciclo(s) consecutivos, backoff %.0fs) — esperando",
                    no_resp, backoff_s,
                )
                continue

            # Ceiling reached — declare dead and restart
            logger.error(
                "Backend no responde tras %d ciclos (~%ds de backoff) — declarado muerto, reiniciando",
                no_resp, int(backoff_s),
            )
            state["backend_no_response_count"] = 0
            state["last_restart_reason"] = "dead"
            _save_state(state)
            if _restart_backend(state, reason="dead"):
                logger.info(
                    "Backend reiniciado exitosamente (reinicio #%d de esta sesión, "
                            "histórico #%d)",
                            state.get("session_restart_count", 0), state["restart_count"]
                )
                _ensure_recorder(state)
                _ensure_l2_raw_recorder(state)
            else:
                logger.error("Reinicio del backend fallido — se reintentará en el siguiente ciclo")
                _save_state(state)


# ── CLI Commands ─────────────────────────────────────────────────────────────
def _say(message: str) -> None:
    """Print without failing on legacy-encoded or redirected consoles."""
    try:
        print(message)
    except UnicodeEncodeError:
        stream = sys.stdout
        encoding = getattr(stream, "encoding", None) or "ascii"
        stream.write(message.encode(encoding, errors="replace").decode(encoding) + "\n")


def _report_daemon_startup(split: bool, *, proc, nonce: str, pre_backend_pid: int | None,
                           wait_s: float, poll_s: float,
                           sleep=time.sleep, now=time.monotonic) -> bool | None:
    """Report startup of a freshly spawned daemon without changing supervisor state.

    Success needs the spawned supervisor alive and enrolled, a backend it launched
    (or an explicitly reported adopted one) and a healthy hot path.
    """
    guidance = ("Revisá python scripts/supervisor.py status y "
                "python scripts/supervisor.py log --lines 100.")
    try:
        _say("Esperando a que el backend arranque…")
        started = now()
        deadline = started + wait_s
        while True:
            if proc.poll() is not None:
                _say("❌ El supervisor terminó al arrancar. Revisá: "
                     "python scripts\\supervisor.py log --lines 100")
                return False
            state = _load_state()
            enrolled = state.get("launch_nonce") == nonce
            backend_pid = _coerce_positive_int(state.get("backend_pid"))
            if enrolled and backend_pid is not None:
                trusted, occupant = _is_port_8000_trusted()
                hot = (_trusted_get("/health/hot-path", timeout=5, expected_pid=backend_pid)
                       if trusted and occupant == backend_pid else None)
                if isinstance(hot, dict) and hot.get("healthy") is True:
                    if pre_backend_pid is not None and backend_pid == pre_backend_pid:
                        _say("⚠️ Data responde, pero es un backend que ya estaba corriendo "
                             "antes de este arranque (adoptado).")
                        if split:
                            _say("   Puede no estar en modo split: detenelo con "
                                 "python scripts\\supervisor.py stop y arrancá de nuevo.")
                    else:
                        _say(f"✅ Data arrancó en {_fmt_n(int(now() - started))} s")
                    try:
                        cmd_status()
                    except UnicodeEncodeError:
                        _say("Ejecutá status en una terminal UTF-8 para ver el panel.")
                    return True
            remaining = deadline - now()
            if remaining <= 0:
                break
            _say("Esperando al backend…")
            sleep(min(poll_s, remaining))
    except Exception:
        pass
    _say("Data sigue arrancando o no se pudo confirmar su estado. " + guidance)
    return None


def cmd_start(daemon: bool, split: bool = False, wait: bool = True) -> None:
    _print_startup_clamp_warnings()  # C8: surface any buffered budget-clamp warnings
    if split:
        if os.environ.get("RTB_DATA_RESEARCH_INPUTS") != "1":
            print("⚠️ RTB_DATA_RESEARCH_INPUTS no está en 1: Probabilístico en vivo (contexto/escenarios) de Lab responderá 503")
        if os.environ.get("RTB_DATA_AI_INPUTS") != "1":
            print("⚠️ RTB_DATA_AI_INPUTS no está en 1: la IA de Lab no podrá generar análisis")
    if daemon:
        state = _load_state()
        sup_pid = _coerce_positive_int(state.get("supervisor_pid"))
        if sup_pid:
            # F1: fail-closed on the tracked supervisor PID's liveness. Spawning
            # a SECOND live loop is far worse than refusing to start — two loops
            # would fight over the backend and the recorders' writer markers,
            # risking data loss. So a transient tasklist glitch (liveness=None)
            # must refuse to start, exactly like a confirmed-alive PID — only a
            # confirmed-absent PID (liveness=False) may proceed.
            liveness = _pid_liveness(sup_pid)
            if liveness is True:
                print(f"El supervisor ya está corriendo (PID {sup_pid}).")
                print("Usa 'python scripts/supervisor.py stop' para detenerlo primero.")
                sys.exit(1)
            elif liveness is None:
                print(f"No se pudo determinar si el supervisor (PID {sup_pid}) sigue vivo.")
                print("Por seguridad, NO se arranca un segundo supervisor a ciegas.")
                print("Revisá 'python scripts/supervisor.py status' o usá 'stop' / 'stop --force'.")
                sys.exit(1)

        pre_backend_pid = _coerce_positive_int(state.get("backend_pid"))
        nonce = uuid.uuid4().hex
        child_env = os.environ.copy()
        child_env["RTB_SUPERVISOR_LAUNCH_NONCE"] = nonce
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "start"] + (["--split"] if split else []),
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=str(ROOT_DIR),
            env=child_env,
        )
        # C7: re-load AFTER spawn so we don't write the PRE-spawn snapshot's stale
        # heartbeat fields back over whatever the child's loop-init stamp already
        # wrote. Set ONLY supervisor_pid/started_at; leave the heartbeat keys to
        # the child. (F6: this narrows, but does NOT eliminate, the race — the
        # dict is a whole-file overwrite, so if the parent's _load_state() above
        # runs BEFORE the child's init beat lands and this _save_state() runs
        # AFTER, the child's fresh heartbeat IS clobbered by this stale reload.
        # The bounded residual: the beat can be lost for at most one loop cycle
        # (HEALTH_INTERVAL_S) before the child's own next-iteration _beat()
        # re-stamps it. The failure direction is safe either way — a `stop` in
        # that narrow window reads a stale/missing heartbeat and REFUSES rather
        # than kills, per the fail-closed kill chain below.)
        state = _load_state()
        state["supervisor_pid"] = proc.pid
        # Identity is NOT enrolled here: proc.pid may already have exited and been
        # reused by another process before a WMI lookup. The child records its own
        # PID + creation time in _stamp_session_boot.
        state["started_at"] = _now_iso()
        state["split_mode"] = split
        _record_split_environment(state, split)
        # H2 — guard del race F6: si este snapshot stale del padre pisa el
        # init del hijo, que al menos NO resucite el contador de sesión viejo.
        state["session_restart_count"] = 0
        # C1 — mismo guard F6 para el marker: un start deliberado JAMÁS debe
        # dejar vivo el marker de stop intencional (si este snapshot stale
        # pisara el clear del hijo, el watchdog dejaría de supervisar).
        state["supervisor_intentionally_stopped"] = False
        state["stopped_at"] = None
        _save_state(state)
        print(f"Supervisor iniciado en background (PID {proc.pid})")
        print(f"Log:    {LOG_PATH}")
        print(f"Estado: python scripts/supervisor.py status")
        if wait and sys.stdout.isatty():
            ok = _report_daemon_startup(
                split, proc=proc, nonce=nonce, pre_backend_pid=pre_backend_pid,
                wait_s=BACKEND_COLD_START_WAIT_S, poll_s=3,
            )
            if ok is False:
                sys.exit(1)
        return

    # Modo foreground
    state = _load_state()
    sup_pid = _coerce_positive_int(state.get("supervisor_pid"))
    if sup_pid and sup_pid != os.getpid():
        # F1: same fail-closed reasoning as the --daemon branch above — an
        # indeterminate liveness (None) must refuse to start too, not just a
        # confirmed-alive PID. See the --daemon branch comment for why.
        liveness = _pid_liveness(sup_pid)
        if liveness is True:
            print(f"Error: ya hay un supervisor corriendo (PID {sup_pid}).")
            print("Usá 'python scripts/supervisor.py stop' primero.")
            sys.exit(1)
        elif liveness is None:
            print(f"No se pudo determinar si el supervisor (PID {sup_pid}) sigue vivo.")
            print("Por seguridad, NO se arranca un segundo supervisor a ciegas.")
            print("Revisá 'python scripts/supervisor.py status' o usá 'stop' / 'stop --force'.")
            sys.exit(1)

    _setup_logging()
    _run_supervisor_loop(split=split)


def _fmt_n(n: int) -> str:
    """Formato europeo para enteros: punto como separador de miles."""
    return f"{n:,}".replace(",", ".")


def _fmt_mb(mb: float) -> str:
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


def cmd_status() -> None:
    _print_startup_clamp_warnings()  # C8: surface any buffered budget-clamp warnings
    state = _load_state()
    sep = "═" * 44

    print(sep)
    print(" RTB-Flow Supervisor — Estado")
    print("─" * 44)
    print(f" Modo:        {'split' if state.get('split_mode') is True else 'all-in-one'}")

    # Supervisor
    sup_pid = state.get("supervisor_pid")
    started_at = (state.get("started_at") or "—").replace("T", " ")
    sup_alive = bool(sup_pid) and _pid_alive(sup_pid)
    if sup_alive:
        # A live PID alone is not proof the loop is running: the PID may have
        # been reused by a foreign process, or the loop may be wedged/zombie.
        # A fresh heartbeat (fixes E) is the positive proof it is beating.
        if _supervisor_heartbeat_is_fresh(state, sup_pid):
            print(f" Supervisor:  🟢 Activo desde {started_at}")
        else:
            last_beat = (state.get("supervisor_heartbeat_at") or "—").replace("T", " ")
            print(f" Supervisor:  ⚠️  PID {sup_pid} vivo pero el loop NO late (posible zombie/huérfano o PID reusado)")
            print(f"              Último latido: {last_beat}")
    elif sup_pid:
        print(f" Supervisor:  🔴 PID {sup_pid} no encontrado (detenido)")
    else:
        print(" Supervisor:  ⚫ No iniciado")

    # R4b-002: un stop DELIBERADO (marker C1) debe distinguirse de un crash
    # sin recuperación — sin esta línea, "abajo a propósito" y "abajo porque
    # nada lo relanza" se ven idénticos y el operador no puede saber que el
    # watchdog está respetando el hold-down. Guard defensivo en stopped_at
    # (mismo criterio isinstance que last_detected_gap más abajo).
    if state.get("supervisor_intentionally_stopped") and not sup_alive:
        stopped_at_raw = state.get("stopped_at")
        stopped_at = (
            stopped_at_raw.replace("T", " ")
            if isinstance(stopped_at_raw, str) and stopped_at_raw
            else "—"
        )
        print(
            " ⏸️  Detenido INTENCIONALMENTE (stop manual) — el watchdog NO lo va a "
            "relanzar."
        )
        print(f"     Corré `python scripts/supervisor.py start` para reactivar. Desde: {stopped_at}")

    # H1: última suspensión/caída del host detectada por _detect_heartbeat_gap.
    # W3: guard defensivo — un last_detected_gap malformado (no-dict, gap_s
    # no numérico) se trata como AUSENTE, igual que el resto de los lectores
    # del state file. `status` es EL comando que corre el operador cuando algo
    # ya anda mal: jamás debe crashear por un campo corrupto.
    last_gap = state.get("last_detected_gap")
    gap_s_raw = last_gap.get("gap_s") if isinstance(last_gap, dict) else None
    if isinstance(gap_s_raw, bool) or not isinstance(gap_s_raw, (int, float)):
        last_gap = None
    if last_gap:
        gap_min = int(gap_s_raw / 60)
        gap_from = (last_gap.get("from") or "—")
        gap_to = (last_gap.get("to") or "—")
        try:
            from_hhmm = datetime.fromisoformat(gap_from).strftime("%H:%M")
            to_hhmm = datetime.fromisoformat(gap_to).strftime("%H:%M")
            to_ddmm = datetime.fromisoformat(gap_to).strftime("%d-%m")
            print(
                f" Última interrupción detectada: {gap_min} min "
                f"({from_hhmm} → {to_hhmm} UTC del {to_ddmm})"
            )
        except (ValueError, TypeError):
            print(f" Última interrupción detectada: {gap_min} min ({gap_from} → {gap_to} UTC)")

    # Backend — en vez de asumir que responde /recorder/depth-hf/status,
    # verificamos ownership antes de consultar el recorder.
    backend_pid = state.get("backend_pid")
    trusted, occupant = _is_port_8000_trusted()
    if occupant and not trusted:
        print(f" Backend:     ⚠️  Puerto 8000 ocupado por PID {occupant} que NO pertenece al proyecto")
        data = None  # Evitar consultar recorder de un proceso no confiable
    elif occupant is None:
        data = None
    else:
        data = _trusted_get("/recorder/depth-hf/status", timeout=5)

    if data is not None:
        pid_str = f"(PID {backend_pid})" if backend_pid else ""
        print(f" Backend:     🟢 Corriendo {pid_str}".rstrip())
    else:
        if occupant and not trusted:
            pass  # Ya se imprimió arriba
        elif backend_pid:
            print(f" Backend:     🔴 CAÍDO (último PID: {backend_pid})")
        else:
            print(" Backend:     🔴 CAÍDO")

    # Frontend
    fe_pid = state.get("frontend_pid")
    fe_port = 5174 if state.get("split_mode") is True else 5173
    if fe_pid and _pid_alive(fe_pid):
        print(f" Frontend:    🟢 Corriendo (PID {fe_pid}) → http://localhost:{fe_port}")
    else:
        port_pid = _get_pid_from_port(fe_port)
        if port_pid:
            print(f" Frontend:    🟢 Corriendo (PID {port_pid}) → http://localhost:{fe_port}")
        elif fe_pid:
            print(f" Frontend:    🔴 CAÍDO (último PID: {fe_pid})")
        else:
            print(" Frontend:    ⚫ No iniciado")

    # HFRecorder
    if data is not None:
        running = data.get("running", False)
        if running:
            dur = data.get("current_session_duration_minutes", 0)
            h, m = int(dur // 60), int(dur % 60)
            dur_str = f"{h}h {m:02d}min" if h else f"{m}min"
            session_snaps = data.get("current_session_snapshots", 0)
            total_snaps = data.get("total_snapshots", 0)
            total_mb = data.get("total_size_mb", 0.0)
            print(f" HFRecorder:  🟢 GRABANDO — {dur_str} continuas")
            print(f"              Snapshots sesión: {_fmt_n(session_snaps)}")
            print(f"              Total acumulado: {_fmt_n(total_snaps)} ({_fmt_mb(total_mb)})")
        else:
            print(" HFRecorder:  🔴 DETENIDO")
    else:
        print(" HFRecorder:  ⚠️  Desconocido (backend no disponible)")

    # L2RawRecorder — mismo gate de trust que HFRecorder arriba (data is None
    # ya implica puerto no confiable / backend caído / recorder no consultable).
    if data is not None:
        l2_data = _trusted_get("/recorder/depth-l2-raw/status", timeout=5)
    else:
        l2_data = None

    if l2_data is not None:
        l2_running = l2_data.get("running", False)
        if l2_running:
            l2_dur = l2_data.get("current_session_duration_minutes", 0)
            lh, lm = int(l2_dur // 60), int(l2_dur % 60)
            l2_dur_str = f"{lh}h {lm:02d}min" if lh else f"{lm}min"
            session_diffs = l2_data.get("current_session_diffs", 0)
            session_ckpts = l2_data.get("current_session_checkpoints", 0)
            l2_config = l2_data.get("config", {})
            print(f" L2RawRecorder: 🟢 GRABANDO — {l2_dur_str} continuas")
            print(f"              Diffs sesión: {_fmt_n(session_diffs)} · Checkpoints: {_fmt_n(session_ckpts)}")
            # Purga automática = por PESO (size-cap). retention_days quedó vestigial
            # (solo el cutoff manual de /clean por fecha), así que lo mostramos como tal.
            l2_max_gb = l2_config.get("max_gb")
            l2_disk_gb = l2_data.get("disk_total_gb")
            if l2_max_gb:
                disk_str = f"{l2_disk_gb:.1f}" if l2_disk_gb is not None else "midiendo…"
                cap_str = f"Size-cap (peso): {disk_str}/{l2_max_gb:.0f} GB en disco"
            elif l2_max_gb == 0:
                cap_str = "Size-cap (peso): DESACTIVADO (max_gb=0)"
            else:
                cap_str = "Size-cap (peso): n/d — backend con código viejo (falta pull + restart)"
            print(f"              {cap_str} · Checkpoint: {l2_config.get('checkpoint_interval_s', '—')}s")
            print(f"              (retention_days={l2_config.get('retention_days', '—')} = solo cutoff manual del /clean por fecha)")
        else:
            print(" L2RawRecorder: 🔴 DETENIDO")
            # D4: surfacear writer_lock ocupado mientras NO corre — señal de
            # un marker huérfano (sibling-clone zombie) o de una falla de
            # stop() que dejó el buffer dirty. `clear-l2-marker` es el
            # escape hatch seguro (nunca borra un PID vivo).
            if l2_data.get("writer_lock"):
                print("                ⚠️  writer_lock OCUPADO — arranque bloqueado.")
                print("                Si es un marker huérfano: `python scripts/supervisor.py clear-l2-marker`")
            if l2_data.get("stop_failed"):
                print(
                    f"                ⚠️  stop_failed: {l2_data.get('stop_failure_reason', '—')} "
                    f"(pending_diff={l2_data.get('pending_diff_count', 0)}, "
                    f"pending_checkpoint={l2_data.get('pending_checkpoint_count', 0)})"
                )
        # R4-2: los contadores de salud del recorder (tap roto / drops por
        # backpressure sostenida) están expuestos vía get_status() desde el
        # G2 fix, pero antes nadie los mostraba acá — el operador tenía que
        # grepear logs para ver un tap permanentemente roto. Surfacear
        # siempre que estén en > 0, corriendo o detenido.
        tap_errors = l2_data.get("tap_error_count", 0)
        dropped_diff = l2_data.get("dropped_diff_count", 0)
        dropped_ckpt = l2_data.get("dropped_checkpoint_count", 0)
        if tap_errors or dropped_diff or dropped_ckpt:
            print(
                f"                ⚠️  WARN salud: tap_errors={tap_errors} · "
                f"dropped_diff={dropped_diff} · dropped_checkpoint={dropped_ckpt}"
            )
            if l2_data.get("last_tap_error"):
                print(f"                   último tap error: {l2_data.get('last_tap_error')}")
    else:
        print(" L2RawRecorder: ⚠️  Desconocido (backend no disponible)")

    # Reinicios — el de SESIÓN habla de la salud ACTUAL; el histórico
    # (de por vida) queda como contexto para no mentirle al operador.
    restarts = state.get("restart_count", 0)
    session_restarts = state.get("session_restart_count", 0)
    last_restart = (state.get("last_restart") or "—").replace("T", " ")
    if restarts > 0 or session_restarts > 0:
        print(
            f" Reinicios:   {session_restarts} en esta sesión "
            f"(histórico: {restarts}, último: {last_restart})"
        )
    else:
        print(" Reinicios:   0")

    # Cooldowns
    cooldowns = state.get("cooldown_count", 0)
    in_cooldown = state.get("in_cooldown", False)
    cooldown_str = str(cooldowns)
    if in_cooldown:
        until = (state.get("cooldown_until") or "—").replace("T", " ")
        cooldown_str += f" (ACTIVO hasta {until})"
    print(f" Cooldowns:   {cooldown_str}")

    warning = _unclean_stop_warning()
    if warning:
        print(f" {warning}")

    # Forced recycles (fixes B) — surfaced only once one has fired, because it is
    # the lossy escape hatch (kill despite an unconfirmed recorder flush).
    forced_recycle_at = state.get("last_forced_recycle_at")
    if forced_recycle_at:
        print(
            f" ⚠️  Último forced recycle: {forced_recycle_at.replace('T', ' ')} "
            "(posible pérdida de buffer)"
        )

    # A rising recycle count warrants memory investigation; it does not prove
    # that the historical leak returned or establish end-to-end losslessness.
    rss_recycle_at = state.get("last_rss_recycle_at")
    if rss_recycle_at:
        rss_count = state.get("rss_recycle_count", 0)
        print(
            f" ♻️  RSS recycles: {rss_count} (último: "
            f"{rss_recycle_at.replace('T', ' ')}, graceful)"
        )

    print(sep)


def cmd_log(lines: int) -> None:
    _print_startup_clamp_warnings()  # F7: keep the "cada comando CLI" doc claim true
    if not LOG_PATH.exists():
        print(f"No hay log todavía: {LOG_PATH}")
        return
    with open(LOG_PATH, encoding="utf-8", errors="replace") as f:
        all_lines = f.readlines()
    tail = all_lines[-lines:] if len(all_lines) > lines else all_lines
    sys.stdout.write("".join(tail))


def cmd_stop(force: bool = False) -> int:
    _print_startup_clamp_warnings()  # C8: surface any buffered budget-clamp warnings
    state = _load_state()
    print("Deteniendo RTB-Flow...")
    warning = _unclean_stop_warning()
    if warning:
        print(f"  {warning}")

    # Flush recorder — only if port 8000 is trusted
    trusted, occupant = _is_port_8000_trusted()

    # F2 (B-002): (False, None) = probe INDETERMINADO, NO "libre". Un blip de
    # netstat durante un stop manual no puede descartar en silencio los
    # buffers capture-or-lose-forever de los recorders. El health GET
    # read-only decide: healthy en loopback ⇒ nuestro backend está alcanzable
    # ⇒ se flushea como siempre (cada POST re-verifica health dentro de
    # _trusted_post). Si NI el health responde, el skip se anuncia FUERTE —
    # jamás silencioso.
    indeterminate_probe = (not trusted) and (occupant is None)
    indeterminate_healthy = False
    if indeterminate_probe:
        # Identity-gated: healthy-200 solo cuenta si el token de instancia
        # coincide con el que ESTE supervisor inyectó al lanzar su uvicorn —
        # jamás flush-POSTs a un sibling/clone del mismo código.
        indeterminate_healthy = _indeterminate_health_ok(state=state)
        if indeterminate_healthy:
            print("  ⚠️  Probe del puerto 8000 indeterminado (netstat degradado), pero el backend")
            print("     respondió healthy con identidad de instancia probada (token match) —")
            print("     se flushean los recorders igual antes de matar nada.")
        else:
            # B1: un probe indeterminado jamás es "sin backend". Sin identidad
            # probada (health + token) no se puede saber si hay un backend del
            # proyecto vivo: fail-closed — preservar el estado y retornar SIN
            # efectos (sin flush, sin paradas, sin huérfanos, sin teardown).
            print("  ⚠️  Probe del puerto 8000 indeterminado (netstat degradado) y el backend")
            print("     NO respondió healthy con identidad probada — no se puede saber si hay")
            print("     un backend del proyecto vivo. Fail-closed: NO se flushea, NO se detiene")
            print("     nada (backend/frontend/supervisor) y NO se limpia el estado.")
            print("     Reintentá 'stop' cuando el probe se recupere (ver logs/supervisor.log).")
            return 1

    # G9: an untrusted occupant on port 8000 (a foreign/non-project PID) means
    # this run has ZERO flush confidence for the whole project — not just for
    # that PID. The cooperative orphan sweep later in this function stops ALL
    # project orphans it can identify (uvicorn processes that lost port 8000,
    # ex. a sibling session) via `_request_cooperative_backend_stop` (CS-02b:
    # `_kill_all_rtb_backends()` ya NO participa — solo queda por
    # compatibilidad); stopping one of those without ever having flushed it
    # would silently lose its L2 buffer. Gate that sweep behind this flag (or
    # an explicit `--force`). A FREE port (occupant is None) is not this case —
    # there's simply nothing on 8000 to flush, same as historical behavior, so
    # the orphan sweep still runs.
    # F2: un probe indeterminado SIN flush confirmable tampoco da confianza de
    # flush — mismo tratamiento que el ocupante untrusted para el sweep.
    skip_orphan_kill_unflushed = ((not trusted) and (occupant is not None)) or (
        indeterminate_probe and not indeterminate_healthy
    )

    if _should_query_trusted_backend(trusted, occupant) or indeterminate_healthy:
        print("  Flusheando HFRecorder (puede tardar hasta 30s)...")
        code, body = _trusted_post(
            "/recorder/depth-hf/stop", timeout=35,
            **_ind_kw(indeterminate_healthy),
        )
        should_confirm_stop = True
        if code == 200:
            snaps = (body or {}).get("session_snapshots", 0)
            print(f"  HFRecorder detenido — {_fmt_n(snaps)} snapshots guardados.")
        elif code in (404, 409):
            print("  HFRecorder no estaba activo.")
            should_confirm_stop = False
        elif code == POST_TIMEOUT:
            print("  HFRecorder stop excedió el timeout del cliente — confirmando por /status...")
        elif code == POST_SKIPPED_UNTRUSTED:
            print("  Trust gate rechazó el stop del HFRecorder (no se envió request).")
        elif code == POST_UNREACHABLE:
            print("  Backend no disponible — no se pudo flushear el recorder.")
        else:
            print(f"  HFRecorder stop: HTTP {code}")

        # Polling hasta confirmar parada del recorder (máx 30s)
        if should_confirm_stop:
            stopped_safely = _wait_for_recorder_stopped(
                state, max_wait_s=30,
                **_ind_kw(indeterminate_healthy),
            )
            if not stopped_safely:
                print("  ⚠️  HFRecorder quedó en estado inseguro o no confirmó parada limpia.")
                print("     Abortando shutdown manual antes de terminar backend/frontend/supervisor.")
                return 1

        print("  Flusheando L2RawRecorder (puede tardar hasta 30s)...")
        l2_code, l2_body = _trusted_post(
            "/recorder/depth-l2-raw/stop", timeout=35,
            **_ind_kw(indeterminate_healthy),
        )
        should_confirm_l2_stop = True
        l2_status = (l2_body or {}).get("status")
        # D3: gatear el mensaje de éxito en el body real (`status`), no solo
        # en el HTTP 200 — un 200 con status distinto de stopped/already_stopped
        # NO debe imprimirse como parada exitosa.
        if l2_code == 200 and l2_status in ("stopped", "already_stopped"):
            diffs = (l2_body or {}).get("session_diffs", 0)
            ckpts = (l2_body or {}).get("session_checkpoints", 0)
            print(f"  L2RawRecorder detenido — {_fmt_n(diffs)} diffs / {_fmt_n(ckpts)} checkpoints guardados.")
        elif l2_code == 200:
            print(f"  ⚠️  L2RawRecorder stop devolvió HTTP 200 pero status inseguro={l2_status}")
        elif l2_code in (404, 409, 503):
            print("  L2RawRecorder no estaba activo/inicializado.")
            should_confirm_l2_stop = False
        elif l2_code == POST_TIMEOUT:
            print("  L2RawRecorder stop excedió el timeout del cliente — confirmando por /status...")
        elif l2_code == POST_SKIPPED_UNTRUSTED:
            print("  Trust gate rechazó el stop del L2RawRecorder (no se envió request).")
        elif l2_code == POST_UNREACHABLE:
            print("  Backend no disponible — no se pudo flushear el L2RawRecorder.")
        else:
            print(f"  L2RawRecorder stop: HTTP {l2_code}")

        # Polling hasta confirmar parada del L2RawRecorder (máx 30s)
        if should_confirm_l2_stop:
            l2_stopped_safely = _wait_for_l2_raw_recorder_stopped(
                state, max_wait_s=30,
                **_ind_kw(indeterminate_healthy),
            )
            if not l2_stopped_safely:
                print("  ⚠️  L2RawRecorder quedó en estado inseguro o no confirmó parada limpia.")
                print("     Abortando shutdown manual antes de terminar backend/frontend/supervisor.")
                return 1
    else:
        if occupant is not None:
            print(f"  ⚠️  Puerto 8000 ocupado por PID {occupant} que NO pertenece al proyecto.")
            print("     Omitiendo flush del recorder (no se controlan procesos no confiables).")
            # (El caso indeterminado-sin-identidad ya retornó arriba, fail-closed:
            # nunca llega acá a silenciar el flush.)

    # CS-02b: backend PRIMERO y SOLO por vía cooperativa — el frontend no se
    # toca si el backend vivo no termina limpio. Ocupante residual del puerto
    # (backend adoptado, p. ej.) también por vía cooperativa.
    handled_backends: set[int] = set()
    # Tri-estado (fix C1/B2): la decisión vive en
    # ``_resolve_tracked_backend_for_stop`` para que teardown y ``cmd_stop`` no
    # diverjan. Solo un False CONFIRMADO trata al backend como muerto; una sonda
    # indeterminada es un POSIBLE writer vivo y exige el intento de parada
    # cooperativa (cuyo fallo aborta el teardown). El helper devuelve el PID
    # crudo del state aunque el gate haya limpiado la referencia "foreign"
    # (lo necesita el barrido de huérfanos de más abajo).
    tracked_outcome, backend_pid = _resolve_tracked_backend_for_stop(state)
    if tracked_outcome == "proceed":
        result = _request_cooperative_backend_stop(
            state, backend_pid,
            port_pid=occupant if occupant == backend_pid else None,
        )
        if result == "clean":
            print(f"  Backend (PID {backend_pid}) detenido cooperativamente.")
            handled_backends.add(backend_pid)
        else:
            print(f"  ⚠️  Backend (PID {backend_pid}) NO terminó por vía cooperativa ({result}).")
            print("     Fail-closed: no se mata ningún proceso y NO se detiene frontend/supervisor.")
            print("     Intervención del operador requerida (ver logs/supervisor.log).")
            return 1
    elif tracked_outcome == "foreign":
        print(f"  ⚠️  PID rastreado {backend_pid} sigue vivo pero NO pertenece al proyecto.")
        print(f"     Referencia limpiada — no se mató el proceso.")
    elif tracked_outcome == "uncertain":
        # Identidad INDETERMINADA (sonda WMI degradada) + PID posiblemente
        # vivo: nada está probado. Fail-closed — no se limpia la referencia
        # de un posible writer vivo, no se envía pedido de parada (el
        # revalidador tampoco puede probar identidad) y el teardown NO
        # continúa.
        print(f"  ⚠️  No se pudo determinar la identidad del backend rastreado (PID {backend_pid})")
        print("     y el PID posiblemente sigue vivo (sonda de identidad degradada).")
        print("     Fail-closed: NO se detiene frontend/supervisor y NO se limpia el estado.")
        print("     Reintentá 'stop' cuando la sonda se recupere (ver logs/supervisor.log).")
        return 1
    if (occupant and occupant not in handled_backends and occupant != backend_pid
            and _pid_liveness(occupant) is not False):
        if _is_pid_trusted_backend(occupant):
            result = _request_cooperative_backend_stop(state, occupant, port_pid=occupant)
            if result == "clean":
                print(f"  Proceso del proyecto en puerto 8000 (PID {occupant}) detenido cooperativamente.")
                handled_backends.add(occupant)
            else:
                print(f"  ⚠️  Ocupante del puerto 8000 (PID {occupant}) NO terminó por vía cooperativa ({result}).")
                print("     Fail-closed: no se mata ningún proceso y NO se detiene frontend/supervisor.")
                return 1
        else:
            print(f"  ⚠️  Puerto 8000 ocupado por PID {occupant} que NO pertenece al proyecto.")
            print(f"     Liberá el puerto manualmente antes de arrancar de nuevo.")
    # B1: con identidad probada vía health (probe indeterminado + healthy) hay
    # un backend vivo PROBADO: jamás se informa "backend no encontrado".
    if not backend_pid and not occupant and not indeterminate_healthy:
        print("  Backend no encontrado (ya estaba detenido).")

    # CS-02b hardening (F3): huérfanos del proyecto ANTES del teardown global
    # (antes del frontend/supervisor y de cualquier clear de estado). Solo vía
    # cooperativa — nunca taskkill. G9 se preserva: sin flush confidence y sin
    # --force, los huérfanos vivos se listan sin parada y bloquean el teardown.
    handled_pids = {p for p in (backend_pid, occupant) if p}
    orphan_pids = [
        p for p in _find_rtb_backend_pids(exclude_pid=os.getpid())
        if p not in handled_pids
    ]
    unconfirmed_orphans: list[int] = []
    if not skip_orphan_kill_unflushed or force:
        for orphan_pid in orphan_pids:
            result = _request_cooperative_backend_stop(state, orphan_pid)
            if result == "clean":
                print(f"  Backend huérfano (PID {orphan_pid}) detenido cooperativamente.")
            elif result == "exited":
                print(f"  Backend huérfano (PID {orphan_pid}) ya no está vivo.")
            else:
                print(f"  ⚠️  Backend huérfano (PID {orphan_pid}) NO detenido ({result}) — fail-closed: no se mata.")
                print("     La parada forzada de backends está deshabilitada (protocolo cooperativo).")
                unconfirmed_orphans.append(orphan_pid)
    else:
        if orphan_pids:
            pids_str = ", ".join(str(p) for p in orphan_pids)
            print(f"  ⚠️  {len(orphan_pids)} backend(s) huérfano(s) del proyecto detectado(s) (PID {pids_str}).")
            print("     Omitiendo la parada — su recorder no fue flusheado (puerto 8000 no confiable esta corrida).")
            print("     Corré 'python scripts/supervisor.py stop --force' para intentar su parada cooperativa sin flush.")
            # Tri-estado (fix C1): solo un False CONFIRMADO saca un huérfano de
            # unconfirmed. Una sonda indeterminada es un POSIBLE writer vivo y
            # DEBE bloquear el teardown (jamás relanzar sobre posible escritor).
            unconfirmed_orphans = [
                p for p in orphan_pids if _pid_liveness(p) is not False
            ]

    # CS-02b hardening (F3): después de TODAS las vías cooperativas, si el
    # puerto 8000 sigue ocupado, abortar ANTES de tocar frontend/supervisor/
    # state: listar PIDs, preservar la supervisión y dejar que el operador
    # decida. (El exit limpio del backend ya fue probado por recibo
    # cooperativo: un ocupante residual es un proceso ajeno a este apagado.)
    # B1: gate final TRI-STATE. El viejo wrapper ``_get_pid_from_port``
    # colapsaba un probe indeterminado (incl. TCP conectado + netstat fallido)
    # en None="libre" y dejaba proseguir el teardown destructivo (frontend/
    # supervisor) y el clear de estado sobre un posible backend vivo.
    final_port_probe = _probe_port(8000)
    if final_port_probe.state == "indeterminate":
        print("  ⚠️  Puerto 8000: probe final INDETERMINADO tras las paradas cooperativas (sonda degradada).")
        print("     Fail-closed: NO se detiene frontend/supervisor y NO se limpia el estado.")
        print("     Reintentá 'stop' cuando la sonda del puerto se recupere (ver logs/supervisor.log).")
        return 1
    if final_port_probe.state == "occupied":
        print(f"  ⚠️  Puerto 8000 sigue ocupado por PID {final_port_probe.pid} tras las paradas cooperativas.")
        print("     Fail-closed: NO se detiene frontend/supervisor y NO se limpia el estado.")
        print("     Intervención del operador requerida (identificar/liberar el ocupante del puerto 8000).")
        return 1
    if unconfirmed_orphans:
        pids_str = ", ".join(str(p) for p in unconfirmed_orphans)
        print(f"  ⚠️  Backend(s) huérfano(s) {pids_str} sin parada cooperativa confirmada.")
        print("     Fail-closed: NO se detiene frontend/supervisor y NO se limpia el estado.")
        print("     Intervención del operador requerida (ver logs/supervisor.log).")
        return 1

    # Kill frontend
    fe_pid = state.get("frontend_pid")
    supervisor_pid = state.get("supervisor_pid")
    if fe_pid and _pid_alive(fe_pid):
        if _is_pid_trusted_frontend(fe_pid, supervisor_pid=supervisor_pid):
            _kill_pid(fe_pid, tree=True)
            print(f"  Frontend (PID {fe_pid}) terminado.")
        else:
            print(f"  ⚠️  PID frontend rastreado {fe_pid} sigue vivo pero no pertenece a este supervisor/proyecto.")
            print("     Referencia limpiada — no se mató el proceso.")
    listening_fe_pid = _get_pid_from_port(5173)
    if listening_fe_pid and fe_pid and listening_fe_pid == fe_pid:
        print(f"  ⚠️  Puerto 5173 sigue ocupado por el PID frontend rastreado {listening_fe_pid}.")
        print("     Omitiendo kill por puerto hasta tener una validación adicional.")
    elif listening_fe_pid:
        print(f"  ⚠️  Puerto 5173 ocupado por PID {listening_fe_pid} no rastreado por este supervisor.")
        print("     Omitiendo kill del listener no confiable.")
    if not fe_pid and listening_fe_pid is None:
        print("  Frontend no encontrado (ya estaba detenido o no se usaba).")

    # CS-02b: el bloque de kill del backend (taskkill + _safe_kill_port_8000)
    # fue retirado — la parada cooperativa de arriba es la única vía.

    # C6: re-load state so the ownership/heartbeat decision reads the loop's
    # LATEST beat, not the snapshot loaded at the top of cmd_stop (>120s ago,
    # before the recorder flush phase). A loop beating every 30s throughout would
    # otherwise evaluate as stale against that old snapshot, and the terminal
    # _save_state would write the old snapshot's heartbeat back over the loop's
    # newer beats. Re-apply the teardown clears (backend/frontend/cooldown) onto
    # the reloaded dict rather than resurrecting the stale values.
    state = _load_state()
    state["backend_pid"] = None
    state["frontend_pid"] = None
    state["in_cooldown"] = False
    state["cooldown_until"] = None

    # Kill supervisor — tri-state ownership chain (fixes C3/C4). WMI ownership is
    # authoritative when it can SPEAK: "ours" → kill; "foreign" → never kill on
    # heartbeat alone (under PID reuse WMI reports the FOREIGN process's real
    # cmdline). The heartbeat may vouch ONLY when WMI is silent ("unknown"). C1:
    # the entry gate uses _pid_liveness so a transient tasklist glitch (None) is
    # treated as "possibly alive" and never drops the reference.
    #   Chain: ours→kill · unknown+fresh→kill · foreign+stale-beyond-disown→
    #          disown (clear ref, no kill, exit 0) · --force→kill · else→refuse.
    sup_pid = _coerce_positive_int(state.get("supervisor_pid"))  # C12
    if state.get("supervisor_pid") is not None and sup_pid is None:
        logger.warning(
            "supervisor_pid en el state file no es un entero positivo válido (%r) — tratándolo como ausente",
            state.get("supervisor_pid"),
        )
    supervisor_still_alive = False
    supervisor_disowned = False
    if sup_pid is not None and sup_pid != os.getpid():
        liveness = _pid_liveness(sup_pid)
        if liveness is False:
            print("  Supervisor ya estaba detenido.")
        elif liveness is None:
            # C1: liveness indeterminate (tasklist glitch/timeout). Treat as
            # possibly alive — do NOT clear the tracked reference, so a transient
            # tooling failure can't drop a still-running loop's reference and let
            # it relaunch the backend invisibly.
            print(f"  ⚠️  No se pudo determinar si el PID de supervisor {sup_pid} sigue vivo (fallo transitorio de tasklist). Se preserva la referencia por seguridad.")
            supervisor_still_alive = True
        else:
            ownership = _supervisor_pid_ownership(sup_pid)
            hb_fresh = _supervisor_heartbeat_is_fresh(state, sup_pid)
            kill_reason = None

            if ownership == "ours":
                kill_reason = "ours"
            elif ownership == "unknown" and hb_fresh:
                kill_reason = "heartbeat"
            elif ownership == "foreign" and hb_fresh:
                # Contradictory: WMI says this PID is a DIFFERENT process, yet a
                # fresh beat claims it is our loop. Someone forged the file or the
                # state is corrupt — refuse (do not kill an identified foreign
                # process, do not disown on a fresh beat).
                print(f"  ⚠️  PID de supervisor {sup_pid} identificado como AJENO por WMI pero con latido fresco — estado contradictorio/corrupto.")
                print("     No se mata (WMI lo identifica como otro proceso) ni se descarta la referencia (el latido dice lo contrario).")
                supervisor_still_alive = True
            elif ownership == "foreign" and _supervisor_heartbeat_beyond_disown(state, sup_pid):
                # C4: WMI positively identified a NON-supervisor process AND the
                # beat is stale beyond the wide disown margin → provably not our
                # loop (the OS reused the PID). Clear the reference WITHOUT killing
                # the innocent process; this is not an error → exit 0.
                print(f"  ℹ️  PID de supervisor rastreado {sup_pid} pertenece ahora a un proceso AJENO (reutilización de PID) y su latido está viejo — descartando la referencia sin matar nada.")
                supervisor_disowned = True
            elif force:
                kill_reason = "force"
            else:
                # Unprovable (unknown+stale, or foreign+stale-but-within-disown)
                # and no --force → do NOT kill. Keep the tracked reference.
                print(f"  ⚠️  No se pudo probar la pertenencia del PID de supervisor rastreado {sup_pid} (sigue vivo).")
                print("     Corré 'python scripts/supervisor.py stop --force' para matarlo igual.")
                supervisor_still_alive = True

            if kill_reason == "ours":
                _kill_pid(sup_pid)
                print(f"  Supervisor (PID {sup_pid}) terminado.")
            elif kill_reason == "heartbeat":
                _kill_pid(sup_pid)
                print(f"  Supervisor (PID {sup_pid}) terminado (identificado por latido fresco porque los metadatos del proceso no estaban disponibles).")
            elif kill_reason == "force":
                _kill_pid(sup_pid)
                print(f"  Supervisor (PID {sup_pid}) terminado con --force (no se pudo probar la pertenencia).")

            # taskkill /F is not instantaneous — poll briefly to confirm the loop
            # actually died before deciding whether to clear its reference.
            if kill_reason is not None:
                if _poll_pid_dead(sup_pid, max_wait_s=5.0, interval_s=0.25):
                    print(f"  Supervisor (PID {sup_pid}) confirmado detenido.")
                else:
                    print(f"  ⚠️  El PID de supervisor {sup_pid} sigue vivo tras el intento de kill.")
                    supervisor_still_alive = True

    # Cazar backends huérfanos: MOVED arriba (CS-02b hardening F3) — el barrido
    # cooperativo corre ANTES del teardown global y un huérfano inparable
    # aborta todo el stop.

    # State clears. backend_pid/frontend_pid/cooldown were already cleared on the
    # reloaded dict in the C6 block above (the processes were terminated, or were
    # untrusted and never ours). Only the supervisor reference is conditional:
    #   - killed & confirmed dead → clear
    #   - disowned (foreign PID reuse + stale beat) → clear, nothing was killed
    #   - still alive / unprovable / liveness unknown → PRESERVE
    # so `status` and the `start` duplicate-instance guard keep seeing a surviving
    # loop, and the non-zero exit below surfaces the "stop that did not stop".
    if not supervisor_still_alive:
        state["supervisor_pid"] = None
        state["supervisor_identity_pid"] = None
        state["supervisor_identity_created"] = None
        state["supervisor_heartbeat_at"] = None
        state["supervisor_heartbeat_pid"] = None
        # C1: stop deliberado y confirmado → marker de clean-shutdown. El
        # watchdog externo lo lee como "el operador lo quiere ABAJO" y no
        # relanza. Lo limpia el próximo start real (_stamp_session_boot).
        state["supervisor_intentionally_stopped"] = True
        state["stopped_at"] = _now_iso()
    _save_state(state)

    if supervisor_disowned:
        print("  ℹ️  Referencia de supervisor descartada (PID reutilizado por otro proceso, sin loop propio vivo).")

    if supervisor_still_alive:
        print("  ⚠️  El loop del supervisor sigue vivo — el estado rastreado se preservó.")
        # Non-zero exit surfaces the "stop that did not stop" to the operator
        # (and to any wrapping script), AFTER state was saved and the summary
        # printed so nothing is skipped.
        sys.exit(1)
    print("Todo detenido.")
    return 0


# ── Entry point ───────────────────────────────────────────────────────────────
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Supervisor RTB-Flow v1.0 — mantiene backend, frontend y HFRecorder 24/7",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    start_p = sub.add_parser("start", help="Inicia el supervisor")
    start_p.add_argument(
        "--daemon", action="store_true",
        help="Ejecutar en background (proceso desacoplado, Windows)"
    )

    start_p.add_argument("--split", action="store_true", help="Separar rutas Lab del backend Data")
    start_p.add_argument("--no-wait", action="store_true", help="No esperar la confirmación de arranque en modo daemon")

    sub.add_parser("status", help="Estado del supervisor, backend, frontend y recorder")

    log_p = sub.add_parser("log", help="Ver las últimas N líneas del log")
    log_p.add_argument("--lines", type=int, default=50, metavar="N")

    stop_p = sub.add_parser("stop", help="Detener todo: exit 0 confirmado, exit 1 si se rechaza o no se confirma")
    stop_p.add_argument(
        "--force", action="store_true",
        help="NUNCA fuerza la parada del backend (esa vía es SOLO cooperativa): "
             "permite INTENTAR la parada cooperativa de backends huérfanos del "
             "proyecto cuyo recorder no se pudo flushear (puerto 8000 ocupado por "
             "un PID no confiable — puede perder el buffer L2) Y fuerza el kill del "
             "loop del supervisor rastreado cuando ni la línea de comandos ni el "
             "latido lo confirman"
    )

    clear_l2_p = sub.add_parser(
        "clear-l2-marker",
        help="Limpia el writer marker huérfano del L2RawRecorder (sibling-clone zombie) — "
             "sin --force nunca borra uno cuyo PID sigue vivo o cuya liveness es indeterminada",
    )
    clear_l2_p.add_argument(
        "--force", action="store_true",
        help="Override manual DELIBERADO: borra el marker sin verificar liveness. Solo tras "
             "confirmar a mano que ningún writer está grabando (PID reciclado, tasklist roto).",
    )

    clear_hf_p = sub.add_parser(
        "clear-hf-marker",
        help="Limpia el writer marker huérfano del DepthHFRecorder — espejo de clear-l2-marker",
    )
    clear_hf_p.add_argument(
        "--force", action="store_true",
        help="Override manual DELIBERADO: borra el marker sin verificar liveness. Solo tras "
             "confirmar a mano que ningún writer está grabando (PID reciclado, tasklist roto).",
    )

    args = parser.parse_args()

    if args.command == "start":
        cmd_start(daemon=getattr(args, "daemon", False), split=getattr(args, "split", False),
                  **({"wait": False} if args.no_wait else {}))
    elif args.command == "status":
        cmd_status()
    elif args.command == "log":
        cmd_log(lines=args.lines)
    elif args.command == "stop":
        raise SystemExit(cmd_stop(force=getattr(args, "force", False)))
    elif args.command == "clear-l2-marker":
        cmd_clear_l2_marker(force=getattr(args, "force", False))
    elif args.command == "clear-hf-marker":
        cmd_clear_hf_marker(force=getattr(args, "force", False))


if __name__ == "__main__":
    main()
