#!/usr/bin/env python3
"""Watchdog externo del supervisor de RTB-Flow (fix H1).

Hallazgo H1 de la auditoría de 15h: cuando el host Windows entra en
SUSPENSIÓN, todo el stack (backend, recorders Y el propio supervisor) muere de
golpe. Nada relanza el supervisor automáticamente — un humano tuvo que
relanzarlo manualmente, perdiendo hasta 6.5h de grabación de mercado
irrecuperable en el peor caso observado.

Este script es el "guardián del guardián": un chequeo stateless de una sola
pasada, pensado para correr como Windows Scheduled Task (ver
``scripts/install_watchdog.ps1``) disparado por arranque + eventos de
resume de Modern Standby (Kernel-Power 107/507) + un tick periódico de
respaldo. Decide si el supervisor sigue vivo y, si no, lo relanza
DESACOPLADO (no como hijo de este proceso — un Scheduled Task es efímero y
un hijo normal moriría con él).

Standalone por diseño: corre SIN el root del repo en ``sys.path`` (Scheduled
Task invoca ``python.exe scripts/supervisor_watchdog.py`` directo), así que
NO puede importar ``backend.*`` — usa solo la librería estándar, igual que
``scripts/supervisor.py``.

Uso:
  python scripts/supervisor_watchdog.py             # chequeo + lanzamiento real
  python scripts/supervisor_watchdog.py --dry-run    # decide + loguea, nunca lanza
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import logging.handlers
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# ── Paths ───────────────────────────────────────────────────────────────────
ROOT_DIR = Path(__file__).resolve().parent.parent
SUPERVISOR_PY = ROOT_DIR / "scripts" / "supervisor.py"

# Mismo convenio que scripts/supervisor.py: override SOLO vía env de PROCESO
# (RTB_SUPERVISOR_LOGS_DIR), NUNCA desde .env — así los tests jamás tocan
# logs/estado de producción, y en producción el watchdog lee EXACTAMENTE el
# mismo supervisor_state.json que el supervisor real escribe.
LOGS_DIR = Path(os.environ.get("RTB_SUPERVISOR_LOGS_DIR") or (ROOT_DIR / "logs"))
STATE_PATH = LOGS_DIR / "supervisor_state.json"
WATCHDOG_LOG_PATH = LOGS_DIR / "watchdog.log"
LAUNCH_LOCK_PATH = LOGS_DIR / "watchdog_launch.lock"

# ── Constantes ──────────────────────────────────────────────────────────────
LOCK_STALE_S = 5 * 60          # un lock más viejo que esto se considera huérfano
POST_SPAWN_WAIT_S = 10         # espera antes de re-probar que el hijo se stampeó
# Mismo valor que SUPERVISOR_LOOP_HEARTBEAT_STALE_S en scripts/supervisor.py
# (190s = max(HEALTH_INTERVAL_S*3, BACKEND_COLD_START_WAIT_S + RECORDER_WARM_WAIT_S + 60)
# con los defaults del proyecto) — reusado acá SOLO como umbral de logging
# secundario (nunca de decisión, ver decide()). Duplicado a propósito: este
# script no puede importar scripts.supervisor (ver docstring del módulo).
HEARTBEAT_STALE_HINT_S = 190
DETACHED_PROCESS = 0x00000008  # mismo recipe que cmd_start --daemon
CREATE_NEW_PROCESS_GROUP = 0x00000200

# Decisiones de decide()
LAUNCH_NO_STATE = "LAUNCH_NO_STATE"
HEALTHY = "HEALTHY"
LAUNCH = "LAUNCH"
REFUSE_INDETERMINATE = "REFUSE_INDETERMINATE"

logger = logging.getLogger("rtb-watchdog")


# ── Logging ─────────────────────────────────────────────────────────────────
def _setup_logging() -> None:
    """Handler único de archivo, auto-rotante ~5MB (append-only, sin stdout —
    el Scheduled Task no tiene consola)."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    fmt = logging.Formatter(
        fmt="%(asctime)s UTC | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    fmt.converter = time.gmtime
    fh = logging.handlers.RotatingFileHandler(
        WATCHDOG_LOG_PATH, maxBytes=5 * 1024 * 1024, backupCount=1, encoding="utf-8",
    )
    fh.setFormatter(fmt)
    logger.addHandler(fh)


# ── Coerción de estado (mirror de scripts/supervisor.py::_coerce_positive_int) ─
def _coerce_positive_int(value: object) -> int | None:
    """Coerce a state-file value to a positive int, else None.

    Mismo contrato que ``scripts/supervisor.py::_coerce_positive_int`` (C12):
    ``supervisor_pid`` viene de JSON y fluye hacia una sonda de liveness — un
    valor no-int o no-positivo se trata como ausente."""
    try:
        pid = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


