"""
GeneratorWorkerManual — Subprocess entrypoint para runs manuales (mode='manual').

Se ejecuta en un proceso separado para aislar el backtest del event loop
del backend principal, evitando que precise/full backtests bloqueen el scheduler.

Uso:
    python -m backend.generator.worker_manual <run_id> [--db-path PATH] [--data-dir PATH]

El worker:
  1. Abre la DB SQLite con aiosqlite (acceso directo, sin FastAPI).
  2. Lee la config del run persistida en generator_runs.config_json.
  3. Reconstruye un GeneratorConfig para mode='manual'.
  4. Ejecuta GeneratorEngine.run(config).
  5. Sobrescribe result.run_id con el run_id anticipado (bug fix: engine genera
     internamente su propio id y lo ignoramos).
  6. Persiste el resultado via GeneratorStorage.save_run().
  7. Sondea stop_requested cada POLL_INTERVAL segundos para detención cooperativa.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timezone

# Asegurar que el directorio raíz del proyecto esté en sys.path
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("generator.worker_manual")


def _silence_noisy_loggers() -> None:
    """Suprime loggers de alta frecuencia que spamearían el log del worker."""
    noisy = [
        "signals.trigger_evaluator",
        "signals.signal_logger",
        "signals.exit_manager",
        "signals.engine",
        "signals.market_mode",
        "signals.context_evaluator",
        "signals.strategy_loader",
        # backtest.replay y backtest.simulator se mantienen en INFO: son la
        # única fuente de progreso ("Procesando YYYY-MM-DD" y "seg=N | Capital")
        # y sin ellos no se puede diagnosticar si el worker se cuelga.
        "backend.indicators.orderflow.footprint",
        "backend.indicators.orderflow",
        # backend.indicators.general también se mantiene a nivel default (INFO)
        # para permitir el log [MODULE30-TIMING] cuando se activa el profiling
        # con RTB_GENERAL_TIMING_INFO=1. Sin esto las métricas no salen.
    ]
    for name in noisy:
        logging.getLogger(name).setLevel(logging.ERROR)


# ── Helpers de DB directa ─────────────────────────────────────────────────────

async def _open_db(db_path: str):
    """Abre la conexión aiosqlite con WAL y busy_timeout."""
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


async def _mark_run_failed(conn, run_id: str, error_msg: str) -> None:
    """Marca el run como fallido en la DB."""
    now = datetime.now(timezone.utc).isoformat()
    try:
        await conn.execute(
            """
            UPDATE generator_runs
               SET status = 'error', error_message = ?, completed_at = ?, updated_at = ?
             WHERE run_id = ?
            """,
            (error_msg[:2000], now, now, run_id),
        )
        await conn.commit()
    except Exception as exc:
        logger.error("Error marcando run fallido: %s", exc)


# ── Reconstruir GeneratorConfig desde la fila de DB ──────────────────────────

def _build_generator_config_from_row(row: dict):
    """Reconstruye un GeneratorConfig mode='manual' desde la fila de DB.

    La config persiste en config_json. Los campos claves son:
      - manual_yaml: el YAML de la estrategia
      - date_from / date_to
      - initial_capital, leverage, slippage_pct, taker_fee, maker_fee
      - mode: siempre 'manual' para este worker
    """
    from backend.generator.models import CombinatorConfig, GeneratorConfig

    try:
        config_payload = json.loads(row.get("config_json") or "{}")
    except Exception:
        config_payload = {}

    manual_yaml = config_payload.get("manual_yaml") or ""
    combinator_payload = config_payload.get("combinator") or {}

    combinator = CombinatorConfig(
        modules=combinator_payload.get("modules", ["orderflow", "depth", "general"]),
        num_indicators=tuple(combinator_payload.get("num_indicators", [2, 3])),
        direction=combinator_payload.get("direction", "LONG"),
        timeframes=combinator_payload.get("timeframes", ["5m", "15m"]),
        allowed_market_modes=combinator_payload.get("allowed_market_modes", ["TRENDING_BULLISH", "RANGE"]),
        backtest_mode=combinator_payload.get("backtest_mode", "precise"),
        sl_range=tuple(combinator_payload.get("sl_range", [0.3, 0.8])),
        sl_step=float(combinator_payload.get("sl_step", 0.1)),
        tp_type=combinator_payload.get("tp_type", "rr_ratio"),
        tp1_range=tuple(combinator_payload.get("tp1_range", [1.0, 2.0])),
        tp2_range=tuple(combinator_payload.get("tp2_range", [2.0, 3.5])),
        max_hold_range=tuple(combinator_payload.get("max_hold_range", [1200, 3600])),
        trailing_enabled=bool(combinator_payload.get("trailing_enabled", True)),
        trailing_type=combinator_payload.get("trailing_type", "structure"),
        max_strategies=int(combinator_payload.get("max_strategies", 50)),
        sizing_mode=combinator_payload.get("sizing_mode", "convergence"),
        base_pct=float(combinator_payload.get("base_pct", 1.0)),
        per_extra_optional=float(combinator_payload.get("per_extra_optional", 0.25)),
        max_pct=float(combinator_payload.get("max_pct", 2.5)),
        fixed_usd_amount=float(combinator_payload.get("fixed_usd_amount", 100.0)),
    )

    return GeneratorConfig(
        mode="manual",
        manual_yaml=manual_yaml,
        combinator=combinator,
        date_from=config_payload.get("date_from", row.get("date_from", "2026-01-01")),
        date_to=config_payload.get("date_to", row.get("date_to", "2026-03-10")),
        initial_capital=float(config_payload.get("initial_capital", row.get("initial_capital", 500.0) or 500.0)),
        leverage=int(config_payload.get("leverage", row.get("leverage", 5) or 5)),
        slippage_pct=float(config_payload.get("slippage_pct", 0.01)),
        taker_fee=float(config_payload.get("taker_fee", 0.00055)),
        maker_fee=float(config_payload.get("maker_fee", 0.00020)),
        # Filtros permisivos para modo manual
        min_profit_factor=0.0,
        max_drawdown_pct=100.0,
        min_trades=0,
        min_win_rate=0.0,
        max_consecutive_losses=9999,
        min_avg_trade_pnl=-9999.0,
        max_stagnation_pct=100.0,
    )


# ── Punto de entrada principal ────────────────────────────────────────────────

async def _run(run_id: str, db_path: str, data_dir: str) -> None:
    """Lógica principal del worker manual."""
    _silence_noisy_loggers()

    logger.info(
        "WorkerManual iniciado — run_id=%s db=%s data_dir=%s",
        run_id, db_path, data_dir,
    )

    conn = await _open_db(db_path)

    try:
        # 1. Leer fila del run
        row = await _fetch_run_row(conn, run_id)
        if row is None:
            logger.error("Run %s no encontrado en la DB. Abortando.", run_id)
            return

        # 2. Reconstruir GeneratorConfig desde config_json
        config = _build_generator_config_from_row(row)

        if not config.manual_yaml:
            logger.error("Run %s no tiene manual_yaml en config_json. Abortando.", run_id)
            await _mark_run_failed(conn, run_id, "manual_yaml vacío en config_json")
            return

        # 3. Marcar run como in_progress
        now = datetime.now(timezone.utc).isoformat()
        await conn.execute(
            "UPDATE generator_runs SET status = 'in_progress', updated_at = ? WHERE run_id = ?",
            (now, run_id),
        )
        await conn.commit()

        # 4. Construir GeneratorStorage reutilizando la conexión abierta
        from backend.storage.database import Database
        db_wrapper = Database(db_path=db_path)
        db_wrapper._conn = conn  # reusar la conexión ya abierta

        from backend.generator.storage import GeneratorStorage
        storage = GeneratorStorage(db_wrapper)
        # No llamamos initialize() — la DB ya fue migrada por el backend principal

        # 5. Construir engine sin ws_manager
        from backend.backtest.replay import BacktestReplay
        from backend.generator.engine import GeneratorEngine

        replay = BacktestReplay()
        registry, _, _ = replay._setup_modules()

        engine = GeneratorEngine(data_dir=data_dir, indicator_registry=registry)

        # 6. Watcher cooperativo: sondea stop_requested cada POLL_INTERVAL segundos
        POLL_INTERVAL = 5.0
        _watcher_running = True

        async def _db_watcher() -> None:
            """Tarea independiente que sondea stop_requested en DB."""
            while _watcher_running:
                try:
                    if await _check_stop_requested(conn, run_id):
                        logger.info(
                            "WorkerManual watcher: stop_requested detectado — solicitando stop al engine"
                        )
                        engine.request_stop()
                        return
                except Exception as exc:
                    logger.warning("WorkerManual watcher: error sondeando DB: %s", exc)
                await asyncio.sleep(POLL_INTERVAL)

        watcher_task = asyncio.create_task(_db_watcher())

        # 7. Ejecutar el backtest manual
        logger.info("Iniciando engine.run(mode=manual) para %s", run_id)
        try:
            result = await engine.run(config)
        finally:
            _watcher_running = False
            watcher_task.cancel()
            try:
                await watcher_task
            except asyncio.CancelledError:
                pass

        # 8. Corregir run_id: engine.run() genera su propio id internamente;
        #    sobreescribir con el anticipated para que el frontend pueda
        #    hacer polling con el id que recibió del POST /run-manual.
        if result.run_id != run_id:
            logger.info(
                "WorkerManual: reasignando result.run_id de '%s' a '%s'",
                result.run_id, run_id,
            )
            result.run_id = run_id

        # 9. Persistir resultado en DB
        await storage.save_run(result)

        logger.info(
            "WorkerManual completado — run_id=%s status=%s passed=%d/%d",
            run_id, result.status, result.total_passed, result.total_tested,
        )

    except Exception as exc:
        logger.exception("WorkerManual error para run %s: %s", run_id, exc)
        try:
            await _mark_run_failed(conn, run_id, str(exc))
        except Exception:
            pass
    finally:
        try:
            await conn.close()
        except Exception:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="RTB-Flow Manual Generator Worker")
    parser.add_argument("run_id", help="run_id del manual run a ejecutar")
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
    args = parser.parse_args()

    asyncio.run(_run(args.run_id, args.db_path, args.data_dir))


if __name__ == "__main__":
    main()
