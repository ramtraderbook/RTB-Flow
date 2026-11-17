"""Watcher de stop/pausa por DB para `auto-run --resume` (mismos flags que escribe la web).

Replica el watcher del worker de la API sin modificarlo: la web marca
`stop_requested`/`pause_requested` en `generator_runs` y este bucle los traduce a
`request_stop`/`request_pause`/`request_resume` del engine. No importa
`backend.generator.worker`: su import ejecuta `logging.basicConfig` y cambiaría el
logging del proceso CLI.
"""
from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)


async def _flag(conn, run_id: str, column: str) -> bool:
    """Lee un flag de control del run (mismo SQL que el worker)."""
    async with conn.execute(f"SELECT {column} FROM generator_runs WHERE run_id = ?", (run_id,)) as cur:
        row = await cur.fetchone()
    return bool(row[0]) if row else False


async def watch_run_control(conn, run_id: str, engine, interval: float = 5.0) -> None:
    """Sondea la DB hasta que se pida stop (y retorna) o la tarea sea cancelada.

    Un error de lectura se registra y no cambia el estado de pausa (no reanuda solo).
    """
    while True:
        try:
            if await _flag(conn, run_id, 'stop_requested'):
                logger.info("Resume watcher: stop_requested — deteniendo el engine")
                engine.request_stop()
                return
            paused = await _flag(conn, run_id, 'pause_requested')
            if paused and not engine.is_paused:
                logger.info("Resume watcher: pause_requested — pausando el engine")
                engine.request_pause()
            elif not paused and engine.is_paused:
                logger.info("Resume watcher: pause_requested=0 — reanudando el engine")
                engine.request_resume()
        except Exception as exc:
            logger.warning("Resume watcher: error sondeando la DB: %s", exc)
        await asyncio.sleep(interval)
