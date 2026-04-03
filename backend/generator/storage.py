"""
GeneratorStorage — Persistencia SQLite para resultados del generador de estrategias.

Tablas:
  - generator_runs:       Un run completo (config, estado, totales)
  - generator_strategies: Estrategias individuales con fitness, YAML y equity curve
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.generator.engine import GeneratorResult
    from backend.storage.database import Database

logger = get_logger(__name__)


CREATE_GENERATOR_RUNS = """
CREATE TABLE IF NOT EXISTS generator_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT UNIQUE NOT NULL,
    status TEXT NOT NULL,
    mode TEXT NOT NULL,
    config_json TEXT NOT NULL,
    total_generated INTEGER DEFAULT 0,
    total_tested INTEGER DEFAULT 0,
    total_passed INTEGER DEFAULT 0,
    total_failed INTEGER DEFAULT 0,
    elapsed_seconds REAL DEFAULT 0,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
"""

CREATE_GENERATOR_STRATEGIES = """
CREATE TABLE IF NOT EXISTS generator_strategies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    strategy_name TEXT NOT NULL,
    direction TEXT NOT NULL,
    yaml_content TEXT NOT NULL,
    fitness_score REAL,
    profit_factor REAL,
    win_rate REAL,
    max_drawdown_pct REAL,
    total_trades INTEGER,
    net_profit REAL,
    ret_dd_ratio REAL,
    stagnation_pct REAL,
    stability REAL,
    sharpe REAL,
    avg_duration_minutes REAL,
    payout_ratio REAL,
    max_consecutive_losses INTEGER,
    passes_filters INTEGER NOT NULL,
    filter_failures TEXT,
    fitness_json TEXT,
    equity_curve_json TEXT,
    created_at TEXT NOT NULL
);
"""

CREATE_GENERATOR_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_gen_runs_run_id ON generator_runs(run_id);",
    "CREATE INDEX IF NOT EXISTS idx_gen_strats_run_id ON generator_strategies(run_id);",
    "CREATE INDEX IF NOT EXISTS idx_gen_strats_fitness ON generator_strategies(fitness_score DESC);",
]


class GeneratorStorage:
    """Persistencia SQLite para runs y estrategias del generador."""

    def __init__(self, db: "Database") -> None:
        self._db = db

    async def initialize(self) -> None:
        """Crea las tablas si no existen."""
        conn = self._db._conn
        assert conn is not None
        for stmt in [CREATE_GENERATOR_RUNS, CREATE_GENERATOR_STRATEGIES]:
            await conn.execute(stmt)
        for idx in CREATE_GENERATOR_INDEXES:
            await conn.execute(idx)
        await conn.commit()
        logger.info("GeneratorStorage: tablas inicializadas")

    async def save_run(self, result: "GeneratorResult") -> int:
        """Guarda un run completo (run + todas las estrategias evaluadas).

        Args:
            result: GeneratorResult del engine.

        Returns:
            ID autogenerado del run en la tabla generator_runs.
        """
        conn = self._db._conn
        assert conn is not None

        now_iso = datetime.now(timezone.utc).isoformat()
        config_json = json.dumps(result.config, default=str)

        cursor = await conn.execute(
            """
            INSERT OR REPLACE INTO generator_runs (
                run_id, status, mode, config_json,
                total_generated, total_tested, total_passed, total_failed,
                elapsed_seconds, created_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                result.run_id,
                result.status,
                result.config.get("mode", "auto"),
                config_json,
                result.total_generated,
                result.total_tested,
                result.total_passed,
                result.total_failed,
                result.elapsed_seconds,
                now_iso,
                now_iso if result.status in ("completed", "stopped", "error") else None,
            ),
        )
        run_db_id = cursor.lastrowid

        # Guardar todas las estrategias evaluadas (all_results)
        rows = []
        for r in result.all_results:
            fitness_d = r.to_dict()
            equity_json = json.dumps(r.equity_curve)
            rows.append((
                result.run_id,
                r.strategy_name,
                r.direction,
                r.yaml_content,
                r.fitness_score,
                r.profit_factor,
                r.win_rate,
                r.max_drawdown_pct,
                r.total_trades,
                r.net_profit,
                r.ret_dd_ratio,
                r.stagnation_pct,
                r.stability,
                r.sharpe,
                r.avg_duration_minutes,
                r.payout_ratio,
                r.max_consecutive_losses,
                1 if r.passes_filters else 0,
                json.dumps(r.filter_failures),
                json.dumps(fitness_d, default=str),
                equity_json,
                now_iso,
            ))

        if rows:
            await conn.executemany(
                """
                INSERT INTO generator_strategies (
                    run_id, strategy_name, direction, yaml_content,
                    fitness_score, profit_factor, win_rate, max_drawdown_pct,
                    total_trades, net_profit, ret_dd_ratio, stagnation_pct,
                    stability, sharpe, avg_duration_minutes, payout_ratio,
                    max_consecutive_losses, passes_filters, filter_failures,
                    fitness_json, equity_curve_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

        await conn.commit()
        logger.info(
            "GeneratorStorage: run %s guardado (id=%d, strategies=%d)",
            result.run_id, run_db_id, len(rows),
        )
        return run_db_id

    async def get_runs(self, limit: int = 20) -> list[dict]:
        """Lista los últimos runs (sin estrategias detalladas)."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """
            SELECT id, run_id, status, mode, total_generated, total_tested,
                   total_passed, total_failed, elapsed_seconds, created_at, completed_at
            FROM generator_runs
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ) as cursor:
            rows = await cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [dict(zip(cols, row)) for row in rows]

    async def get_run_detail(self, run_id: str) -> dict | None:
        """Detalle de un run con lista resumida de estrategias (sin equity curves)."""
        conn = self._db._conn
        assert conn is not None

        async with conn.execute(
            "SELECT * FROM generator_runs WHERE run_id = ?", (run_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cursor.description]
            run = dict(zip(cols, row))

        async with conn.execute(
            """
            SELECT id, strategy_name, direction, fitness_score, profit_factor,
                   win_rate, max_drawdown_pct, total_trades, net_profit,
                   ret_dd_ratio, stagnation_pct, stability, sharpe,
                   avg_duration_minutes, payout_ratio, max_consecutive_losses,
                   passes_filters, filter_failures, created_at
            FROM generator_strategies
            WHERE run_id = ?
            ORDER BY fitness_score DESC
            """,
            (run_id,),
        ) as cursor:
            strat_rows = await cursor.fetchall()
            strat_cols = [d[0] for d in cursor.description]
            run["strategies"] = [dict(zip(strat_cols, r)) for r in strat_rows]

        if run.get("config_json"):
            try:
                run["config"] = json.loads(run["config_json"])
            except Exception:
                run["config"] = {}

        return run

    async def get_strategy_detail(self, strategy_id: int) -> dict | None:
        """Detalle completo de una estrategia individual (incluye equity curve y YAML)."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT * FROM generator_strategies WHERE id = ?", (strategy_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cursor.description]
            result = dict(zip(cols, row))

        # Parsear campos JSON
        for field in ("filter_failures", "fitness_json", "equity_curve_json"):
            if result.get(field):
                try:
                    result[field] = json.loads(result[field])
                except Exception:
                    pass

        return result

    async def get_strategy_yaml(self, strategy_id: int) -> str | None:
        """Retorna solo el YAML de una estrategia (para download)."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT yaml_content FROM generator_strategies WHERE id = ?", (strategy_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None

    async def delete_run(self, run_id: str) -> bool:
        """Elimina un run y todas sus estrategias."""
        conn = self._db._conn
        assert conn is not None

        cursor = await conn.execute(
            "DELETE FROM generator_strategies WHERE run_id = ?", (run_id,)
        )
        strats_deleted = cursor.rowcount

        cursor = await conn.execute(
            "DELETE FROM generator_runs WHERE run_id = ?", (run_id,)
        )
        run_deleted = cursor.rowcount

        await conn.commit()
        logger.info(
            "GeneratorStorage: run %s eliminado (%d estrategias)", run_id, strats_deleted
        )
        return run_deleted > 0

    async def save_strategy_to_production(
        self, strategy_id: int, strategies_dir: str
    ) -> str:
        """Copia el YAML de una estrategia al directorio de producción.

        Args:
            strategy_id: ID de la estrategia en generator_strategies.
            strategies_dir: Directorio destino (ej. backend/signals/strategies/).

        Returns:
            Path del archivo YAML creado.
        """
        conn = self._db._conn
        assert conn is not None

        async with conn.execute(
            "SELECT strategy_name, yaml_content FROM generator_strategies WHERE id = ?",
            (strategy_id,),
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                raise ValueError(f"Estrategia {strategy_id} no encontrada")

        strategy_name, yaml_content = row

        os.makedirs(strategies_dir, exist_ok=True)

        # Sanitizar nombre: solo alfanuméricos, guiones y guiones bajos
        safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in strategy_name)
        filename = f"{safe_name}.yaml"
        path = os.path.join(strategies_dir, filename)

        with open(path, "w", encoding="utf-8") as f:
            f.write(yaml_content)

        logger.info("GeneratorStorage: estrategia %d guardada en %s", strategy_id, path)
        return path
