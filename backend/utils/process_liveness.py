"""Sonda tri-estado y cross-platform de liveness de PIDs.

Contrato (idéntico al de ``scripts/supervisor.py::_pid_liveness``, fix C1):

    True  — PID confirmado presente.
    False — PID confirmado ausente (la sonda corrió limpia y el PID no está).
    None  — INDETERMINADO: la sonda lanzó, expiró o retornó rc != 0.

Colapsar ``None`` en "muerto" es el bug C1: un fallo transitorio de la
herramienta se leería como "proceso muerto" y el caller robaría un writer
marker que quizá sigue vivo (dos writers sobre el mismo árbol parquet —
data de mercado irrecuperable). Los consumidores de data-safety
(``DepthL2RawRecorder.start()``, ``DepthHFRecorder.start()``) deben ser
FAIL-CLOSED: ``None`` ⇒ tratar el marker como ocupado ⇒ rechazar el start.

NOTA de duplicación deliberada: ``scripts/supervisor.py`` mantiene su propia
copia Windows-only (``_pid_liveness``) porque es un script standalone que corre
como ``python scripts/supervisor.py`` SIN el root del repo en ``sys.path`` —
no puede importar ``backend.*`` sin manipular el path, cosa que evita a
propósito. Si cambiás la semántica acá, revisá también la copia del
supervisor (y viceversa).
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import subprocess
import sys

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform.startswith("win") or os.name == "nt"

DEFAULT_PROBE_TIMEOUT_S = 5.0

# W5: presupuesto extra sobre timeout_s para el await del wrapper async. El
# timeout del subprocess solo empieza a contar cuando un worker thread toma la
# sonda — si el executor default está saturado (writes de parquet de ~12s),
# este límite externo evita que start() quede colgado indefinidamente.
ASYNC_PROBE_GRACE_S = 2.0


def _pid_liveness_windows(pid: int, timeout_s: float = DEFAULT_PROBE_TIMEOUT_S) -> bool | None:
    """Sonda Windows vía ``tasklist /FI "PID eq N" /NH /FO CSV``.

    - rc != 0 o excepción ⇒ None (indeterminado, NUNCA "muerto").
    - rc == 0 con línea informativa no-CSV (tasklist imprime "INFO: No
      tasks..." cuando el filtro no matchea, no un error) ⇒ False
      (ausencia confirmada). El texto INFO está localizado, así que se
      reconoce por forma (línea no vacía que no es fila CSV), no por
      contenido — riesgo residual: stdout garbled no-vacío también cae acá.
    - rc == 0 con stdout VACÍO/whitespace ⇒ None (W1): un tasklist sano
      siempre imprime una fila CSV o la línea INFO; stdout vacío es un glitch
      de captura/pipe truncado, NO evidencia de ausencia.
    - Match EXACTO por campo PID del CSV — no substring del stdout (un PID
      corto no debe matchear dentro de un PID más largo ni de otra columna).
    """
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
            capture_output=True, timeout=timeout_s,
            # W1: decodificación explícita — la consola usa el codepage OEM;
            # text=True con el default de locale puede fallar/garblear.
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
        # W1: rc 0 pero stdout vacío — anómalo, no "ausente confirmado".
        logger.warning(
            "tasklist rc=0 con stdout vacío para PID %d — liveness indeterminada", pid
        )
        return None
    return False


def _pid_liveness_posix(pid: int) -> bool | None:
    """Sonda POSIX vía ``os.kill(pid, 0)`` (señal 0 = solo chequeo).

    - Sin excepción ⇒ True (vivo).
    - ``ProcessLookupError`` ⇒ False (ausencia confirmada).
    - ``PermissionError`` ⇒ True (el proceso EXISTE; solo no podemos señalizarlo).
    - Cualquier otra excepción ⇒ None (indeterminado).
    """
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception as exc:
        logger.debug("os.kill(pid, 0) falló para PID %d: %s", pid, exc)
        return None


def pid_liveness(pid: int, timeout_s: float = DEFAULT_PROBE_TIMEOUT_S) -> bool | None:
    """Sonda tri-estado cross-platform. Ver contrato en el docstring del módulo.

    Sincrónica y bloqueante (puede tardar hasta ``timeout_s`` en Windows) —
    usable desde contextos sync (scripts). Desde código async usar
    ``pid_liveness_async`` para no bloquear el event loop.
    """
    # W4 (defensa en profundidad): en POSIX, os.kill(0, 0) sondea el process
    # group entero y os.kill(-1, 0) TODOS los procesos señalizables — un
    # "vivo" sin sentido. int(True) == 1 (PID 1, vivo para siempre) y los
    # floats se truncan. Un PID no-int-positivo nunca es un holder válido ⇒
    # indeterminado (None), que los consumidores fail-closed tratan como
    # "ocupado".
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        logger.warning("pid_liveness: PID inválido %r — liveness indeterminada", pid)
        return None
    if _IS_WINDOWS:
        return _pid_liveness_windows(pid, timeout_s=timeout_s)
    return _pid_liveness_posix(pid)


async def pid_liveness_async(pid: int, timeout_s: float = DEFAULT_PROBE_TIMEOUT_S) -> bool | None:
    """Wrapper async: corre la sonda sync off-loop, con await ACOTADO (W5).

    ``asyncio.to_thread`` usa el executor default, compartido con los writes
    de parquet de los recorders (medidos hasta ~12s) — el ``timeout_s`` del
    subprocess interno solo empieza a contar cuando un worker toma la sonda.
    El ``wait_for`` externo (timeout_s + ASYNC_PROBE_GRACE_S) acota la espera
    total; timeout ⇒ None (fail-closed: indeterminado, nunca "muerto"). Se
    prefirió esto a un executor dedicado para no sumar lifecycle de threads
    por un probe esporádico — el thread abandonado por el cancel es inocuo
    (la sonda es read-only).
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(pid_liveness, pid, timeout_s),
            timeout=timeout_s + ASYNC_PROBE_GRACE_S,
        )
    except (asyncio.TimeoutError, TimeoutError):
        logger.warning(
            "pid_liveness_async: la sonda para PID %r no completó en %.1fs "
            "(executor saturado?) — liveness indeterminada",
            pid, timeout_s + ASYNC_PROBE_GRACE_S,
        )
        return None