# ── Sonda tri-estado de liveness (mirror VERBATIM de scripts/supervisor.py) ──
def _pid_liveness(pid: int) -> bool | None:
    """Sonda tri-estado Windows-only vía ``tasklist``.

    Returns:
        True  — el PID está presente (``tasklist`` lo listó).
        False — el PID está CONFIRMADO ausente (``tasklist`` corrió limpio con
                rc 0 y el PID no aparece en la salida).
        None  — liveness INDETERMINADA: el subprocess lanzó/expiró, o
                ``tasklist`` devolvió rc != 0. Colapsar esto en "muerto" haría
                que un glitch transitorio de la herramienta se lea como
                "proceso caído" y el watchdog lance un SEGUNDO supervisor
                sobre uno que sigue vivo (split-brain sobre los writer
                markers de los recorders — data de mercado irrecuperable).

    NOTA de duplicación deliberada (mismo convenio documentado en
    ``scripts/supervisor.py::_pid_liveness`` y en
    ``backend/utils/process_liveness.py``): este script es standalone y
    corre SIN el root del repo en ``sys.path``, así que mantiene su propia
    copia Windows-only en vez de importar ninguna de las otras dos. Semántica
    ESPEJO: ``tasklist`` con ``/FO CSV`` + match EXACTO por campo PID (nunca
    substring del stdout), y rc 0 con stdout VACÍO ⇒ None. Si cambiás la
    semántica acá, revisá también LAS OTRAS DOS copias (y viceversa)."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        logger.warning("_pid_liveness: PID inválido %r — liveness indeterminada", pid)
        return None
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
            capture_output=True, timeout=10,
            encoding="oem", errors="replace",
        )
    except Exception as exc:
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


def _heartbeat_age_s(state: dict, now: datetime) -> float | None:
    """Edad en segundos del heartbeat rastreado, o None si no se puede
    establecer (ausente / malformado / pid mismatch). Solo se usa como dato
    SECUNDARIO de observabilidad — nunca decide el lanzamiento (ver decide())."""
    tracked_pid = _coerce_positive_int(state.get("supervisor_heartbeat_pid"))
    sup_pid = _coerce_positive_int(state.get("supervisor_pid"))
    if tracked_pid is None or sup_pid is None or tracked_pid != sup_pid:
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
    return (now - beat).total_seconds()


# ── Decisión pura ────────────────────────────────────────────────────────────
def decide(state: dict | None, now: datetime, pid_liveness) -> str:
    """Decide la acción del watchdog. Pura: sin I/O, sin logging, sin spawnear
    nada — el caller (``run_once``) interpreta el resultado.

    Args:
        state: el ``supervisor_state.json`` parseado, o None si no existe/no
            se pudo parsear.
        now: instante actual (inyectable para tests).
        pid_liveness: función ``int -> bool | None`` (inyectable para tests —
            nunca invoca ``tasklist`` real en el harness de tests).

    Returns:
        LAUNCH_NO_STATE      — no hay estado (o no parsea) → primer arranque
                                de siempre, o estado corrupto. Lanzar.
        HEALTHY               — el PID rastreado está confirmadamente vivo.
                                 NO se actúa, aunque el heartbeat esté viejo
                                 (un loop vivo-pero-atascado no es cosa del
                                 watchdog matarlo — eso es del supervisor
                                 mismo / de un operador).
        LAUNCH                 — el PID rastreado está CONFIRMADAMENTE muerto.
                                 Lanzar.
        REFUSE_INDETERMINATE   — la liveness no se pudo determinar. Nunca
                                  lanzar a ciegas: mismo espíritu fail-closed
                                  que el gate F1 de ``cmd_start`` (un lanzamiento
                                  ciego podría duplicar el supervisor y pelear
                                  por el puerto 8000 / los writer markers).

    La frescura del heartbeat es un dato SECUNDARIO logueado por el caller —
    la autoridad de lanzamiento es SIEMPRE la liveness del PID, nunca el
    heartbeat por sí solo."""
    if not state:
        return LAUNCH_NO_STATE
    sup_pid = _coerce_positive_int(state.get("supervisor_pid"))
    if sup_pid is None:
        return LAUNCH_NO_STATE
    liveness = pid_liveness(sup_pid)
    if liveness is True:
        return HEALTHY
    if liveness is None:
        return REFUSE_INDETERMINATE
    return LAUNCH


# ── Estado ──────────────────────────────────────────────────────────────────
def _load_state() -> dict | None:
    if not STATE_PATH.exists():
        return None
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


# ── Launch lock (anti split-brain / anti concurrencia con un `start` humano) ─
def _acquire_launch_lock() -> bool:
    """Adquiere ``watchdog_launch.lock`` vía ``O_CREAT|O_EXCL`` (atómico).
    Un lock más viejo que ``LOCK_STALE_S`` se considera huérfano (un watchdog
    previo murió sin liberar) y se rompe UNA vez antes de reintentar."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    if _try_create_lock():
        return True
    if _break_stale_lock():
        return _try_create_lock()
    return False


