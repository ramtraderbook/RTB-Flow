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
import math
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
# Espejo de SUPERVISOR_LOOP_HEARTBEAT_STALE_S en scripts/supervisor.py
# (190s = max(HEALTH_INTERVAL_S*3, BACKEND_COLD_START_WAIT_S + RECORDER_WARM_WAIT_S + 60)
# con los defaults del proyecto). Duplicación deliberada: este script no puede
# importar scripts.supervisor (ver docstring del módulo; además ese módulo
# importa `requests`, no-stdlib). R4b-003: el espejo era un 190 HARDCODEADO,
# pero el supervisor lo calcula desde BACKEND_COLD_START_WAIT_S — un override
# soportado de env de PROCESO (ver CLAUDE.md "presupuestos de arranque"). Si el
# operador ensancha ese presupuesto para un host lento, la ventana churn-safe
# del supervisor crece pero la copia del watchdog quedaba en 190/760 → un
# supervisor legítimamente reiniciándose se clasificaba SUSPECT_STALE y metía
# un ERROR cry-wolf cada ~3 min. Ahora se deriva con la MISMA fórmula, mismos
# defaults, mismo piso y mismo clamp cold>=steady que scripts/supervisor.py.
# Espejos de las constantes involucradas (si cambian allá, cambiar acá):
_HEALTH_INTERVAL_S = 30       # HEALTH_INTERVAL_S
_RECORDER_WARM_WAIT_S = 10    # RECORDER_WARM_WAIT_S
_STARTUP_WAIT_FLOOR_S = 10    # _STARTUP_WAIT_FLOOR_S


