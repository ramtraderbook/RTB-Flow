"""
GeneratorWorker — Subprocess entrypoint para LLM runs.

Se ejecuta en un proceso separado para aislar el backtest/evaluation
del event loop del backend principal.

Uso:
    python -m backend.generator.worker <run_id> [--db-path PATH] [--data-dir PATH]

El worker:
  1. Abre la DB SQLite con aiosqlite (acceso directo, sin FastAPI).
  2. Reconstruye LLMRunConfig y DesignerConfig desde la DB.
  3. Ejecuta el loop GeneratorEngine.run_llm().
  4. Persiste resultados directamente en la DB.
  5. Sondea la columna stop_requested para detención cooperativa.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any

# Asegurar que el directorio raíz del proyecto esté en sys.path
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("generator.worker")


def _silence_noisy_loggers() -> None:
    """Suprime loggers de alta frecuencia que spamearían el archivo de log del worker.

    Los módulos de backtest/señales emiten mensajes INFO por cada barra, trade
    o evaluación de señal. En un run de 70 días × backtest modo precise estos
    pueden sumar decenas de miles de líneas y ocultar lo que realmente importa.
    Se bajan a WARNING para mantener solo errores reales.
    """
    noisy = [
        "signals.trigger_evaluator",
        "signals.signal_logger",
        "signals.exit_manager",
        "signals.engine",
        "signals.market_mode",
        "signals.context_evaluator",
        "signals.strategy_loader",
        "backtest.replay",
        "backtest.simulator",
        "backend.indicators.orderflow.footprint",
        "backend.indicators.orderflow",
        "backend.indicators.general",
        "backend.indicators.general.module",
    ]
    for name in noisy:
        logging.getLogger(name).setLevel(logging.ERROR)


# ── Helpers de DB directa (sin Database wrapper async) ───────────────────────

async def _open_db(db_path: str):
    """Abre la conexión aiosqlite y habilita WAL."""
    import aiosqlite
    conn = await aiosqlite.connect(db_path)
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute("PRAGMA busy_timeout=10000;")  # 10s espera si hay lock
    conn.row_factory = aiosqlite.Row
    return conn


async def _fetch_run_row(conn, run_id: str) -> dict | None:
    """Lee la fila completa de generator_runs para el run_id."""
    async with conn.execute(
        "SELECT * FROM generator_runs WHERE run_id = ?", (run_id,)
    ) as cur:
        row = await cur.fetchone()
        if row is None:
            return None
        cols = [d[0] for d in cur.description]
        return dict(zip(cols, row))


async def _check_stop_requested(conn, run_id: str) -> bool:
    """Lee stop_requested desde la DB. Retorna True si se solicitó detención."""
    try:
        async with conn.execute(
            "SELECT stop_requested FROM generator_runs WHERE run_id = ?", (run_id,)
        ) as cur:
            row = await cur.fetchone()
            if row:
                return bool(row[0])
    except Exception:
        pass
    return False


async def _check_pause_requested(conn, run_id: str) -> bool:
    """Lee pause_requested desde la DB. Retorna True si se solicitó pausa."""
    try:
        async with conn.execute(
            "SELECT pause_requested FROM generator_runs WHERE run_id = ?", (run_id,)
        ) as cur:
            row = await cur.fetchone()
            if row:
                return bool(row[0])
    except Exception:
        pass
    return False


async def _mark_run_failed(conn, run_id: str, error_msg: str, *, worker_nonce: str | None = None) -> None:
    """Marca el run como fallido en la DB."""
    now = datetime.now(timezone.utc).isoformat()
    try:
        if worker_nonce is None:
            # Legacy unowned workers preserve the original guard behavior, but
            # cannot overwrite a reservation acquired since their last read.
            condition = "worker_nonce IS NULL AND COALESCE(worker_handshake, 0) = 0 AND run_id = ?"
            owner_params = (run_id,)
        else:
            condition = "worker_nonce = ? AND status IN (?, ?) AND run_id = ?"
            owner_params = (worker_nonce, 'in_progress', 'running', run_id)
        await conn.execute(
            """
            UPDATE generator_runs
               SET status = 'error', error_message = ?, completed_at = ?, updated_at = ?
             WHERE """ + condition,
            (error_msg[:2000], now, now, *owner_params),
        )
        await conn.commit()
    except Exception as exc:
        logger.error("Error marcando run fallido: %s", exc)


# ── Punto de entrada principal ────────────────────────────────────────────────

async def _run(run_id: str, db_path: str, data_dir: str, worker_nonce: str | None = None) -> None:
    """Lógica principal del worker."""
    # Suprimir loggers de alta frecuencia antes de cualquier import pesado
    _silence_noisy_loggers()

    logger.info("Worker iniciado — run_id=%s db=%s data_dir=%s", run_id, db_path, data_dir)

    # 1. Conectar DB
    conn = await _open_db(db_path)

    lease = None
    may_mark_failed = False
    try:
        # A managed worker must hold its unique lease before publishing its handshake.
        row = await _fetch_run_row(conn, run_id)
        if row is not None and row.get('worker_nonce'):
            if worker_nonce != row['worker_nonce']:
                logger.error('Worker ownership mismatch for %s', run_id)
                return
            from backend.generator.run_recovery import create_lease
            lease = create_lease(db_path, worker_nonce)
            may_mark_failed = True
            from backend.storage.database import Database
            from backend.generator.storage import GeneratorStorage
            handshake_db = Database(db_path=db_path)
            handshake_db._conn = conn
            if not await GeneratorStorage(handshake_db).record_worker_handshake(run_id, worker_nonce):
                raise RuntimeError('Worker handshake rejected')
        elif worker_nonce:
            logger.error('Worker reservation missing for %s', run_id)
            return
        may_mark_failed = True
        # 2. Leer fila del run
        row = await _fetch_run_row(conn, run_id)
        if row is None:
            logger.error("Run %s no encontrado en la DB. Abortando.", run_id)
            return

        # 3. Reconstruir LLMRunConfig desde la fila
        from backend.generator.models import LLMRunConfig
        run_config = LLMRunConfig.from_db_row(row)

        # 4. Reconstruir DesignerConfig desde config_json
        from backend.generator.llm_designer.models import DesignerConfig
        from backend.generator.features import GeneratorFeatures
        # Defaults set before the try so a corrupt config_json never leaves
        # use_nautilus undefined (would NameError at the run_llm call below).
        # Nautilus is the default engine (mirrors the API/UI default).
        use_nautilus = True
        designer_payload = {}
        try:
            config_payload = json.loads(row.get("config_json") or "{}")
            use_nautilus = bool(config_payload.get("use_nautilus", True))
            designer_payload = config_payload.get("designer", {})
        except Exception:
            logger.warning(
                "config_json ilegible para run %s — usando defaults (use_nautilus=True)", run_id
            )

        try:
            feature_payload = designer_payload.get('features', {})
            if not isinstance(feature_payload, dict):
                raise ValueError('features must be a mapping')
            features = GeneratorFeatures.from_mapping(feature_payload)
        except ValueError as exc:
            logger.warning('Invalid persisted features for run %s; defaults OFF: %s', run_id, exc)
            features = GeneratorFeatures()

        designer_config = DesignerConfig(
            provider=designer_payload.get("provider", "anthropic"),
            model=designer_payload.get("model"),
            temperature=float(designer_payload.get("temperature", 0.7)),
            # M-4: reconstruir el override manual de temperatura (antes se ignoraba).
            temperature_override=bool(designer_payload.get("temperature_override", False)),
            max_tokens=int(designer_payload.get("max_tokens", 4096)),
            response_format=designer_payload.get("response_format", "yaml_strategy"),
            target_passed=int(designer_payload.get("target_passed", 1)),
            max_budget_usd=float(designer_payload.get("max_budget_usd", 1.0)),
            max_failures=int(designer_payload.get("max_failures", 12)),
            patience=int(designer_payload.get("patience", 10)),
            dry_run=bool(designer_payload.get("dry_run", False)),
            context_window_budget=float(designer_payload.get("context_window_budget", 0.85)),
            max_context_turns=int(designer_payload.get("max_context_turns", 20)),
            features=features,
            planner_mode=designer_payload.get("planner_mode", "off"),
        )

        # 5. Construir GeneratorStorage apuntando al mismo DB
        from backend.storage.database import Database
        db_wrapper = Database(db_path=db_path)
        db_wrapper._conn = conn  # reusar la conexión ya abierta

        from backend.generator.storage import GeneratorStorage
        storage = GeneratorStorage(db_wrapper)
        # No llamamos initialize() — la DB ya está migrada por el backend principal

        # Request-aware runs may not cross the provider boundary unless their
        # immutable human provenance can be reconstructed and verified.
        strategy_intent = None
        if row.get("request_id"):
            strategy_intent = await storage.get_strategy_intent(run_id)

        # 6b. D5 guard — legacy engine retired. A `generator_runs` row persisted
        # BEFORE this change could still carry use_nautilus=false in config_json.
        # This subprocess has no HTTP context (can't return 400), so the
        # equivalent loud rejection is: mark the run failed with the same
        # retirement message and never call engine.run_llm(use_nautilus=False).
        from backend.generator.engine_policy import (
            LEGACY_ENGINE_RETIRED_MSG,
            is_legacy_engine_requested,
        )
        if is_legacy_engine_requested(use_nautilus):
            logger.error(
                "Run %s persisted with use_nautilus=false — legacy engine retired.",
                run_id,
            )
            # Use the conn-based _mark_run_failed (writes status='error'), NOT
            # storage.mark_run_failed (writes status='failed'). 'error' is a
            # recognized terminal status in stop_run's terminal check and in
            # the frontend's error-state rendering; 'failed' is invisible to
            # both. storage.mark_run_failed stays untouched — it is shared
            # with the LLM completion path.
            await _mark_run_failed(conn, run_id, LEGACY_ENGINE_RETIRED_MSG, worker_nonce=worker_nonce)
            return

        # 6. Marcar el run como in_progress (ya debería estarlo, pero reconfirmar)
        now = datetime.now(timezone.utc).isoformat()
        await conn.execute(
            "UPDATE generator_runs SET status = 'in_progress', updated_at = ? WHERE run_id = ?",
            (now, run_id),
        )
        await conn.commit()

        # 7. Construir engine sin ws_manager (subprocess no tiene acceso)
        from backend.generator.engine import GeneratorEngine
        from backend.registry_bootstrap import build_backtest_registry

        if run_config.backtest_mode == "full":
            # Modo 'full' RETIRADO — fail-loud SIN importar el motor legacy
            # (LB-05: el choke point replay._setup_modules_full() desaparece
            # con la eliminación del motor; el contrato sobrevive acá, misma
            # excepción (RuntimeError) y misma posición (antes de construir
            # el registry). El handler externo de _run lo convierte en
            # _mark_run_failed (status='error', terminal y visible).
            raise RuntimeError(
                "Modo 'full' del backtester legacy RETIRADO: instancia "
                "DepthModule (Módulo 3.2), que corre en wall-clock "
                "(time.monotonic()/time.time() sin guard _backtest_mode) y "
                "produce una salida NO determinística e INFIEL — viola el "
                "contrato de fidelidad del proyecto (ver CLAUDE.md § "
                "'Fidelity Backtester ↔ Live/Paper/Real'). Para señales de "
                "Depth en backtest usá el motor Nautilus (Cribado o Replay "
                "Nautilus, actores DOM/WALLS/STACKING/EXHAUSTION "
                "SCREENING-only) vía scripts/run_backtest_nautilus.py. Ver "
                "docs/BACKTEST_INDICATOR_TIERS.md."
            )
        else:
            registry, _, _ = build_backtest_registry()

        engine = GeneratorEngine(data_dir=data_dir, indicator_registry=registry)

        # 8. Watcher independiente: sondea DB cada 5s sin depender de callbacks.
        # Esto garantiza que stop/pause se detecten incluso durante una llamada LLM
        # larga o un backtest prolongado donde no hay progreso emitido.
        POLL_INTERVAL = 5.0
        _watcher_running = True

        async def _db_watcher() -> None:
            """Tarea independiente que sondea stop_requested y pause_requested."""
            while _watcher_running:
                try:
                    if await _check_stop_requested(conn, run_id):
                        logger.info("Watcher: stop_requested detectado — solicitando stop al engine")
                        engine.request_stop()
                        return  # El engine se detendrá; ya no necesitamos el watcher
                    paused = await _check_pause_requested(conn, run_id)
                    if paused and not engine.is_paused:
                        logger.info("Watcher: pause_requested detectado — pausando engine")
                        engine.request_pause()
                    elif not paused and engine.is_paused:
                        logger.info("Watcher: pause_requested=0 detectado — reanudando engine")
                        engine.request_resume()
                except Exception as exc:
                    logger.warning("Watcher: error sondeando DB: %s", exc)
                await asyncio.sleep(POLL_INTERVAL)

        watcher_task = asyncio.create_task(_db_watcher())

        # 9. Ejecutar el loop
        logger.info("Iniciando run_llm para %s use_nautilus=%s", run_id, use_nautilus)
        try:
            summary = await engine.run_llm(
                run_config,
                designer_config,
                storage,
                use_nautilus=use_nautilus,
                strategy_intent=strategy_intent,
            )
        finally:
            _watcher_running = False
            watcher_task.cancel()
            try:
                await watcher_task
            except asyncio.CancelledError:
                pass

        # 10. Finalizar
        stop_reason_val = summary.stop_reason.value if summary.stop_reason else None
        final_status = "stopped" if stop_reason_val in ("stopped", "error") else "completed"

        completed_at = datetime.now(timezone.utc).isoformat()
        await conn.execute(
            """
            UPDATE generator_runs
               SET status = ?, best_fitness = ?, passed_count = ?,
                   failed_count = ?, stop_reason = ?, completed_at = ?, updated_at = ?
             WHERE run_id = ?
            """,
            (
                final_status,
                summary.best_fitness,
                summary.passed_count,
                summary.failed_count,
                stop_reason_val,
                completed_at,
                completed_at,
                run_id,
            ),
        )
        await conn.commit()
        logger.info(
            "Worker completado — run_id=%s status=%s passed=%d cost=$%.4f",
            run_id, final_status, summary.passed_count, summary.total_cost_usd,
        )

    except Exception as exc:
        logger.exception("Worker error para run %s: %s", run_id, exc)
        if may_mark_failed:
            try:
                await _mark_run_failed(conn, run_id, str(exc), worker_nonce=worker_nonce)
            except Exception:
                pass
    finally:
        if lease is not None:
            terminal = False
            try:
                final_row = await _fetch_run_row(conn, run_id)
                terminal = bool(final_row and final_row.get('worker_nonce') == worker_nonce and
                                final_row.get('status') in ('completed', 'stopped', 'error', 'failed', 'interrupted'))
            except Exception:
                logger.exception('Could not verify terminal state for lease cleanup')
            lease.close()
            if terminal:
                from backend.generator.run_recovery import cleanup_terminal_lease
                await cleanup_terminal_lease(GeneratorStorage(handshake_db), run_id, worker_nonce)
        try:
            await conn.close()
        except Exception:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="RTB-Flow LLM Generator Worker")
    parser.add_argument("run_id", help="run_id del LLM run a ejecutar")
    parser.add_argument(
        "--db-path",
        default=os.environ.get("RTB_DB_PATH", "rtbflow.db"),
        help="Ruta a la DB SQLite (default: rtbflow.db)",
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("RTB_DATA_DIR", "data"),
        help="Directorio de datos (default: data)",
    )
    parser.add_argument('--worker-nonce', default=None, help='Identidad interna del worker reservado por el backend')
    args = parser.parse_args()

    asyncio.run(_run(args.run_id, args.db_path, args.data_dir, args.worker_nonce))


if __name__ == "__main__":
    main()