def _try_create_lock() -> bool:
    try:
        fd = os.open(str(LAUNCH_LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()} {time.time()}")
    except OSError:
        pass
    return True


def _break_stale_lock() -> bool:
    try:
        content = LAUNCH_LOCK_PATH.read_text(encoding="utf-8").strip()
        parts = content.split()
        lock_ts = float(parts[1]) if len(parts) >= 2 else 0.0
    except Exception:
        lock_ts = 0.0
    if time.time() - lock_ts <= LOCK_STALE_S:
        return False
    try:
        LAUNCH_LOCK_PATH.unlink()
    except OSError:
        pass
    return True


def _release_launch_lock() -> None:
    try:
        LAUNCH_LOCK_PATH.unlink()
    except OSError:
        pass


# ── Lanzamiento desacoplado ──────────────────────────────────────────────────
def _spawn_supervisor() -> subprocess.Popen:
    """Lanza ``supervisor.py start`` DESACOPLADO de este proceso — mismo
    recipe que ``cmd_start --daemon`` (DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP).
    Crítico: un hijo NORMAL de este watchdog moriría con él en cuanto el
    Scheduled Task termine su ejecución (que es efímera por diseño).

    NO escribe ``supervisor_pid`` en el state file — el propio hijo lo sella
    en su ``_stamp_session_boot()``. Escribirlo acá arriesgaría el race F6
    (el snapshot de ESTE proceso pisando el boot-stamp del hijo si el timing
    se solapa)."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    return subprocess.Popen(
        [sys.executable, str(SUPERVISOR_PY), "start"],
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(ROOT_DIR),
    )


# ── Orquestación de una pasada ───────────────────────────────────────────────
def run_once(dry_run: bool = False) -> str:
    """Una pasada completa: decide + (si corresponde) lanza. Nunca lanza
    excepción — cualquier fallo queda logueado y la pasada retorna igual."""
    state = _load_state()
    now = datetime.now(timezone.utc)
    decision = decide(state, now, _pid_liveness)

    beat_age = _heartbeat_age_s(state, now) if state else None
    tracked_pid = _coerce_positive_int(state.get("supervisor_pid")) if state else None
    beat_age_str = f"{beat_age:.0f}" if beat_age is not None else "n/a"
    logger.info(
        "TS=%s decision=%s pid=%s beat_age_s=%s",
        now.isoformat(), decision, tracked_pid, beat_age_str,
    )

    if decision == HEALTHY and beat_age is not None and beat_age >= HEARTBEAT_STALE_HINT_S:
        # Dato secundario únicamente — NUNCA cambia la decisión (ver decide()):
        # un loop vivo con un latido muy viejo puede estar wedged, pero matarlo
        # no es tarea del watchdog (mataría un proceso confirmadamente vivo).
        # Solo se avisa fuerte para que un operador lo note.
        logger.warning(
            "PID %s vivo pero el heartbeat tiene %.0fs — posible loop wedged "
            "(el watchdog NO actúa sobre un PID confirmadamente vivo)",
            tracked_pid, beat_age,
        )
    if decision not in (LAUNCH_NO_STATE, LAUNCH):
        return decision

    if dry_run:
        logger.info("dry-run: NO se lanza (decision=%s)", decision)
        return decision

    if not _acquire_launch_lock():
        logger.warning(
            "launch lock ocupado (otro watchdog o un `start` humano en curso) — "
            "se omite el lanzamiento esta pasada"
        )
        return decision

    try:
        proc = _spawn_supervisor()
        logger.info("supervisor lanzado (PID subprocess=%d) — esperando %ds", proc.pid, POST_SPAWN_WAIT_S)
        time.sleep(POST_SPAWN_WAIT_S)
        reloaded = _load_state()
        new_sup_pid = _coerce_positive_int(reloaded.get("supervisor_pid")) if reloaded else None
        if new_sup_pid:
            logger.info("lanzamiento OK — supervisor_pid=%d confirmado en el estado", new_sup_pid)
        else:
            logger.warning(
                "lanzamiento incierto — supervisor_pid no apareció en el estado "
                "tras %ds (puede seguir arrancando; revisar en la próxima pasada)",
                POST_SPAWN_WAIT_S,
            )
    finally:
        _release_launch_lock()

    return decision


def main() -> int:
    parser = argparse.ArgumentParser(description="Watchdog externo del supervisor RTB-Flow (fix H1).")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Decide y loguea, pero nunca lanza (para testear la instalación).",
    )
    args = parser.parse_args()

    _setup_logging()
    try:
        run_once(dry_run=args.dry_run)
    except Exception as exc:  # noqa: BLE001 — el watchdog nunca debe fallar visiblemente
        logger.error("run_once() lanzó una excepción no controlada: %s", exc, exc_info=True)
    return 0  # siempre 0 — un Scheduled Task no debe marcarse "failed" por esto


if __name__ == "__main__":
    sys.exit(main())