def _env_startup_budget(name: str, default: int) -> int:
    """Espejo de scripts/supervisor.py::_env_nonneg_int + _env_startup_budget:
    int no-negativo desde una env var de PROCESO (nunca .env), con default ante
    valor ausente/malformado/negativo, y piso de ``_STARTUP_WAIT_FLOOR_S``."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        value = default
    else:
        try:
            value = int(raw.strip())
        except ValueError:
            value = default
        if value < 0:
            value = default
    return max(value, _STARTUP_WAIT_FLOOR_S)


def _compute_heartbeat_stale_hint_s() -> int:
    """Espejo de la fórmula de SUPERVISOR_LOOP_HEARTBEAT_STALE_S (R4b-003):
    ``max(HEALTH_INTERVAL_S*3, cold + RECORDER_WARM_WAIT_S + 60)`` con
    ``cold = max(BACKEND_COLD_START_WAIT_S, BACKEND_STARTUP_WAIT_S)`` (clamp C9
    del supervisor: cold nunca menor que steady). Pura (solo lee os.environ),
    sin side effects — testeable con env overrides sin recargar el módulo."""
    steady = _env_startup_budget("BACKEND_STARTUP_WAIT_S", 90)
    cold = max(_env_startup_budget("BACKEND_COLD_START_WAIT_S", 120), steady)
    return max(_HEALTH_INTERVAL_S * 3, cold + _RECORDER_WARM_WAIT_S + 60)


# Umbral de logging secundario (nunca de decisión para HEALTHY-wedged, ver
# decide()/run_once()) — 190s con los defaults del proyecto.
HEARTBEAT_STALE_HINT_S = _compute_heartbeat_stale_hint_s()
# C2: espejo de SUPERVISOR_DISOWN_STALE_S (= SUPERVISOR_LOOP_HEARTBEAT_STALE_S*4)
# de scripts/supervisor.py. Un latido más viejo que ESTE margen (mucho más ancho
# que el churn normal de un restart) junto a un PID "vivo" es la firma de un PID
# reciclado por otro python o de un loop colgado hace rato — ver decide().
HEARTBEAT_DISOWN_STALE_S = HEARTBEAT_STALE_HINT_S * 4
# C2: el supervisor SIEMPRE corre bajo python (spawneado vía sys.executable /
# `python scripts/supervisor.py start`). Un PID rastreado cuya imagen tasklist
# NO es python es probadamente OTRO proceso (reuso de PID tras reboot/outage).
PYTHON_IMAGE_NAMES = ("python.exe", "pythonw.exe")
# W4: tras N pasadas consecutivas REFUSE_INDETERMINATE se escala a ERROR
# (~15 min con el tick de 3 min del Scheduled Task). Nunca se lanza a ciegas.
INDETERMINATE_ESCALATE_AFTER = 5
INDETERMINATE_COUNT_PATH = LOGS_DIR / "watchdog_indeterminate.count"
DETACHED_PROCESS = 0x00000008  # mismo recipe que cmd_start --daemon
CREATE_NEW_PROCESS_GROUP = 0x00000200
# Sin esto, cada sonda tasklist (cada _HEALTH_INTERVAL_S) abre una consola
# nueva, porque el watchdog corre DETACHED y no tiene consola propia.
CREATE_NO_WINDOW = 0x08000000

# W5: sentinel para "el state file EXISTE pero no se pudo leer/parsear".
# Distinto de None (= no existe → primer arranque genuino): un archivo presente
# pero ilegible puede pertenecer a un supervisor VIVO → indeterminación, nunca
# un lanzamiento ciego. (Cubre también el JSON corrupto: _save_state escribe
# atómico vía os.replace, así que un archivo corrupto es anómalo — fail-closed.)
STATE_UNREADABLE = object()

# Decisiones de decide()
LAUNCH_NO_STATE = "LAUNCH_NO_STATE"
HEALTHY = "HEALTHY"
LAUNCH = "LAUNCH"
REFUSE_INDETERMINATE = "REFUSE_INDETERMINATE"
# C1: el operador detuvo el stack a propósito (marker en el state file) y no
# hay supervisor vivo → NO relanzar. Un `start` real limpia el marker.
STOPPED_INTENTIONALLY = "STOPPED_INTENTIONALLY"
# C2: el PID rastreado está vivo pero su imagen NO es python → probadamente
# ajeno (reuso de PID) → relanzar (no se mata nada, solo se deja de esperar).
LAUNCH_FOREIGN_PID = "LAUNCH_FOREIGN_PID"
# C2: PID vivo con imagen python pero latido fósil (más allá del margen de
# disown) — puede ser otro python con el PID reciclado o un loop colgado.
# No se puede PROBAR que es ajeno → no se lanza (split-brain risk) pero se
# escala fuerte (ERROR) para que un operador intervenga.
SUSPECT_STALE = "SUSPECT_STALE"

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
def _pid_liveness_probe(pid: int) -> tuple[bool | None, str | None]:
    """Sonda tri-estado Windows-only vía ``tasklist``, con identidad de imagen.

    Returns:
        (True, image)  — el PID está presente; ``image`` es el nombre de imagen
                         (campo 0 de la MISMA fila CSV de tasklist — C2: antes
                         se descartaba y un PID reciclado por otro proceso se
                         leía como "supervisor sano" para siempre).
        (False, None)  — el PID está CONFIRMADO ausente (``tasklist`` corrió
                         limpio con rc 0 y el PID no aparece en la salida).
        (None, None)   — liveness INDETERMINADA: el subprocess lanzó/expiró, o
                         ``tasklist`` devolvió rc != 0. Colapsar esto en
                         "muerto" haría que un glitch transitorio de la
                         herramienta se lea como "proceso caído" y el watchdog
                         lance un SEGUNDO supervisor sobre uno que sigue vivo
                         (split-brain sobre los writer markers de los
                         recorders — data de mercado irrecuperable).

    NOTA de duplicación deliberada (mismo convenio documentado en
    ``scripts/supervisor.py::_pid_liveness`` y en
    ``backend/utils/process_liveness.py``): este script es standalone y
    corre SIN el root del repo en ``sys.path``, así que mantiene su propia
    copia Windows-only en vez de importar ninguna de las otras dos. Semántica
    de liveness ESPEJO: ``tasklist`` con ``/FO CSV`` + match EXACTO por campo
    PID (nunca substring del stdout), y rc 0 con stdout VACÍO ⇒ None. Si
    cambiás la semántica acá, revisá también LAS OTRAS DOS copias (y
    viceversa). La imagen es un EXTRA solo de esta copia (C2)."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        logger.warning("_pid_liveness: PID inválido %r — liveness indeterminada", pid)
        return (None, None)
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
            capture_output=True, timeout=10,
            encoding="oem", errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:
        logger.warning("tasklist falló para PID %d: %s — liveness indeterminada", pid, exc)
        return (None, None)
    if result.returncode != 0:
        logger.warning(
            "tasklist devolvió rc=%s para PID %d — liveness indeterminada",
            result.returncode, pid,
        )
        return (None, None)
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
            image = row[0].strip() or None
            return (True, image)
    if not saw_any_line:
        logger.warning(
            "tasklist rc=0 con stdout vacío para PID %d — liveness indeterminada", pid
        )
        return (None, None)
    return (False, None)


