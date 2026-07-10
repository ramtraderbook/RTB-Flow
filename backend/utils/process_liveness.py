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


def _pid_liveness_windows(pid: int, timeout_s: float = DEFAULT_PROBE_TIMEOUT_S) -> bool | None:
    """Sonda Windows vía ``tasklist /FI "PID eq N" /NH /FO CSV``.

    - rc != 0 o excepción ⇒ None (indeterminado, NUNCA "muerto").
    - rc == 0 sin filas CSV (tasklist imprime una línea informativa cuando el
      filtro no matchea, no un error) ⇒ False (ausencia confirmada).
    - Match EXACTO por campo PID del CSV — no substring del stdout (un PID
      corto no debe matchear dentro de un PID más largo ni de otra columna).
    """
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
            capture_output=True, text=True, timeout=timeout_s,
        )
    except Exception as exc:
        logger.debug("tasklist falló para PID %d: %s", pid, exc)
        return None
    if result.returncode != 0:
        logger.debug(
            "tasklist devolvió rc=%s para PID %d — liveness indeterminada",
            result.returncode, pid,
        )
        return None
    target = str(pid)
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith('"'):
            continue  # línea informativa "INFO: No tasks..." o vacía
        try:
            row = next(csv.reader(io.StringIO(line)))
        except (StopIteration, csv.Error):
            continue
        if len(row) >= 2 and row[1].strip() == target:
            return True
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
    if _IS_WINDOWS:
        return _pid_liveness_windows(pid, timeout_s=timeout_s)
    return _pid_liveness_posix(pid)


async def pid_liveness_async(pid: int, timeout_s: float = DEFAULT_PROBE_TIMEOUT_S) -> bool | None:
    """Wrapper async: corre la sonda sync off-loop (``asyncio.to_thread``)."""
    return await asyncio.to_thread(pid_liveness, pid, timeout_s)
