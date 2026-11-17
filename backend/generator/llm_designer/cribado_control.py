"""Parada cooperativa del subprocess de Cribado, separada de task.cancel()."""
from __future__ import annotations

import asyncio
import subprocess
from typing import Any


class CribadoStopped(Exception):
    """El operador detuvo el hijo y su salida ya fue confirmada."""


async def _terminate_and_reap(proc: Any) -> None:
    """No confirmar Stop hasta observar la salida; escalar a kill si hace falta."""
    if proc.poll() is None:
        try:
            proc.terminate()
        except ProcessLookupError:
            pass  # carrera con salida natural; wait confirma el resultado
    try:
        await asyncio.to_thread(proc.wait, timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        await asyncio.to_thread(proc.wait, timeout=5)


async def wait_for_cribado(proc: Any, stop_flag: asyncio.Event) -> int:
    """Sólo la parada cooperativa emite CribadoStopped; cancelación se propaga."""
    try:
        while True:
            if stop_flag.is_set():
                await _terminate_and_reap(proc)
                raise CribadoStopped()
            code = proc.poll()
            if code is not None:
                return code
            await asyncio.sleep(0.1)
    except asyncio.CancelledError:
        # No dejar al hijo vivo al cancelar la tarea del padre.
        await _terminate_and_reap(proc)
        raise