def _pid_liveness(pid: int) -> bool | None:
    """Compat: solo la liveness tri-estado, sin la imagen (mirror del contrato
    de ``scripts/supervisor.py::_pid_liveness``)."""
    return _pid_liveness_probe(pid)[0]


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
def decide(state, now: datetime, pid_liveness) -> str:
    """Decide la acción del watchdog. Pura: sin I/O, sin logging, sin spawnear
    nada — el caller (``run_once``) interpreta el resultado.

    Args:
        state: el ``supervisor_state.json`` parseado (dict), None si el archivo
            no existe, o el sentinel ``STATE_UNREADABLE`` si existe pero no se
            pudo leer/parsear (W5).
        now: instante actual (inyectable para tests).
        pid_liveness: sonda inyectable — puede retornar ``bool | None``
            (contrato legacy, sin identidad) o la tupla
            ``(bool | None, image | None)`` de ``_pid_liveness_probe`` (C2).

    Returns:
        LAUNCH_NO_STATE        — no hay estado → primer arranque de siempre.
                                  Lanzar.
        STOPPED_INTENTIONALLY  — no hay supervisor vivo PERO el operador lo
                                  detuvo a propósito (marker C1 en el estado).
                                  NO relanzar: un `stop` deliberado se queda
                                  abajo hasta un `start` real (que limpia el
                                  marker en ``_stamp_session_boot``).
        HEALTHY                — el PID rastreado está confirmadamente vivo,
                                  con imagen python (o sin identidad conocida)
                                  y con un latido rastreable no-fósil (A2-006:
                                  sin latido parseable NO hay HEALTHY — eso es
                                  SUSPECT_STALE). NO se actúa, aunque el
                                  heartbeat esté algo viejo (un loop
                                  vivo-pero-atascado no es cosa del watchdog
                                  matarlo — eso es del supervisor mismo / de
                                  un operador).
        LAUNCH                 — el PID rastreado está CONFIRMADAMENTE muerto.
                                  Lanzar.
        LAUNCH_FOREIGN_PID     — el PID está "vivo" pero su imagen NO es
                                  python → probadamente NO es el supervisor
                                  (PID reciclado tras reboot/outage). Lanzar
                                  (C2 — jamás se mata nada; solo se deja de
                                  tratar al ocupante como nuestro loop).
        SUSPECT_STALE          — PID vivo con imagen python pero latido más
                                  viejo que el margen de disown, O sin latido
                                  atribuible (ausente/no parseable/de otro pid
                                  — A2-006): no se puede PROBAR que es ajeno
                                  (podría ser un loop colgado nuestro) → no
                                  lanzar, pero el caller escala con ERROR (C2).
        REFUSE_INDETERMINATE   — la liveness no se pudo determinar, o el state
                                  file existe pero es ilegible (W5). Nunca
                                  lanzar a ciegas: mismo espíritu fail-closed
                                  que el gate F1 de ``cmd_start`` (un lanzamiento
                                  ciego podría duplicar el supervisor y pelear
                                  por el puerto 8000 / los writer markers)."""
    if state is STATE_UNREADABLE:
        return REFUSE_INDETERMINATE
    if not state:
        return LAUNCH_NO_STATE
    intentionally_stopped = bool(state.get("supervisor_intentionally_stopped"))
    sup_pid = _coerce_positive_int(state.get("supervisor_pid"))
    if sup_pid is None:
        return STOPPED_INTENTIONALLY if intentionally_stopped else LAUNCH_NO_STATE
    probe_result = pid_liveness(sup_pid)
    if isinstance(probe_result, tuple):
        liveness, image = probe_result
    else:
        liveness, image = probe_result, None
    if liveness is True:
        # C2a: imagen conocida y NO python → el PID fue reciclado por otro
        # proceso; nuestro supervisor está muerto de verdad → relanzar.
        if image is not None and image.lower() not in PYTHON_IMAGE_NAMES:
            return LAUNCH_FOREIGN_PID
        # C2b: python vivo pero latido fósil (más allá del margen de disown,
        # ~4x la ventana churn-safe) → o el PID lo reciclo OTRO python, o el
        # loop lleva colgado muchísimo. No probado ajeno → no lanzar, escalar.
        # A2-006: un latido AUSENTE/no parseable/de otro pid (beat_age None)
        # tampoco es HEALTHY — un supervisor vivo SIEMPRE stampea su heartbeat
        # en _stamp_session_boot y lo refresca cada iteración, así que "python
        # vivo sin latido atribuible" es la firma de un PID reciclado por otro
        # python o de un estado corrupto post-outage. No se puede probar ajeno
        # (no lanzar) ni nuestro (no callar) → SUSPECT_STALE (ERROR fuerte).
        beat_age = _heartbeat_age_s(state, now)
        if beat_age is None or beat_age > HEARTBEAT_DISOWN_STALE_S:
            return SUSPECT_STALE
        return HEALTHY
    if liveness is None:
        return REFUSE_INDETERMINATE
    return STOPPED_INTENTIONALLY if intentionally_stopped else LAUNCH


# ── Estado ──────────────────────────────────────────────────────────────────
def _load_state():
    """Tri-estado (W5): dict = estado leído · None = archivo AUSENTE (primer
    arranque genuino) · STATE_UNREADABLE = archivo presente pero ilegible o
    no parseable (PermissionError transitorio, decode error, JSON corrupto) —
    indeterminación, nunca colapsarlo en "no hay estado" (eso lanzaría a
    ciegas sobre un supervisor posiblemente vivo)."""
    if not STATE_PATH.exists():
        return None
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning(
            "supervisor_state.json existe pero no se pudo leer/parsear (%s) — "
            "estado ILEGIBLE, no ausente", exc,
        )
        return STATE_UNREADABLE


# ── Racha de indeterminación (W4) ────────────────────────────────────────────
def _read_indeterminate_streak() -> int:
    """Lee el contador de pasadas REFUSE_INDETERMINATE consecutivas (sidecar
    junto a watchdog.log). Malformado/ausente ⇒ 0."""
    try:
        return max(0, int(INDETERMINATE_COUNT_PATH.read_text(encoding="utf-8").strip()))
    except Exception:
        return 0


def _bump_indeterminate_streak() -> int:
    """Incrementa y persiste la racha; retorna el valor nuevo. Nunca lanza."""
    streak = _read_indeterminate_streak() + 1
    try:
        INDETERMINATE_COUNT_PATH.write_text(str(streak), encoding="utf-8")
    except OSError:
        pass
    return streak


def _reset_indeterminate_streak() -> None:
    """Corta la racha en cualquier pasada con veredicto determinado."""
    try:
        if INDETERMINATE_COUNT_PATH.exists():
            INDETERMINATE_COUNT_PATH.unlink()
    except OSError:
        pass


# ── Launch lock (anti doble-lanzamiento ENTRE pasadas del watchdog) ──────────
def _acquire_launch_lock() -> bool:
    """Adquiere ``watchdog_launch.lock`` vía ``O_CREAT|O_EXCL`` (atómico).
    Un lock más viejo que ``LOCK_STALE_S`` se considera huérfano (un watchdog
    previo murió sin liberar) y se rompe UNA vez antes de reintentar.

    W1 — alcance HONESTO del lock: protege SOLO contra otra pasada concurrente
    del propio watchdog (p.ej. el trigger de evento y el tick de 3 min
    disparando a la vez, si el ``MultipleInstances=IgnoreNew`` del Scheduled
    Task no alcanzara). Un ``supervisor.py start`` humano NO toma este lock —
    la protección real cross-process contra un doble supervisor es el gate F1
    de ``cmd_start`` (liveness fail-closed del PID rastreado) más los writer
    markers de los recorders."""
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


# Resultados de _clear_foreign_supervisor_ref (A2-001)
CLEAR_OK = "CLEAR_OK"                    # referencia ajena limpiada — seguir con el spawn
CLEAR_PID_CHANGED = "CLEAR_PID_CHANGED"  # el pid del estado YA NO es el sondado — abortar el spawn
CLEAR_FAILED = "CLEAR_FAILED"            # no se pudo escribir — el spawn igual se intenta (el hijo decide)


def _clear_foreign_supervisor_ref(probed_pid: int) -> str:
    """C2a: limpia la referencia ``supervisor_pid`` cuando el PID fue PROBADO
    ajeno (imagen no-python). Sin esto el relanzamiento sería un no-op: el gate
    F1 del hijo (``cmd_start``) vería ese PID "vivo" con la sonda pelada y
    rehusaría arrancar para siempre.

    A2-001 (TOCTOU): el clear se re-verifica contra ``probed_pid`` — el pid que
    la sonda de ``decide()`` vio como ajeno. Si al re-leer el estado el
    ``supervisor_pid`` actual YA NO es ese pid (el ocupante ajeno murió y un
    ``start`` humano concurrente pasó su gate F1 y stampeó un pid fresco),
    limpiar sería pisar un supervisor VIVO recién nacido → split-brain sobre el
    puerto 8000 y los writer markers. En ese caso retorna ``CLEAR_PID_CHANGED``
    y el caller ABORTA también el spawn (la próxima pasada re-evalúa en limpio).

    A2-002: se limpian SOLO ``supervisor_pid`` y ``supervisor_heartbeat_pid``.
    ``supervisor_heartbeat_at`` se PRESERVA a propósito: el gate F1 del hijo
    solo lee ``supervisor_pid``, y ese latido fósil es exactamente la evidencia
    que el ``_boot_detect_and_stamp`` del hijo necesita para detectar y loguear
    el gap de suspensión/outage (H1) — borrarlo cegaría la detección justo en
    el escenario (outage largo/reboot) que produce el PID reciclado.

    Excepción DELIBERADA y acotada al principio "el watchdog nunca escribe el
    state file" (race F6): acá está probado que NO hay supervisor vivo (el
    ocupante del PID no es python) y esta pasada tiene el launch lock — no hay
    boot-stamp de un hijo que pisar todavía. Escribe atómico (tmp + replace),
    mismo convenio que ``_save_state`` del supervisor. Retorna ``CLEAR_FAILED``
    si no se pudo escribir (la pasada igual intenta el spawn; el hijo decidirá)."""
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        current_pid = _coerce_positive_int(state.get("supervisor_pid"))
        if current_pid != probed_pid:
            logger.warning(
                "el supervisor_pid del estado cambió entre la sonda y el clear "
                "(sondado=%s, actual=%s) — otro proceso (¿un `start` humano?) lo "
                "re-stampeó; NO es nuestro para limpiar. Se aborta también el "
                "lanzamiento de esta pasada (se re-evalúa en la próxima).",
                probed_pid, current_pid,
            )
            return CLEAR_PID_CHANGED
        state["supervisor_pid"] = None
        state["supervisor_heartbeat_pid"] = None
        # A2-002: supervisor_heartbeat_at NO se toca (ver docstring).
        tmp_path = STATE_PATH.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp_path, STATE_PATH)
        return CLEAR_OK
    except Exception as exc:
        logger.warning("no se pudo limpiar la referencia ajena del estado: %s", exc)
        return CLEAR_FAILED


# ── Lanzamiento desacoplado ──────────────────────────────────────────────────
_SPLIT_ENV_NAMES = ("RTB_DB_PATH", "RTB_DATA_RESEARCH_INPUTS", "RTB_DATA_AI_INPUTS", "RTB_DATA_ALLOWED_NETWORKS")
SPLIT_L2_CAP_ENV = "DEPTH_L2_RAW_MAX_GB"
_DEFAULT_SPLIT_L2_CAP = "400"  # same default as start_data_split.cmd, in GiB


def split_l2_cap(raw: object) -> str:
    """Normalize the split cap using the recorder's finite, nonnegative float rule."""
    if isinstance(raw, str):
        try:
            cap = float(raw)
            if math.isfinite(cap) and cap >= 0:
                return "0" if cap == 0 else repr(cap).removesuffix(".0")
        except ValueError:
            pass
    if raw is not None:
        logger.warning("Invalid %s for split Data; using %s GiB", SPLIT_L2_CAP_ENV, _DEFAULT_SPLIT_L2_CAP)
    return _DEFAULT_SPLIT_L2_CAP


def _spawn_supervisor(split: bool = False, split_environment: object = None) -> subprocess.Popen:
    """Lanza ``supervisor.py start`` DESACOPLADO de este proceso — mismo
    recipe que ``cmd_start --daemon`` (DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP).
    Crítico: un hijo NORMAL de este watchdog moriría con él en cuanto el
    Scheduled Task termine su ejecución (que es efímera por diseño).

    NO escribe ``supervisor_pid`` en el state file — el propio hijo lo sella
    en su ``_stamp_session_boot()``. Escribirlo acá arriesgaría el race F6
    (el snapshot de ESTE proceso pisando el boot-stamp del hijo si el timing
    se solapa)."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    extra = {}
    if split:
        env = os.environ.copy()
        saved = split_environment if isinstance(split_environment, dict) else {}
        for name in _SPLIT_ENV_NAMES:
            env.pop(name, None)
            if isinstance(saved.get(name), str):
                env[name] = saved[name]
        # A pre-upgrade split state may not have a saved cap. Never fall back
        # to the lower generic recorder default merely because the launcher was bypassed.
        env[SPLIT_L2_CAP_ENV] = split_l2_cap(saved.get(SPLIT_L2_CAP_ENV, env.get(SPLIT_L2_CAP_ENV)))
        extra['env'] = env
    return subprocess.Popen(
        [sys.executable, str(SUPERVISOR_PY), "start"] + (["--split"] if split else []),
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(ROOT_DIR),
        **extra,
    )


# ── Orquestación de una pasada ───────────────────────────────────────────────
def run_once(dry_run: bool = False) -> str:
    """Una pasada completa: decide + (si corresponde) lanza. Nunca lanza
    excepción — cualquier fallo queda logueado y la pasada retorna igual."""
    state = _load_state()
    now = datetime.now(timezone.utc)
    decision = decide(state, now, _pid_liveness_probe)

    is_dict_state = isinstance(state, dict)
    beat_age = _heartbeat_age_s(state, now) if is_dict_state else None
    tracked_pid = _coerce_positive_int(state.get("supervisor_pid")) if is_dict_state else None
    beat_age_str = f"{beat_age:.0f}" if beat_age is not None else "n/a"
    logger.info(
        "TS=%s decision=%s pid=%s beat_age_s=%s",
        now.isoformat(), decision, tracked_pid, beat_age_str,
    )

    # W4: escalar una indeterminación PERSISTENTE (herramienta rota, estado
    # ilegible sostenido) a ERROR fuerte — sin cambiar el fail-closed: jamás
    # se lanza a ciegas por acumulación de pasadas.
    if decision == REFUSE_INDETERMINATE:
        streak = _bump_indeterminate_streak()
        if streak >= INDETERMINATE_ESCALATE_AFTER:
            logger.error(
                "el watchdog no puede determinar el estado del supervisor hace %d "
                "pasadas consecutivas (~%d min) — posible outage SIN recuperación "
                "automática; revisar tasklist/permisos/estado a mano",
                streak, streak * 3,
            )
        return decision
    _reset_indeterminate_streak()

    if decision == STOPPED_INTENTIONALLY:
        # C1: stop deliberado del operador — el marker lo mantiene abajo hasta
        # un `start` real (que lo limpia en _stamp_session_boot).
        logger.info(
            "supervisor detenido INTENCIONALMENTE por el operador (stopped_at=%s) "
            "— no se relanza",
            state.get("stopped_at") if is_dict_state else None,
        )
        return decision

    if decision == SUSPECT_STALE:
        # C2b: vivo como python pero con latido fósil — no probamos que sea
        # ajeno (podría ser nuestro loop colgado: matar/lanzar a ciegas
        # arriesga split-brain), pero tampoco lo tratamos como sano en
        # silencio mientras los recorders no graban.
        logger.error(
            "PID %s figura vivo (imagen python) pero su heartbeat tiene %ss "
            "(n/a = ausente/no parseable/de otro pid — A2-006) — posible PID "
            "reciclado por otro python, loop colgado hace rato o estado corrupto "
            "post-outage. El watchdog NO lanza sobre un python vivo no "
            "identificable: intervención manual requerida "
            "(supervisor.py status / stop / start).",
            tracked_pid, beat_age_str,
        )
        return decision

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
    if decision not in (LAUNCH_NO_STATE, LAUNCH, LAUNCH_FOREIGN_PID):
        return decision

    if decision == LAUNCH_FOREIGN_PID:
        # C2a: probadamente ajeno (imagen no-python) — nuestro supervisor está
        # muerto aunque el PID "exista". Ruido fuerte + relanzamiento normal.
        logger.error(
            "PID rastreado %s está vivo pero NO es python (PID reciclado por otro "
            "proceso) — el supervisor real está muerto; se relanza. Nada se mata.",
            tracked_pid,
        )

    if dry_run:
        logger.info("dry-run: NO se lanza (decision=%s)", decision)
        return decision

    if not _acquire_launch_lock():
        logger.warning(
            "launch lock ocupado (otra pasada del watchdog en curso) — "
            "se omite el lanzamiento esta vez. OJO: este lock NO cubre un "
            "`start` humano (eso lo cubre el gate F1 de cmd_start)."
        )
        return decision

    try:
        if decision == LAUNCH_FOREIGN_PID:
            # C2a: limpiar la referencia ajena ANTES de spawnear — ver
            # _clear_foreign_supervisor_ref (si no, el F1 del hijo rehúsa).
            # A2-001: si el pid cambió entre la sonda y el clear (race con un
            # `start` humano), NO spawnear — sería un segundo supervisor.
            if _clear_foreign_supervisor_ref(tracked_pid) == CLEAR_PID_CHANGED:
                return decision
        proc = _spawn_supervisor(split=True, split_environment=state.get("split_environment")) if is_dict_state and state.get("split_mode") is True else _spawn_supervisor()
        logger.info("supervisor lanzado (PID subprocess=%d) — esperando %ds", proc.pid, POST_SPAWN_WAIT_S)
        time.sleep(POST_SPAWN_WAIT_S)
        reloaded = _load_state()
        new_sup_pid = (
            _coerce_positive_int(reloaded.get("supervisor_pid"))
            if isinstance(reloaded, dict) else None
        )
        # W2: el estado PRE-spawn todavía tiene el pid VIEJO muerto — un
        # "éxito" solo puede declararse con un pid DISTINTO al pre-spawn Y
        # confirmadamente vivo (sonda con identidad C2). Si el hijo crasheó
        # al instante, el pid stale no debe leerse como confirmación.
        new_liveness, new_image = (
            _pid_liveness_probe(new_sup_pid) if new_sup_pid else (None, None)
        )
        is_new = new_sup_pid is not None and new_sup_pid != tracked_pid
        is_alive_python = new_liveness is True and (
            new_image is None or new_image.lower() in PYTHON_IMAGE_NAMES
        )
        if is_new and is_alive_python:
            logger.info(
                "lanzamiento OK — supervisor_pid=%d nuevo y vivo confirmado en el estado",
                new_sup_pid,
            )
        else:
            logger.warning(
                "lanzamiento incierto/fallido — el estado no muestra un supervisor_pid "
                "NUEVO y vivo tras %ds (pid=%s, pre-spawn=%s, liveness=%s). Puede seguir "
                "arrancando; se re-evalúa en la próxima pasada.",
                POST_SPAWN_WAIT_S, new_sup_pid, tracked_pid, new_liveness,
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
