"""
GeneratorStorage — Persistencia SQLite para resultados del generador de estrategias.

Tablas:
  - generator_runs:       Un run completo (config, estado, totales)
  - generator_strategies: Estrategias individuales con fitness, YAML y equity curve
  - llm_iterations:       Metadata por iteración de runs LLM (timing, yaml path, etc.)
  - generator_trades:     Trades individuales cerrados/abiertos por estrategia (v10)

Schema version: PRAGMA user_version
  v0 → tablas originales (combinator)
  v1 → columnas run_type/source en generator_runs, tabla llm_iterations, WAL mode
  v2 → columnas LLM completas en generator_runs y generator_strategies
  v10 → tabla generator_trades con FK a generator_strategies
  v12 → StrategyIntent inmutable + request_id aditivo en generator_runs
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.generator.engine import GeneratorResult
    from backend.generator.models import LLMRunConfig
    from backend.generator.strategy_intent import StrategyIntent, StrategyRequest
    from backend.storage.database import Database

logger = get_logger(__name__)


def production_yaml_stem(strategy_name: str) -> str:
    """Sanitize a Generator strategy name into the filename stem used when it
    is saved to the production strategies directory (only alphanumerics,
    hyphens, and underscores; anything else becomes an underscore).

    This is the SAME sanitization `save_strategy_to_production` applies to
    build `<stem>.yaml`, extracted so callers that need to know the on-disk
    filename stem BEFORE (or without) a save -- e.g. the Gate 6C robustness
    receipt lookup, whose `meta.strategy` field is this sanitized stem, not
    the raw `strategy_name` -- can compute it identically without
    duplicating the sanitization rule.
    """
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in strategy_name)


# ─── Schema versioning ────────────────────────────────────────────────────────

SCHEMA_VERSION = 12


class StrategyIntentConflictError(ValueError):
    """An idempotency key was reused for a different request payload."""

# ─── DDL base (v0) ────────────────────────────────────────────────────────────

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

# ─── DDL generator_trades (v10) ───────────────────────────────────────────────

CREATE_GENERATOR_TRADES = """
CREATE TABLE IF NOT EXISTS generator_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id INTEGER NOT NULL,
    run_id TEXT NOT NULL,
    trade_idx INTEGER NOT NULL,
    trade_id INTEGER,
    strategy_name TEXT,
    direction TEXT NOT NULL,
    entry_time INTEGER NOT NULL,
    entry_price REAL NOT NULL,
    exit_time INTEGER,
    exit_price REAL,
    pnl_gross REAL,
    pnl_net REAL,
    pnl_pct REAL,
    entry_fee REAL,
    exit_fee REAL,
    fees REAL,
    exit_reason TEXT,
    duration_seconds REAL,
    max_favorable REAL,
    max_adverse REAL,
    convergence_score INTEGER,
    market_mode TEXT,
    position_size_usdt REAL,
    leverage INTEGER,
    is_partial INTEGER DEFAULT 0,
    FOREIGN KEY (strategy_id) REFERENCES generator_strategies(id) ON DELETE CASCADE
);
"""

CREATE_GENERATOR_TRADES_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_gen_trades_strategy ON generator_trades(strategy_id);",
    "CREATE INDEX IF NOT EXISTS idx_gen_trades_run ON generator_trades(run_id);",
    "CREATE INDEX IF NOT EXISTS idx_gen_trades_exit_time ON generator_trades(exit_time DESC);",
]

# ─── DDL llm_iterations (v1) ──────────────────────────────────────────────────

CREATE_LLM_ITERATIONS = """
CREATE TABLE IF NOT EXISTS llm_iterations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    iteration INTEGER NOT NULL,
    strategy_name TEXT NOT NULL,
    yaml_path TEXT,
    yaml_content TEXT,
    elapsed_seconds REAL,
    passes_filters INTEGER NOT NULL DEFAULT 0,
    filter_failures TEXT,
    fitness_score REAL,
    profit_factor REAL,
    win_rate REAL,
    max_drawdown_pct REAL,
    total_trades INTEGER,
    net_profit REAL,
    exit_reasons_json TEXT,
    fitness_breakdown_json TEXT,
    created_at TEXT NOT NULL,
    outcome TEXT,
    cost_usd REAL,
    latency_ms REAL,
    tokens_in INTEGER,
    tokens_out INTEGER,
    UNIQUE(run_id, iteration)
);
"""

CREATE_LLM_ITERATIONS_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_llm_iter_run_id ON llm_iterations(run_id);"
)

CREATE_STRATEGY_INTENTS = """
CREATE TABLE IF NOT EXISTS strategy_intents (
    request_id TEXT PRIMARY KEY,
    run_id TEXT UNIQUE NOT NULL,
    idempotency_key TEXT UNIQUE NOT NULL,
    request_payload_sha256 TEXT NOT NULL,
    instruction_sha256 TEXT NOT NULL,
    intent_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES generator_runs(run_id) ON DELETE CASCADE
);
"""

# Migraciones incrementales v1: nuevas columnas en generator_runs
_MIGRATIONS_V1 = [
    "ALTER TABLE generator_runs ADD COLUMN run_type TEXT DEFAULT 'combinator';",
    "ALTER TABLE generator_runs ADD COLUMN source TEXT DEFAULT 'web';",
]

RUN_COLUMNS_V2: list[tuple[str, str]] = [
    ("direction", "TEXT"),
    ("trigger_timeframes", "TEXT"),
    ("context_timeframes", "TEXT"),
    ("backtest_mode", "TEXT"),
    ("date_from", "TEXT"),
    ("date_to", "TEXT"),
    ("max_iterations", "INTEGER"),
    ("initial_capital", "REAL"),
    ("leverage", "INTEGER"),
    ("sizing_mode", "TEXT"),
    ("sizing_params", "TEXT"),
    ("exit_constraints", "TEXT"),
    ("fitness_targets", "TEXT"),
    ("indicator_filters", "TEXT"),
    ("catalog_snapshot", "TEXT"),
    ("best_fitness", "REAL DEFAULT 0"),
    ("passed_count", "INTEGER DEFAULT 0"),
    ("failed_count", "INTEGER DEFAULT 0"),
    ("updated_at", "TEXT"),
    ("error_message", "TEXT"),
]

STRATEGY_COLUMNS_V2: list[tuple[str, str]] = [
    ("iteration_number", "INTEGER"),
    ("yaml_path", "TEXT"),
    ("backtest_duration_seconds", "REAL"),
    ("fitness_passed", "INTEGER"),
    ("fitness_failures", "TEXT"),
    ("exit_breakdown", "TEXT"),
    ("trade_distribution", "TEXT"),
    ("equity_summary", "TEXT"),
    ("llm_provider", "TEXT"),
    ("llm_model", "TEXT"),
    ("llm_reasoning", "TEXT"),
    ("submission_source", "TEXT DEFAULT 'cli'"),
]


class GeneratorStorage:
    """Persistencia SQLite para runs y estrategias del generador."""

    def __init__(self, db: "Database") -> None:
        self._db = db
        self._request_admission_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Crea las tablas si no existen y aplica migraciones incrementales."""
        conn = self._db._conn
        assert conn is not None

        # Habilitar WAL para mejor concurrencia (idempotente)
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA foreign_keys=ON;")

        # Crear tablas base
        for stmt in [CREATE_GENERATOR_RUNS, CREATE_GENERATOR_STRATEGIES]:
            await conn.execute(stmt)
        for idx in CREATE_GENERATOR_INDEXES:
            await conn.execute(idx)

        # Leer versión actual del schema
        async with conn.execute("PRAGMA user_version;") as cur:
            row = await cur.fetchone()
            current_version: int = row[0] if row else 0

        # Aplicar migraciones incrementales
        if current_version < 1:
            await self._migrate_to_v1(conn)
            current_version = 1
        if current_version < 2:
            await self._migrate_to_v2(conn)
            current_version = 2
        if current_version < 3:
            await self._migrate_to_v3(conn)
            current_version = 3
        if current_version < 4:
            await self._migrate_to_v4(conn)
            current_version = 4
        if current_version < 5:
            await self._migrate_to_v5(conn)
            current_version = 5
        if current_version < 6:
            await self._migrate_to_v6(conn)
            current_version = 6
        if current_version < 7:
            await self._migrate_to_v7(conn)
            current_version = 7
        if current_version < 8:
            await self._migrate_to_v8(conn)
            current_version = 8
        if current_version < 9:
            await self._migrate_to_v9(conn)
            current_version = 9
        if current_version < 10:
            await self._migrate_to_v10(conn)
            current_version = 10
        if current_version < 11:
            await self._migrate_to_v11(conn)
            current_version = 11
        if current_version < 12:
            await self._migrate_to_v12(conn)

        await conn.commit()
        logger.info(
            "GeneratorStorage: tablas inicializadas (schema_version=%d)", SCHEMA_VERSION
        )

    async def _migrate_to_v1(self, conn: Any) -> None:
        """Migración v0->v1: columnas run_type/source + tabla llm_iterations."""
        logger.info("GeneratorStorage: aplicando migracion v0->v1")

        # Agregar columnas nuevas en generator_runs (ignorar si ya existen)
        for stmt in _MIGRATIONS_V1:
            try:
                await conn.execute(stmt)
            except Exception:
                pass  # columna ya existe en DB anterior

        # Crear tabla llm_iterations
        await conn.execute(CREATE_LLM_ITERATIONS)
        await conn.execute(CREATE_LLM_ITERATIONS_INDEX)

        # Actualizar user_version
        await conn.execute("PRAGMA user_version = 1;")

    async def _get_table_columns(self, conn: Any, table_name: str) -> set[str]:
        """Retorna las columnas existentes de una tabla."""
        async with conn.execute(f"PRAGMA table_info({table_name});") as cur:
            rows = await cur.fetchall()
        return {str(row[1]) for row in rows}

    async def _migrate_to_v2(self, conn: Any) -> None:
        """Migración v1->v2: columnas LLM completas en runs/strategies."""
        logger.info("GeneratorStorage: aplicando migracion v1->v2")
        run_columns = await self._get_table_columns(conn, "generator_runs")
        for name, ddl in RUN_COLUMNS_V2:
            if name not in run_columns:
                await conn.execute(f"ALTER TABLE generator_runs ADD COLUMN {name} {ddl};")

        strategy_columns = await self._get_table_columns(conn, "generator_strategies")
        for name, ddl in STRATEGY_COLUMNS_V2:
            if name not in strategy_columns:
                await conn.execute(f"ALTER TABLE generator_strategies ADD COLUMN {name} {ddl};")

        await conn.execute(f"PRAGMA user_version = 2;")

    async def _migrate_to_v3(self, conn: Any) -> None:
        """Migración v2->v3: columna outcome en llm_iterations."""
        logger.info("GeneratorStorage: aplicando migracion v2->v3")
        iter_cols = await self._get_table_columns(conn, "llm_iterations")
        if "outcome" not in iter_cols:
            await conn.execute("ALTER TABLE llm_iterations ADD COLUMN outcome TEXT;")
        await conn.execute(f"PRAGMA user_version = 3;")

    async def _migrate_to_v4(self, conn: Any) -> None:
        """Migración v3->v4: cost_usd, latency_ms, tokens_in, tokens_out en llm_iterations."""
        logger.info("GeneratorStorage: aplicando migracion v3->v4")
        iter_cols = await self._get_table_columns(conn, "llm_iterations")
        new_cols = [
            ("cost_usd",    "REAL"),
            ("latency_ms",  "REAL"),
            ("tokens_in",   "INTEGER"),
            ("tokens_out",  "INTEGER"),
        ]
        for col_name, col_type in new_cols:
            if col_name not in iter_cols:
                await conn.execute(
                    f"ALTER TABLE llm_iterations ADD COLUMN {col_name} {col_type};"
                )
        await conn.execute("PRAGMA user_version = 4;")

    async def _migrate_to_v5(self, conn: Any) -> None:
        """Migración v4->v5: columna stop_reason en generator_runs."""
        logger.info("GeneratorStorage: aplicando migracion v4->v5")
        run_cols = await self._get_table_columns(conn, "generator_runs")
        if "stop_reason" not in run_cols:
            await conn.execute(
                "ALTER TABLE generator_runs ADD COLUMN stop_reason TEXT;"
            )
        await conn.execute(f"PRAGMA user_version = 5;")

    async def _migrate_to_v6(self, conn: Any) -> None:
        """Migración v5->v6: columna stop_requested para parada cooperativa subprocess."""
        logger.info("GeneratorStorage: aplicando migracion v5->v6")
        run_cols = await self._get_table_columns(conn, "generator_runs")
        if "stop_requested" not in run_cols:
            await conn.execute(
                "ALTER TABLE generator_runs ADD COLUMN stop_requested INTEGER DEFAULT 0;"
            )
        await conn.execute(f"PRAGMA user_version = 6;")

    async def _migrate_to_v7(self, conn: Any) -> None:
        """Migración v6->v7: columnas de observabilidad de rechazos en llm_iterations."""
        logger.info("GeneratorStorage: aplicando migracion v6->v7")
        iter_cols = await self._get_table_columns(conn, "llm_iterations")
        new_cols = [
            ("raw_yaml",          "TEXT"),
            ("rejection_layer",   "TEXT"),
            ("rejection_details", "TEXT"),
            ("accepted",          "INTEGER DEFAULT 1"),
        ]
        for col_name, col_ddl in new_cols:
            if col_name not in iter_cols:
                await conn.execute(
                    f"ALTER TABLE llm_iterations ADD COLUMN {col_name} {col_ddl};"
                )
        # BUGFIX: sellar la versión de ESTA migración (7), NO SCHEMA_VERSION.
        # Antes esto marcaba user_version=SCHEMA_VERSION(=11) al terminar v7: si
        # initialize() se interrumpía entre v7 y v11, la DB quedaba sellada como
        # "al día" SIN las columnas de v8-v11 (pause_requested, llm_audit_json,
        # generator_trades, result_class) — y en el próximo arranque las
        # migraciones v8-v11 se salteaban (user_version ya era 11) dejando la DB
        # corrupta en silencio. Cada _migrate_to_vN sella su propio N (ver v8-v11).
        await conn.execute("PRAGMA user_version = 7;")

    async def _migrate_to_v8(self, conn: Any) -> None:
        """Migración v7->v8: columna pause_requested para pausa cooperativa subprocess."""
        logger.info("GeneratorStorage: aplicando migracion v7->v8")
        run_cols = await self._get_table_columns(conn, "generator_runs")
        if "pause_requested" not in run_cols:
            await conn.execute(
                "ALTER TABLE generator_runs ADD COLUMN pause_requested INTEGER DEFAULT 0;"
            )
        await conn.execute(f"PRAGMA user_version = 8;")

    async def _migrate_to_v9(self, conn: Any) -> None:
        """Migración v8->v9: columna llm_audit_json en llm_iterations para contrato v2.

        llm_audit_json almacena el JSON del campo 'audit' del contrato v2
        ({hypothesis, why_changed, expected_frequency, main_risk}). Es independiente
        de raw_yaml que puede contener el YAML crudo o el audit legacy.
        """
        logger.info("GeneratorStorage: aplicando migracion v8->v9")
        iter_cols = await self._get_table_columns(conn, "llm_iterations")
        if "llm_audit_json" not in iter_cols:
            await conn.execute(
                "ALTER TABLE llm_iterations ADD COLUMN llm_audit_json TEXT DEFAULT '';"
            )
        await conn.execute("PRAGMA user_version = 9;")

    async def _migrate_to_v10(self, conn: Any) -> None:
        """Migración v9->v10: tabla generator_trades para persistir trades por estrategia."""
        logger.info("GeneratorStorage: aplicando migracion v9->v10")
        await conn.execute(CREATE_GENERATOR_TRADES)
        for idx in CREATE_GENERATOR_TRADES_INDEXES:
            await conn.execute(idx)
        await conn.execute("PRAGMA user_version = 10;")

    async def _migrate_to_v11(self, conn: Any) -> None:
        """Migración v10->v11: columna result_class en generator_strategies.

        Identifica el origen del resultado: 'LEGACY' (motor original) o
        'SCREENING' (Nautilus-native cache evaluator).  Columna aditiva y
        retro-compatible — filas existentes reciben DEFAULT 'LEGACY'.
        """
        logger.info("GeneratorStorage: aplicando migracion v10->v11")
        strat_cols = await self._get_table_columns(conn, "generator_strategies")
        if "result_class" not in strat_cols:
            await conn.execute(
                "ALTER TABLE generator_strategies "
                "ADD COLUMN result_class TEXT DEFAULT 'LEGACY';"
            )
        await conn.execute("PRAGMA user_version = 11;")

    async def _migrate_to_v12(self, conn: Any) -> None:
        """Add immutable request provenance without changing legacy rows."""
        run_cols = await self._get_table_columns(conn, "generator_runs")
        if "request_id" not in run_cols:
            await conn.execute("ALTER TABLE generator_runs ADD COLUMN request_id TEXT;")
        await conn.execute(CREATE_STRATEGY_INTENTS)
        await conn.execute("PRAGMA user_version = 12;")

    async def save_rejected_strategy(
        self,
        run_id: str,
        iteration_number: int,
        strategy_name: str,
        raw_yaml: str | None,
        rejection_layer: str,
        rejection_details: str | None,
        outcome: str,
        cost_usd: float | None = None,
        latency_ms: float | None = None,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        audit_blob: str | None = None,
    ) -> None:
        """Persiste una iteración rechazada (parse/sintáctica/semántica) con trazabilidad.

        ``rejection_details`` se almacena como JSON en la columna TEXT:
            {"layer": str, "summary": str, "payload": dict | list | None}

        Si recibe un string plano (no-JSON), lo envuelve en la estructura esperada
        para mantener compatibilidad con callers legacy.

        Args:
            run_id:           ID del run.
            iteration_number: Número de iteración (1-based).
            strategy_name:    Nombre extraído del YAML, o label provisional.
            raw_yaml:         YAML crudo tal como lo devolvió el LLM (puede ser None si parse falló).
            rejection_layer:  Capa que rechazó: 'parse', 'syntactic', 'archetype',
                              'fire_rate', 'provider', 'cribado_gate'.
            rejection_details: JSON string con shape {layer, summary, payload} o texto plano legacy.
            outcome:          Valor del IterationOutcome (ej: 'FAIL_PARSE', 'FAIL_VALIDATE').
            cost_usd:         Costo estimado de la llamada LLM.
            latency_ms:       Latencia de la llamada LLM.
            tokens_in:        Tokens de prompt.
            tokens_out:       Tokens de completion.
            audit_blob:       JSON del campo 'audit' del contrato v2 (opcional).
                              Si se provee, se persiste en llm_audit_json.
        """
        conn = self._db._conn
        assert conn is not None
        now_iso = datetime.now(timezone.utc).isoformat()

        # Normalizar rejection_details: garantizar que sea JSON {layer, summary, payload}
        if rejection_details is not None:
            try:
                parsed = json.loads(rejection_details)
                # Ya es JSON válido — verificar/normalizar la estructura esperada
                if not isinstance(parsed, dict) or "layer" not in parsed:
                    # JSON pero estructura inesperada: envolver
                    rejection_details = json.dumps({
                        "layer": rejection_layer,
                        "summary": str(rejection_details),
                        "payload": parsed,
                    }, default=str)
                # Si ya tiene la estructura correcta, dejar como está
            except (json.JSONDecodeError, TypeError):
                # String plano (legacy): envolver en estructura
                rejection_details = json.dumps({
                    "layer": rejection_layer,
                    "summary": rejection_details,
                    "payload": None,
                }, default=str)

        try:
            await conn.execute(
                """
                INSERT OR REPLACE INTO llm_iterations (
                    run_id, iteration, strategy_name, yaml_content, raw_yaml,
                    passes_filters, created_at, outcome,
                    rejection_layer, rejection_details, accepted,
                    cost_usd, latency_ms, tokens_in, tokens_out, llm_audit_json
                ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    iteration_number,
                    strategy_name,
                    raw_yaml or "",
                    raw_yaml or "",
                    now_iso,
                    outcome,
                    rejection_layer,
                    rejection_details,
                    cost_usd,
                    latency_ms,
                    tokens_in,
                    tokens_out,
                    audit_blob or "",
                ),
            )
            await conn.commit()
        except Exception as exc:
            # Antes esto era logger.warning — un rechazo perdido por drift de
            # schema (ej: falta la columna llm_audit_json) desaparecía en
            # silencio y RA01 perdía observabilidad sin señal visible. Se
            # escala a ERROR con marcador explícito: la pérdida de un rechazo
            # es pérdida de datos, no una advertencia menor. NO se re-lanza a
            # propósito (no debe abortar el run del LLM), pero ahora es ruidoso.
            logger.error(
                "save_rejected_strategy: PÉRDIDA DE OBSERVABILIDAD RA01 — no se "
                "pudo persistir rechazo run=%s iter=%d layer=%s: %s (¿drift de "
                "schema? correr initialize() para aplicar migraciones pendientes)",
                run_id, iteration_number, rejection_layer, exc,
            )

    async def _bulk_insert_trades(
        self,
        conn: Any,
        strategy_id: int,
        run_id: str,
        trades: list[dict],
    ) -> int:
        """Inserta en bulk los trades de una estrategia en generator_trades.

        No hace commit — el caller es responsable de la transacción atómica.
        Retorna 0 si la lista está vacía.

        Args:
            conn:        Conexión aiosqlite activa.
            strategy_id: ID de la fila en generator_strategies.
            run_id:      run_id del run (desnormalizado para queries directas).
            trades:      Lista de dicts con campos del SimulatedTrade.to_dict().

        Returns:
            Número de trades insertados.
        """
        if not trades:
            return 0

        rows = []
        for trade_idx, t in enumerate(trades):
            # entry_time / exit_time: float ms → int si no es None
            entry_time = t.get("entry_time")
            exit_time = t.get("exit_time")
            entry_time_int = int(entry_time) if entry_time is not None else None
            exit_time_int = int(exit_time) if exit_time is not None else None
            entry_fee = t.get("entry_fee")
            exit_fee = t.get("exit_fee")
            fees = (entry_fee or 0.0) + (exit_fee or 0.0)

            rows.append((
                strategy_id,
                run_id,
                trade_idx,
                t.get("id"),
                t.get("strategy_name"),
                t.get("direction") or "",
                entry_time_int,
                t.get("entry_price"),
                exit_time_int,
                t.get("exit_price"),
                t.get("pnl_gross"),
                t.get("pnl_net"),
                t.get("pnl_pct"),
                entry_fee,
                exit_fee,
                fees,
                t.get("exit_reason"),
                t.get("duration_seconds"),
                t.get("max_favorable"),
                t.get("max_adverse"),
                t.get("convergence_score"),
                t.get("market_mode", ""),
                t.get("position_size_usdt"),
                t.get("leverage"),
                1 if t.get("is_partial") else 0,
            ))

        await conn.executemany(
            """
            INSERT INTO generator_trades (
                strategy_id, run_id, trade_idx, trade_id, strategy_name, direction,
                entry_time, entry_price, exit_time, exit_price,
                pnl_gross, pnl_net, pnl_pct, entry_fee, exit_fee, fees, exit_reason, duration_seconds,
                max_favorable, max_adverse, convergence_score, market_mode,
                position_size_usdt, leverage, is_partial
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        logger.info(
            "GeneratorStorage: %d trades insertados para strategy_id=%d run=%s",
            len(rows), strategy_id, run_id,
        )
        return len(rows)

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
        # Inserción individual para capturar strategy_id y asociar trades.
        total_trades_inserted = 0
        try:
            for r in result.all_results:
                fitness_d = r.to_dict()
                equity_json = json.dumps(r.equity_curve)
                strat_cursor = await conn.execute(
                    """
                    INSERT INTO generator_strategies (
                        run_id, strategy_name, direction, yaml_content,
                        fitness_score, profit_factor, win_rate, max_drawdown_pct,
                        total_trades, net_profit, ret_dd_ratio, stagnation_pct,
                        stability, sharpe, avg_duration_minutes, payout_ratio,
                        max_consecutive_losses, passes_filters, filter_failures,
                        fitness_json, equity_curve_json, created_at, result_class
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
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
                        getattr(r, "result_class", "LEGACY"),
                    ),
                )
                strategy_id = strat_cursor.lastrowid or 0

                # Obtener trades del FitnessResult (si existen)
                trades_raw: list[dict] = getattr(r, "trades", None) or []
                if trades_raw:
                    n = await self._bulk_insert_trades(
                        conn, strategy_id, result.run_id, trades_raw
                    )
                    total_trades_inserted += n

            await conn.commit()
        except Exception:
            await conn.rollback()
            raise

        logger.info(
            "GeneratorStorage: run %s guardado (id=%d, strategies=%d, trades=%d)",
            result.run_id, run_db_id, len(result.all_results), total_trades_inserted,
        )
        return run_db_id

    # ── Métodos LLM ───────────────────────────────────────────────────────────

    async def save_llm_run(self, run_config: "LLMRunConfig") -> str:
        """Persiste un nuevo run LLM en generator_runs. Retorna run_id."""
        errors = run_config.validate()
        if errors:
            raise ValueError("; ".join(errors))

        conn = self._db._conn
        assert conn is not None

        now_iso = datetime.now(timezone.utc).isoformat()
        config_dict = run_config.to_db_dict()
        config_json = json.dumps(config_dict, default=str)

        await conn.execute(
            """
            INSERT INTO generator_runs (
                run_id, status, mode, config_json, run_type, source,
                direction, trigger_timeframes, context_timeframes, backtest_mode,
                date_from, date_to, max_iterations, initial_capital, leverage,
                sizing_mode, sizing_params, exit_constraints, fitness_targets,
                indicator_filters, catalog_snapshot, best_fitness, passed_count,
                failed_count, updated_at,
                total_generated, total_tested, total_passed, total_failed,
                elapsed_seconds, created_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0, ?, NULL)
            """,
            (
                run_config.run_id,
                run_config.status,
                "manual",
                config_json,
                run_config.run_type,
                run_config.source,
                run_config.direction,
                json.dumps(run_config.trigger_timeframes, default=str),
                json.dumps(run_config.context_timeframes, default=str),
                run_config.backtest_mode,
                run_config.date_from,
                run_config.date_to,
                run_config.max_iterations,
                run_config.initial_capital,
                run_config.leverage,
                run_config.sizing_mode,
                json.dumps(run_config.sizing_params, default=str),
                json.dumps(run_config.exit_constraints, default=str),
                json.dumps(run_config.fitness_targets, default=str),
                json.dumps(run_config.indicator_filters, default=str),
                json.dumps(run_config.catalog_snapshot, default=str),
                run_config.best_fitness,
                run_config.passed_count,
                run_config.failed_count,
                now_iso,
                now_iso,
            ),
        )
        await conn.commit()
        logger.info("GeneratorStorage: LLM run %s creado", run_config.run_id)
        return run_config.run_id

    async def admit_request_aware_llm_run(
        self,
        run_config: "LLMRunConfig",
        intent: "StrategyIntent",
        runtime_config: dict[str, Any],
    ) -> tuple[str, str, bool]:
        """Atomically persist a complete run and its immutable human intent."""
        async with self._request_admission_lock:
            return await self._admit_request_aware_llm_run_locked(
                run_config, intent, runtime_config
            )

    async def _admit_request_aware_llm_run_locked(
        self,
        run_config: "LLMRunConfig",
        intent: "StrategyIntent",
        runtime_config: dict[str, Any],
    ) -> tuple[str, str, bool]:
        from backend.generator.strategy_intent import canonical_json, request_payload_sha256

        errors = run_config.validate()
        if errors:
            raise ValueError("; ".join(errors))
        conn = self._db._conn
        assert conn is not None
        request_hash = request_payload_sha256(intent)

        config_dict = run_config.to_db_dict()
        config_dict.update(runtime_config)
        config_dict["request_id"] = intent.request_id
        stable_config = dict(config_dict)
        for field in (
            "run_id", "request_id", "status", "created_at", "updated_at",
            "best_fitness", "passed_count", "failed_count",
        ):
            stable_config.pop(field, None)
        admission_hash = hashlib.sha256(json.dumps(
            {"request": request_hash, "executable_config": stable_config},
            sort_keys=True, separators=(",", ":"), default=str,
        ).encode()).hexdigest()
        config_dict["admission_sha256"] = admission_hash

        async with conn.execute(
            "SELECT i.run_id, i.request_id, i.request_payload_sha256, r.config_json "
            "FROM strategy_intents i JOIN generator_runs r ON r.run_id = i.run_id "
            "WHERE i.idempotency_key = ?",
            (intent.idempotency_key,),
        ) as cur:
            existing = await cur.fetchone()
        if existing:
            if existing[2] != request_hash:
                raise StrategyIntentConflictError(
                    "idempotency_key is already bound to a different StrategyRequest"
                )
            if json.loads(existing[3]).get("admission_sha256") != admission_hash:
                raise StrategyIntentConflictError(
                    "idempotency_key is already bound to different executable configuration"
                )
            return str(existing[0]), str(existing[1]), False

        now_iso = intent.created_at.isoformat()
        config_json = json.dumps(config_dict, sort_keys=True, separators=(",", ":"), default=str)
        # A dedicated connection prevents unrelated commits on Database's shared
        # connection from committing only one half of this two-row transaction.
        import aiosqlite
        tx = await aiosqlite.connect(self._db._path)
        try:
            await tx.execute("PRAGMA foreign_keys=ON")
            await tx.execute("BEGIN IMMEDIATE")
            await tx.execute(
                """
                INSERT INTO generator_runs (
                    run_id, request_id, status, mode, config_json, run_type, source,
                    direction, trigger_timeframes, context_timeframes, backtest_mode,
                    date_from, date_to, max_iterations, initial_capital, leverage,
                    sizing_mode, sizing_params, exit_constraints, fitness_targets,
                    indicator_filters, catalog_snapshot, best_fitness, passed_count,
                    failed_count, updated_at, total_generated, total_tested,
                    total_passed, total_failed, elapsed_seconds, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0, ?)
                """,
                (
                    run_config.run_id, intent.request_id, run_config.status, "manual",
                    config_json, run_config.run_type, run_config.source,
                    run_config.direction, json.dumps(run_config.trigger_timeframes),
                    json.dumps(run_config.context_timeframes), run_config.backtest_mode,
                    run_config.date_from, run_config.date_to, run_config.max_iterations,
                    run_config.initial_capital, run_config.leverage, run_config.sizing_mode,
                    json.dumps(run_config.sizing_params), json.dumps(run_config.exit_constraints),
                    json.dumps(run_config.fitness_targets), json.dumps(run_config.indicator_filters),
                    json.dumps(run_config.catalog_snapshot), run_config.best_fitness,
                    run_config.passed_count, run_config.failed_count, now_iso, now_iso,
                ),
            )
            await tx.execute(
                """
                INSERT INTO strategy_intents (
                    request_id, run_id, idempotency_key, request_payload_sha256,
                    instruction_sha256, intent_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    intent.request_id, run_config.run_id, intent.idempotency_key,
                    request_hash, intent.instruction_sha256, canonical_json(intent),
                    intent.created_at.isoformat(),
                ),
            )
            await tx.commit()
        except Exception as exc:
            await tx.rollback()
            async with conn.execute(
                "SELECT run_id, request_id, request_payload_sha256 FROM strategy_intents "
                "WHERE idempotency_key = ?",
                (intent.idempotency_key,),
            ) as cur:
                raced = await cur.fetchone()
            if raced:
                if raced[2] == request_hash:
                    return str(raced[0]), str(raced[1]), False
                raise StrategyIntentConflictError(
                    "idempotency_key is already bound to a different StrategyRequest"
                ) from exc
            raise
        finally:
            await tx.close()
        return run_config.run_id, intent.request_id, True

    async def prepare_request_run_retry(self, run_id: str) -> bool:
        """Atomically move a staged/launch-error reservation back to runnable."""
        conn = self._db._conn
        assert conn is not None
        cursor = await conn.execute(
            """UPDATE generator_runs SET status='in_progress', completed_at=NULL,
                      error_message=NULL, updated_at=?
                 WHERE run_id=? AND status IN ('staged', 'error')""",
            (datetime.now(timezone.utc).isoformat(), run_id),
        )
        await conn.commit()
        return cursor.rowcount == 1

    async def find_idempotent_request(
        self, request: "StrategyRequest"
    ) -> tuple[str, str] | None:
        """Return an exact prior identity or reject key reuse with new semantics."""
        from backend.generator.strategy_intent import request_payload_sha256

        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT run_id, request_id, request_payload_sha256 FROM strategy_intents "
            "WHERE idempotency_key = ?",
            (request.idempotency_key,),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        if row[2] != request_payload_sha256(request):
            raise StrategyIntentConflictError(
                "idempotency_key is already bound to a different StrategyRequest"
            )
        return str(row[0]), str(row[1])

    async def get_strategy_intent(self, run_id: str) -> "StrategyIntent":
        """Reconstruct and integrity-check persisted request provenance."""
        from backend.generator.strategy_intent import StrategyIntent, request_payload_sha256

        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """SELECT r.request_id, i.request_id, i.idempotency_key,
                      i.request_payload_sha256, i.instruction_sha256,
                      r.created_at, i.created_at, i.intent_json
                 FROM generator_runs r
                 LEFT JOIN strategy_intents i ON i.run_id = r.run_id
                WHERE r.run_id = ?""",
            (run_id,),
        ) as cur:
            row = await cur.fetchone()
        if not row or not row[0] or not row[1]:
            raise ValueError(f"request-aware run '{run_id}' has no StrategyIntent")
        try:
            intent = StrategyIntent.model_validate_json(row[7])
        except Exception as exc:
            raise ValueError(f"StrategyIntent for run '{run_id}' is corrupt") from exc
        request_hash = request_payload_sha256(intent)
        if (
            row[0] != intent.request_id
            or row[1] != intent.request_id
            or row[2] != intent.idempotency_key
            or row[3] != request_hash
            or row[4] != intent.instruction_sha256
            or row[5] != intent.created_at.isoformat()
            or row[6] != intent.created_at.isoformat()
        ):
            raise ValueError(f"StrategyIntent integrity check failed for run '{run_id}'")
        return intent

    async def get_run_config_dict(self, run_id: str) -> dict[str, Any]:
        """Devuelve el config_json parseado de un run, o {} si no existe/ilegible.

        Usado por el gate de promoción (window binding) para leer la ventana de fechas
        con la que se cribó la estrategia y compararla contra el run fresco.
        """
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT config_json FROM generator_runs WHERE run_id = ?", (run_id,)
        ) as cur:
            row = await cur.fetchone()
        if not row or not row[0]:
            return {}
        try:
            return json.loads(row[0])
        except Exception:
            return {}

    async def merge_run_config_json(self, run_id: str, patch: dict[str, Any]) -> None:
        """Fusiona campos en config_json de un run existente."""
        conn = self._db._conn
        assert conn is not None

        async with conn.execute(
            "SELECT config_json FROM generator_runs WHERE run_id = ?", (run_id,)
        ) as cur:
            row = await cur.fetchone()

        try:
            existing = json.loads(row[0]) if row and row[0] else {}
        except Exception:
            existing = {}

        existing.update(patch)
        await conn.execute(
            "UPDATE generator_runs SET config_json = ? WHERE run_id = ?",
            (json.dumps(existing, default=str), run_id),
        )
        await conn.commit()

    async def request_llm_stop(self, run_id: str) -> bool:
        """Escribe stop_requested=1 para el run. El worker subprocess lo detecta.

        Retorna True si se actualizó alguna fila (el run existe).
        """
        conn = self._db._conn
        assert conn is not None
        now_iso = datetime.now(timezone.utc).isoformat()
        cursor = await conn.execute(
            "UPDATE generator_runs SET stop_requested = 1, updated_at = ? WHERE run_id = ?",
            (now_iso, run_id),
        )
        await conn.commit()
        updated = cursor.rowcount > 0
        if updated:
            logger.info("GeneratorStorage: stop_requested=1 para run %s", run_id)
        return updated

    async def request_llm_pause(self, run_id: str) -> bool:
        """Escribe pause_requested=1 para el run. El worker subprocess lo detecta.

        Retorna True si se actualizó alguna fila (el run existe).
        """
        conn = self._db._conn
        assert conn is not None
        now_iso = datetime.now(timezone.utc).isoformat()
        cursor = await conn.execute(
            "UPDATE generator_runs SET pause_requested = 1, updated_at = ? WHERE run_id = ?",
            (now_iso, run_id),
        )
        await conn.commit()
        updated = cursor.rowcount > 0
        if updated:
            logger.info("GeneratorStorage: pause_requested=1 para run %s", run_id)
        return updated

    async def request_llm_resume(self, run_id: str) -> bool:
        """Escribe pause_requested=0 para el run (reanuda). El worker lo detecta.

        Retorna True si se actualizó alguna fila (el run existe).
        """
        conn = self._db._conn
        assert conn is not None
        now_iso = datetime.now(timezone.utc).isoformat()
        cursor = await conn.execute(
            "UPDATE generator_runs SET pause_requested = 0, updated_at = ? WHERE run_id = ?",
            (now_iso, run_id),
        )
        await conn.commit()
        updated = cursor.rowcount > 0
        if updated:
            logger.info("GeneratorStorage: pause_requested=0 (resume) para run %s", run_id)
        return updated

    async def get_llm_control_flags(self, run_id: str) -> dict[str, Any]:
        """Lee flags cooperativos de control para un run LLM."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """
            SELECT status, stop_requested, pause_requested
            FROM generator_runs
            WHERE run_id = ?
            """,
            (run_id,),
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                raise KeyError(f"Run '{run_id}' no encontrado en la DB")
            cols = [d[0] for d in cursor.description]
        return dict(zip(cols, row))

    async def get_llm_run_config(self, run_id: str) -> "LLMRunConfig":
        """Reconstruye un LLMRunConfig desde la fila completa de DB.

        Raises:
            KeyError: si el run_id no existe.
        """
        from backend.generator.models import LLMRunConfig

        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT * FROM generator_runs WHERE run_id = ?", (run_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                raise KeyError(f"Run '{run_id}' no encontrado en la DB")
            cols = [d[0] for d in cursor.description]
        return LLMRunConfig.from_db_row(dict(zip(cols, row)))

    async def upsert_llm_iteration_early(
        self,
        run_id: str,
        iteration_number: int,
        outcome: str,
        strategy_name: str | None = None,
        yaml_content: str | None = None,
    ) -> None:
        """Persiste una fila provisional en llm_iterations ANTES del backtest.

        Permite que /iterations muestre la iteración en curso mientras el
        backtest todavía está corriendo. save_llm_iteration() luego la
        sobreescribe via INSERT OR REPLACE con los resultados definitivos.

        Args:
            run_id:           ID del run.
            iteration_number: Número de iteración (1-based).
            outcome:          Estado provisional, p.ej. 'backtesting'.
            strategy_name:    Nombre de la estrategia si ya se conoce.
            yaml_content:     YAML si ya está disponible.
        """
        conn = self._db._conn
        assert conn is not None
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            await conn.execute(
                """
                INSERT OR IGNORE INTO llm_iterations (
                    run_id, iteration, strategy_name, yaml_content,
                    passes_filters, created_at, outcome
                ) VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    run_id,
                    iteration_number,
                    strategy_name or f"iter_{iteration_number}",
                    yaml_content or "",
                    now_iso,
                    outcome,
                ),
            )
            await conn.commit()
        except Exception as exc:
            logger.warning(
                "upsert_llm_iteration_early: no se pudo persistir fila provisional "
                "run=%s iter=%d: %s", run_id, iteration_number, exc
            )

    async def save_llm_iteration(
        self,
        run_id: str,
        iteration_number: int,
        strategy_yaml: str,
        yaml_content: str,
        backtest_result: dict,
        fitness_result: dict,
        source: str = "cli",
        yaml_path: str | None = None,
        llm_provider: str | None = None,
        llm_model: str | None = None,
        llm_reasoning: str | None = None,
        cost_usd: float | None = None,
        latency_ms: float | None = None,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        audit_blob: str | None = None,
    ) -> int:
        """Guarda una iteración completa de run LLM de forma atómica."""
        conn = self._db._conn
        assert conn is not None

        now_iso = datetime.now(timezone.utc).isoformat()
        strategy_name = fitness_result.get("strategy_name") or backtest_result.get("strategy_name") or "llm_strategy"
        direction = fitness_result.get("direction") or backtest_result.get("direction") or "LONG"
        yaml_path = yaml_path or strategy_yaml
        passes_filters = bool(fitness_result.get("passes_filters") or fitness_result.get("fitness_passed"))
        passed_int = 1 if passes_filters else 0
        filter_failures = list(fitness_result.get("filter_failures") or fitness_result.get("fitness_failures") or [])
        metrics = backtest_result.get("metrics") or {}
        equity_curve = backtest_result.get("equity_curve") or []
        trades = backtest_result.get("trades") or []
        # outcome viene explícito desde iterator._persist_iteration via backtest_result
        outcome = backtest_result.get("outcome")
        # result_class: propagate the eval's classification (SCREENING for Nautilus
        # Cribado runs) so the production-save gate can enforce the fresh-replay
        # ladder. Without this, the DB default ('LEGACY') silently bypasses the gate
        # for LLM-mode Nautilus strategies. Falls back to 'LEGACY' for legacy evals.
        result_class_val = metrics.get("result_class") or "LEGACY"

        # NOTA: No usar BEGIN IMMEDIATE con aiosqlite — el primer INSERT abre
        # la transacción implícitamente. BEGIN IMMEDIATE causaría "cannot start
        # a transaction within a transaction".
        try:
            async with conn.execute(
                """
                INSERT INTO generator_strategies (
                    run_id, strategy_name, direction, yaml_content,
                    fitness_score, profit_factor, win_rate, max_drawdown_pct,
                    total_trades, net_profit, ret_dd_ratio, stagnation_pct,
                    stability, sharpe, avg_duration_minutes, payout_ratio,
                    max_consecutive_losses, passes_filters, filter_failures,
                    fitness_json, equity_curve_json, created_at,
                    iteration_number, yaml_path, backtest_duration_seconds,
                    fitness_passed, fitness_failures, exit_breakdown,
                    trade_distribution, equity_summary, llm_provider,
                    llm_model, llm_reasoning, submission_source, result_class
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    strategy_name,
                    direction,
                    yaml_content,
                    fitness_result.get("fitness_score"),
                    fitness_result.get("profit_factor"),
                    fitness_result.get("win_rate"),
                    fitness_result.get("max_drawdown_pct"),
                    fitness_result.get("total_trades"),
                    fitness_result.get("net_profit"),
                    fitness_result.get("ret_dd_ratio"),
                    fitness_result.get("stagnation_pct"),
                    fitness_result.get("stability"),
                    fitness_result.get("sharpe"),
                    fitness_result.get("avg_duration_minutes"),
                    fitness_result.get("payout_ratio"),
                    fitness_result.get("max_consecutive_losses"),
                    passed_int,
                    json.dumps(filter_failures, default=str),
                    json.dumps(fitness_result, default=str),
                    json.dumps(equity_curve, default=str),
                    now_iso,
                    iteration_number,
                    yaml_path,
                    backtest_result.get("backtest_duration_seconds"),
                    passed_int,
                    json.dumps(filter_failures, default=str),
                    json.dumps(backtest_result.get("exit_breakdown") or metrics.get("by_exit_reason") or {}, default=str),
                    json.dumps(backtest_result.get("trade_distribution") or {}, default=str),
                    json.dumps(backtest_result.get("equity_summary") or {}, default=str),
                    llm_provider,
                    llm_model,
                    llm_reasoning,
                    source,
                    result_class_val,
                ),
            ) as cur:
                strategy_id = cur.lastrowid or 0

            # Insertar trades en la misma transacción (antes del commit)
            if trades:
                await self._bulk_insert_trades(conn, strategy_id, run_id, trades)
                logger.info(
                    "GeneratorStorage: %d trades persistidos para run=%s iter=%d",
                    len(trades), run_id, iteration_number,
                )

            await conn.execute(
                """
                INSERT OR REPLACE INTO llm_iterations (
                    run_id, iteration, strategy_name, yaml_path, yaml_content,
                    elapsed_seconds, passes_filters, filter_failures,
                    fitness_score, profit_factor, win_rate, max_drawdown_pct,
                    total_trades, net_profit, exit_reasons_json,
                    fitness_breakdown_json, created_at, outcome,
                    cost_usd, latency_ms, tokens_in, tokens_out, raw_yaml,
                    llm_audit_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    iteration_number,
                    strategy_name,
                    yaml_path,
                    yaml_content,
                    backtest_result.get("backtest_duration_seconds", 0.0),
                    passed_int,
                    json.dumps(filter_failures, default=str),
                    fitness_result.get("fitness_score"),
                    fitness_result.get("profit_factor"),
                    fitness_result.get("win_rate"),
                    fitness_result.get("max_drawdown_pct"),
                    fitness_result.get("total_trades"),
                    fitness_result.get("net_profit"),
                    json.dumps(backtest_result.get("exit_breakdown") or metrics.get("by_exit_reason") or {}, default=str),
                    json.dumps(fitness_result, default=str),
                    now_iso,
                    outcome,
                    cost_usd,
                    latency_ms,
                    tokens_in,
                    tokens_out,
                    strategy_yaml or "",  # raw_yaml: YAML crudo del LLM
                    audit_blob or "",     # llm_audit_json: audit del contrato v2
                ),
            )
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise

        return int(strategy_id)

    async def update_run_stats(
        self,
        run_id: str,
        commit: bool = True,
        best_fitness: float | None = None,
        passed_count: int | None = None,
        failed_count: int | None = None,
    ) -> None:
        """Actualiza estadísticas del run.

        - Si best_fitness/passed_count/failed_count vienen: UPDATE directo.
        - Si son None: recalcula agregando sobre generator_strategies como
          hace hoy.
        - Si vienen parciales (algunos sí, otros no): recalcula todo
          (defensivo, evita inconsistencia) y loguea warning.
        """
        conn = self._db._conn
        assert conn is not None
        now_iso = datetime.now(timezone.utc).isoformat()

        # Determinar si tenemos datos suficientes para UPDATE directo
        has_all = (
            best_fitness is not None
            and passed_count is not None
            and failed_count is not None
        )
        has_none = (
            best_fitness is None
            and passed_count is None
            and failed_count is None
        )

        if has_all:
            # UPDATE directo con valores provistos
            await conn.execute(
                """
                UPDATE generator_runs
                SET total_tested = ?, total_passed = ?, total_failed = ?,
                    passed_count = ?, failed_count = ?, best_fitness = ?,
                    status = CASE
                        WHEN status IN ('completed', 'failed', 'cancelled') THEN status
                        ELSE 'in_progress'
                    END,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    passed_count + failed_count,  # total_tested
                    passed_count,
                    failed_count,
                    passed_count,
                    failed_count,
                    best_fitness,
                    now_iso,
                    run_id,
                ),
            )
        elif has_none:
            # Recalcular desde generator_strategies (comportamiento original)
            async with conn.execute(
                """
                SELECT COUNT(*), SUM(COALESCE(fitness_passed, passes_filters)),
                       SUM(1 - COALESCE(fitness_passed, passes_filters)),
                       MAX(fitness_score)
                FROM generator_strategies WHERE run_id = ?
                """,
                (run_id,),
            ) as cur:
                row = await cur.fetchone()
                if not row or row[0] is None:
                    return
                total = int(row[0])
                passed = int(row[1] or 0)
                failed = int(row[2] or 0)
                best_fitness_calc = float(row[3] or 0.0)

            await conn.execute(
                """
                UPDATE generator_runs
                SET total_tested = ?, total_passed = ?, total_failed = ?,
                    passed_count = ?, failed_count = ?, best_fitness = ?,
                    status = CASE
                        WHEN status IN ('completed', 'failed', 'cancelled') THEN status
                        ELSE 'in_progress'
                    END,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    total,
                    passed,
                    failed,
                    passed,
                    failed,
                    best_fitness_calc,
                    now_iso,
                    run_id,
                ),
            )
        else:
            # Parciales — defensivo: recalcular todo
            logger.warning(
                "update_run_stats: kwargs parciales (best_fitness=%s, passed_count=%s, "
                "failed_count=%s) — recalculando desde strategies",
                best_fitness, passed_count, failed_count,
            )
            async with conn.execute(
                """
                SELECT COUNT(*), SUM(COALESCE(fitness_passed, passes_filters)),
                       SUM(1 - COALESCE(fitness_passed, passes_filters)),
                       MAX(fitness_score)
                FROM generator_strategies WHERE run_id = ?
                """,
                (run_id,),
            ) as cur:
                row = await cur.fetchone()
                if not row or row[0] is None:
                    return
                total = int(row[0])
                passed = int(row[1] or 0)
                failed = int(row[2] or 0)
                best_fitness_calc = float(row[3] or 0.0)

            await conn.execute(
                """
                UPDATE generator_runs
                SET total_tested = ?, total_passed = ?, total_failed = ?,
                    passed_count = ?, failed_count = ?, best_fitness = ?,
                    status = CASE
                        WHEN status IN ('completed', 'failed', 'cancelled') THEN status
                        ELSE 'in_progress'
                    END,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    total,
                    passed,
                    failed,
                    passed,
                    failed,
                    best_fitness_calc,
                    now_iso,
                    run_id,
                ),
            )

        if commit:
            await conn.commit()

    async def get_run_iterations(
        self, run_id: str, only_passed: bool = False
    ) -> list[dict]:
        """Lista iteraciones de un run LLM (desde llm_iterations).

        Args:
            run_id: ID del run.
            only_passed: Si True, solo retorna las que pasaron fitness.

        Returns:
            Lista de dicts ordenados por iteration ASC.
        """
        conn = self._db._conn
        assert conn is not None
        where = "WHERE li.run_id = ?" + (" AND li.passes_filters = 1" if only_passed else "")
        async with conn.execute(
            f"""
            SELECT li.id, li.run_id, li.iteration, li.strategy_name, li.yaml_path, li.yaml_content,
                   li.elapsed_seconds, li.passes_filters, li.filter_failures,
                   li.fitness_score, li.profit_factor, li.win_rate, li.max_drawdown_pct,
                   li.total_trades, li.net_profit, li.exit_reasons_json,
                   li.fitness_breakdown_json, li.created_at, li.outcome,
                   li.cost_usd, li.latency_ms, li.tokens_in, li.tokens_out,
                   gs.id AS strategy_id, gs.direction, gs.equity_curve_json, gs.fitness_json
            FROM llm_iterations li
            LEFT JOIN generator_strategies gs
              ON gs.run_id = li.run_id AND gs.iteration_number = li.iteration
            {where}
            ORDER BY li.iteration ASC
            """,
            (run_id,),
        ) as cur:
            rows = await cur.fetchall()
            cols = [d[0] for d in cur.description]
            results = []
            for row in rows:
                d = dict(zip(cols, row))
                # Deserializar campos JSON (incluyendo rejection_details)
                for field in ("filter_failures", "exit_reasons_json", "fitness_breakdown_json", "equity_curve_json", "fitness_json", "rejection_details"):
                    raw = d.get(field)
                    if raw and isinstance(raw, str):
                        try:
                            d[field] = json.loads(raw)
                        except Exception:
                            pass
                results.append(d)
            return results

    async def get_rejected_strategies(self, run_id: str) -> list[dict]:
        """Retorna las iteraciones rechazadas (accepted=0) de un run, ordenadas por timestamp.

        Cada item incluye: raw_yaml, rejection_layer, rejection_details (deserialized dict),
        archetype_assigned (None si no disponible), attempt_number, llm_provider/model,
        tokens_in/tokens_out, cost_usd, y timestamp.

        Los campos no persistidos se retornan como None sin lanzar excepción.

        Args:
            run_id: ID del run.

        Returns:
            Lista de dicts ordenados por created_at ASC.
        """
        conn = self._db._conn
        assert conn is not None

        async with conn.execute(
            """
            SELECT
                li.id,
                li.run_id,
                li.iteration           AS attempt_number,
                li.strategy_name,
                li.raw_yaml,
                li.rejection_layer,
                li.rejection_details,
                li.accepted,
                li.outcome,
                li.cost_usd,
                li.latency_ms,
                li.tokens_in,
                li.tokens_out,
                li.created_at          AS timestamp
            FROM llm_iterations li
            WHERE li.run_id = ?
              AND li.accepted = 0
            ORDER BY li.created_at ASC
            """,
            (run_id,),
        ) as cur:
            rows = await cur.fetchall()
            cols = [d[0] for d in cur.description]
            results = []
            for row in rows:
                d = dict(zip(cols, row))
                # Deserializar rejection_details (JSON estructurado)
                raw_details = d.get("rejection_details")
                if raw_details and isinstance(raw_details, str):
                    try:
                        d["rejection_details"] = json.loads(raw_details)
                    except Exception:
                        # Compatibilidad con strings legacy planos
                        d["rejection_details"] = {
                            "layer": d.get("rejection_layer"),
                            "summary": raw_details,
                            "payload": None,
                        }
                # Campos no persistidos en esta tabla: retornar como None
                d.setdefault("archetype_assigned", None)
                d.setdefault("llm_provider", None)
                d.setdefault("llm_model", None)
                results.append(d)
            return results

    async def get_top_strategies(self, run_id: str, limit: int = 5) -> list[dict]:
        """Retorna las top N estrategias aprobadas de un run, ordenadas por fitness desc."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """
            SELECT id, strategy_name, direction, fitness_score, profit_factor,
                   win_rate, max_drawdown_pct, total_trades, net_profit, passes_filters,
                   filter_failures, created_at, result_class
            FROM generator_strategies
            WHERE run_id = ? AND passes_filters = 1
            ORDER BY fitness_score DESC
            LIMIT ?
            """,
            (run_id, limit),
        ) as cur:
            rows = await cur.fetchall()
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in rows]

    async def mark_run_completed(
        self,
        run_id: str,
        final_status: str = "completed",
        best_fitness: float | None = None,
        passed_count: int | None = None,
        failed_count: int | None = None,
        stop_reason: str | None = None,
    ) -> None:
        """Marca el run como terminado.

        Si best_fitness/passed_count/failed_count se pasan, los persiste
        directamente. Si son None, se recalculan llamando update_run_stats.
        stop_reason (str enum value) se persiste siempre si se provee.
        """
        conn = self._db._conn
        assert conn is not None
        now_iso = datetime.now(timezone.utc).isoformat()

        # Si los 3 campos numéricos vienen nil → recalcular desde strategies
        if best_fitness is None and passed_count is None and failed_count is None:
            await self.update_run_stats(run_id)
            await conn.execute(
                """
                UPDATE generator_runs
                SET status = ?, completed_at = ?, updated_at = ?,
                    stop_reason = COALESCE(?, stop_reason)
                WHERE run_id = ?
                """,
                (final_status, now_iso, now_iso, stop_reason, run_id),
            )
        else:
            # Persistir directamente los valores provistos
            await conn.execute(
                """
                UPDATE generator_runs
                SET status = ?, best_fitness = ?, passed_count = ?, failed_count = ?,
                    completed_at = ?, updated_at = ?, stop_reason = COALESCE(?, stop_reason)
                WHERE run_id = ?
                """,
                (
                    final_status,
                    best_fitness if best_fitness is not None else 0.0,
                    passed_count if passed_count is not None else 0,
                    failed_count if failed_count is not None else 0,
                    now_iso,
                    now_iso,
                    stop_reason,
                    run_id,
                ),
            )

        await conn.commit()

    async def mark_run_error(self, run_id: str, error: str) -> None:
        """Marca el run como 'error' (terminal — ver TERMINAL_RUN_STATUSES).

        Deliberadamente distinto de `mark_run_failed` (que escribe 'failed',
        usado por los paths LLM y NO tocado acá — ver JD Round 5 / D5 y
        fix-auto-subprocess-control). Espejo del helper conn-based
        `_mark_run_failed` de `worker.py`/`nautilus_batch_worker.py`, pero vía
        `GeneratorStorage` porque el caller (generator_routes.py) corre en el
        proceso backend principal, no en el subprocess worker.

        Usado por el phantom-run guard de start_run/run_manual: si
        `_launch_nautilus_worker` raisea DESPUÉS de que la fila ya fue
        insertada en DB (status='pending'), esta fila debe cerrarse en
        'error' — de lo contrario queda 'pending' para siempre (no está en
        TERMINAL_RUN_STATUSES) como un run fantasma en GET /runs.
        """
        conn = self._db._conn
        assert conn is not None
        now_iso = datetime.now(timezone.utc).isoformat()
        await conn.execute(
            """
            UPDATE generator_runs
            SET status = 'error', completed_at = ?, updated_at = ?, error_message = ?
            WHERE run_id = ?
            """,
            (now_iso, now_iso, error[:2000], run_id),
        )
        await conn.commit()

    async def mark_run_failed(self, run_id: str, error: str) -> None:
        """Marca el run como fallido y guarda el mensaje de error en config_json."""
        conn = self._db._conn
        assert conn is not None
        now_iso = datetime.now(timezone.utc).isoformat()

        # Adjuntar error al config_json existente sin sobreescribir
        async with conn.execute(
            "SELECT config_json FROM generator_runs WHERE run_id = ?", (run_id,)
        ) as cur:
            row = await cur.fetchone()
            existing_json = row[0] if row else "{}"

        try:
            config_data = json.loads(existing_json or "{}")
        except Exception:
            config_data = {}
        config_data["_error"] = error
        config_data["_error_at"] = now_iso

        await conn.execute(
            """
            UPDATE generator_runs
            SET status = 'failed', completed_at = ?, updated_at = ?, config_json = ?, error_message = ?
            WHERE run_id = ?
            """,
            (now_iso, now_iso, json.dumps(config_data, default=str), error, run_id),
        )
        await conn.commit()

    async def list_runs_by_type(
        self, run_type: str | None = None, limit: int = 50
    ) -> list[dict]:
        """Lista runs filtrando opcionalmente por run_type ('llm' | 'combinator').

        Compatible con DBs antiguas donde run_type puede ser NULL.
        """
        conn = self._db._conn
        assert conn is not None
        if run_type is not None:
            query = """
            SELECT id, run_id, status, mode, total_generated, total_tested,
                   total_passed, total_failed, elapsed_seconds, created_at, completed_at,
                   run_type, source
            FROM generator_runs
            WHERE run_type = ? OR (run_type IS NULL AND ? = 'combinator')
            ORDER BY id DESC LIMIT ?
            """
            params = (run_type, run_type, limit)
        else:
            query = """
            SELECT id, run_id, status, mode, total_generated, total_tested,
                   total_passed, total_failed, elapsed_seconds, created_at, completed_at,
                   run_type, source
            FROM generator_runs
            ORDER BY id DESC LIMIT ?
            """
            params = (limit,)
        async with conn.execute(query, params) as cur:
            rows = await cur.fetchall()
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in rows]

    async def list_runs(self, limit: int = 50) -> list[dict]:
        """Alias compat para listados genéricos de runs."""
        return await self.list_runs_by_type(run_type=None, limit=limit)

    # ── Métodos combinator (sin cambios) ──────────────────────────────────────

    async def get_runs(self, limit: int = 20) -> list[dict]:
        """Lista los últimos runs (sin estrategias detalladas).

        Incluye run_type y source para badges de UI.
        Tolerante con DBs antiguas donde esos campos pueden ser NULL.
        """
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """
            SELECT id, run_id, status, mode, total_generated, total_tested,
                   total_passed, total_failed, elapsed_seconds, created_at, completed_at,
                   run_type, source, direction, backtest_mode, date_from, date_to,
                   best_fitness, passed_count, failed_count, updated_at
            FROM generator_runs
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ) as cursor:
            rows = await cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            result = []
            for row in rows:
                d = dict(zip(cols, row))
                # Defaults seguros para filas antiguas
                if d.get("run_type") is None:
                    d["run_type"] = "combinator"
                if d.get("source") is None:
                    d["source"] = "web"
                result.append(d)
            return result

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
                   passes_filters, filter_failures, created_at,
                   iteration_number, yaml_path, backtest_duration_seconds,
                   fitness_passed, fitness_failures, exit_breakdown,
                   trade_distribution, equity_summary, llm_provider,
                   llm_model, llm_reasoning, submission_source,
                   result_class, fitness_json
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

        for field in (
            "trigger_timeframes",
            "context_timeframes",
            "sizing_params",
            "exit_constraints",
            "fitness_targets",
            "indicator_filters",
            "catalog_snapshot",
        ):
            raw = run.get(field)
            if isinstance(raw, str) and raw:
                try:
                    run[field] = json.loads(raw)
                except Exception:
                    pass

        run.setdefault("run_type", "combinator")
        run.setdefault("source", "web")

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
        for field in (
            "filter_failures", "fitness_json", "equity_curve_json",
            "fitness_failures", "exit_breakdown", "trade_distribution", "equity_summary"
        ):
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

    async def record_strategy_promotion(self, strategy_id: int, nautilus_run_id: str) -> None:
        """PR3: Record promotion lineage for a SCREENING strategy result.
        Reuses existing fitness_json (no schema migration / new column) to store
        'promoted_to_nautilus_run_id' key. This links the original screening record
        (from Generator mass-batch with nautilus_native cache) to the fresh replay
        run_id (VALIDATED path when gates pass).
        Invariant: only called for result_class=SCREENING rows; fresh replay must
        have used cache_mode=none.
        """
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT fitness_json FROM generator_strategies WHERE id = ?", (strategy_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return
            existing = {}
            if row[0]:
                try:
                    existing = json.loads(row[0])
                except Exception:
                    existing = {}
            existing["promoted_to_nautilus_run_id"] = nautilus_run_id
            await conn.execute(
                "UPDATE generator_strategies SET fitness_json = ? WHERE id = ?",
                (json.dumps(existing, default=str), strategy_id),
            )
            await conn.commit()

    async def get_run_error_message(self, run_id: str) -> str | None:
        """Retorna el error_message de un run, o None si no existe o está vacío."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT error_message FROM generator_runs WHERE run_id = ?", (run_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return str(row[0]) if row and row[0] else None

    async def get_first_strategy_row(self, run_id: str) -> dict | None:
        """Primera fila de generator_strategies de un run como dict completo
        (todas las columnas), o None si el run no tiene estrategias."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT * FROM generator_strategies WHERE run_id = ? LIMIT 1", (run_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row is None:
                return None
            cols = [d[0] for d in cursor.description] if cursor.description else []
            return dict(zip(cols, row))

    async def delete_run(self, run_id: str) -> bool:
        """Elimina un run y todas sus estrategias."""
        conn = self._db._conn
        assert conn is not None

        cursor = await conn.execute(
            "DELETE FROM llm_iterations WHERE run_id = ?", (run_id,)
        )

        cursor = await conn.execute(
            "DELETE FROM generator_strategies WHERE run_id = ?", (run_id,)
        )
        strats_deleted = cursor.rowcount

        async with conn.execute(
            "SELECT 1 FROM strategy_intents WHERE run_id = ?", (run_id,)
        ) as intent_cursor:
            has_intent = await intent_cursor.fetchone() is not None
        cursor = await conn.execute(
            ("UPDATE generator_runs SET status='deleted' WHERE run_id = ?"
             if has_intent else "DELETE FROM generator_runs WHERE run_id = ?"),
            (run_id,),
        )
        run_deleted = cursor.rowcount

        await conn.commit()
        logger.info(
            "GeneratorStorage: run %s eliminado (%d estrategias)", run_id, strats_deleted
        )
        return run_deleted > 0

    async def get_strategy_by_id(self, strategy_id: int) -> dict | None:
        """Fetch a single generator_strategies row by primary key.

        Returns a dict of all columns, or None if not found.
        Used by the production-save gate to inspect result_class and fitness_json.
        """
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT * FROM generator_strategies WHERE id = ?", (strategy_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row is None:
                return None
            cols = [d[0] for d in cursor.description] if cursor.description else []
            return dict(zip(cols, row))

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

        safe_name = production_yaml_stem(strategy_name)
        filename = f"{safe_name}.yaml"
        path = os.path.join(strategies_dir, filename)

        with open(path, "w", encoding="utf-8") as f:
            f.write(yaml_content)

        logger.info("GeneratorStorage: estrategia %d guardada en %s", strategy_id, path)
        return path

    # ── Métodos manual runs (manual-run config persistence, Nautilus manual path) ──

    async def save_manual_run_config(
        self,
        run_id: str,
        config_json: str,
        date_from: str = "",
        date_to: str = "",
        initial_capital: float = 500.0,
        leverage: int = 5,
        backtest_mode: str = "precise",
    ) -> None:
        """Persiste un pending run manual en generator_runs.

        Crea la fila con status='pending' y mode='manual' para que el worker
        subprocess pueda leer config_json y reconstruir GeneratorConfig.

        Args:
            run_id:           ID anticipado (gen_manual_<ts>).
            config_json:      JSON con manual_yaml, combinator, fecha, fees, etc.
            date_from:        Inicio del período (para columnas dedicadas en DB).
            date_to:          Fin del período.
            initial_capital:  Capital inicial.
            leverage:         Apalancamiento.
            backtest_mode:    Modo de backtest para columna dedicada.
        """
        conn = self._db._conn
        assert conn is not None
        now_iso = datetime.now(timezone.utc).isoformat()

        await conn.execute(
            """
            INSERT OR REPLACE INTO generator_runs (
                run_id, status, mode, config_json,
                run_type, source,
                date_from, date_to, initial_capital, leverage, backtest_mode,
                total_generated, total_tested, total_passed, total_failed,
                elapsed_seconds, created_at, completed_at,
                best_fitness, passed_count, failed_count, updated_at
            ) VALUES (?, 'pending', 'manual', ?,
                      'manual', 'web',
                      ?, ?, ?, ?, ?,
                      0, 0, 0, 0,
                      0, ?, NULL,
                      0, 0, 0, ?)
            """,
            (
                run_id,
                config_json,
                date_from,
                date_to,
                initial_capital,
                leverage,
                backtest_mode,
                now_iso,
                now_iso,
            ),
        )
        await conn.commit()
        logger.info("GeneratorStorage: manual run %s creado (pending)", run_id)

    # ── Métodos de consulta de trades (Fase 2) ─────────────────────────────────

    _TRADES_SORT_WHITELIST = frozenset(
        {"trade_idx", "entry_time", "exit_time", "pnl_net", "pnl_pct", "duration_seconds"}
    )
    _TRADES_ORDER_WHITELIST = frozenset({"asc", "desc"})

    async def list_strategy_trades(
        self,
        strategy_id: int,
        offset: int = 0,
        limit: int = 100,
        sort: str = "trade_idx",
        order: str = "asc",
        filters: dict | None = None,
    ) -> tuple[list[dict], int]:
        """Lista trades de una estrategia con paginación, ordenación y filtros.

        Retorna (rows, total_count). Lanza KeyError si strategy_id no existe.
        """
        conn = self._db._conn
        assert conn is not None

        # Verificar existencia
        async with conn.execute(
            "SELECT id FROM generator_strategies WHERE id = ?", (strategy_id,)
        ) as cur:
            if not await cur.fetchone():
                raise KeyError(f"Estrategia {strategy_id} no encontrada")

        # Validar sort/order (ya deben estar validados en la capa de rutas, doble seguro)
        if sort not in self._TRADES_SORT_WHITELIST:
            sort = "trade_idx"
        if order not in self._TRADES_ORDER_WHITELIST:
            order = "asc"

        where_clauses = ["strategy_id = ?"]
        params: list[Any] = [strategy_id]

        if filters:
            pnl_filter = filters.get("pnl_filter")
            if pnl_filter == "win":
                where_clauses.append("pnl_net > 0")
            elif pnl_filter == "loss":
                where_clauses.append("pnl_net < 0")
            elif pnl_filter == "breakeven":
                where_clauses.append("pnl_net = 0")

            if filters.get("exit_reason"):
                where_clauses.append("exit_reason = ?")
                params.append(filters["exit_reason"])

            if filters.get("direction"):
                where_clauses.append("direction = ?")
                params.append(filters["direction"])

            if filters.get("market_mode"):
                where_clauses.append("market_mode = ?")
                params.append(filters["market_mode"])

            if filters.get("is_partial") is not None:
                where_clauses.append("is_partial = ?")
                params.append(1 if filters["is_partial"] else 0)

        where_sql = " AND ".join(where_clauses)

        # COUNT
        async with conn.execute(
            f"SELECT COUNT(*) FROM generator_trades WHERE {where_sql}", params
        ) as cur:
            row = await cur.fetchone()
            total = row[0] if row else 0

        # SELECT
        query = (
            f"SELECT * FROM generator_trades WHERE {where_sql} "
            f"ORDER BY {sort} {order.upper()} "
            f"LIMIT ? OFFSET ?"
        )
        async with conn.execute(query, [*params, limit, offset]) as cur:
            rows = await cur.fetchall()
            cols = [d[0] for d in cur.description]
            result = [dict(zip(cols, r)) for r in rows]

        return result, total

    async def list_run_trades(
        self,
        run_id: str,
        offset: int = 0,
        limit: int = 100,
        sort: str = "trade_idx",
        order: str = "asc",
        filters: dict | None = None,
    ) -> tuple[list[dict], int]:
        """Lista trades de un run completo (cross-strategy) con paginación y filtros.

        Retorna (rows, total_count). Lanza KeyError si run_id no existe.
        Incluye strategy_name y strategy_id en cada row.
        """
        conn = self._db._conn
        assert conn is not None

        # Verificar existencia del run
        async with conn.execute(
            "SELECT id FROM generator_runs WHERE run_id = ?", (run_id,)
        ) as cur:
            if not await cur.fetchone():
                raise KeyError(f"Run {run_id} no encontrado")

        if sort not in self._TRADES_SORT_WHITELIST:
            sort = "trade_idx"
        if order not in self._TRADES_ORDER_WHITELIST:
            order = "asc"

        where_clauses = ["t.run_id = ?"]
        params: list[Any] = [run_id]

        if filters:
            pnl_filter = filters.get("pnl_filter")
            if pnl_filter == "win":
                where_clauses.append("t.pnl_net > 0")
            elif pnl_filter == "loss":
                where_clauses.append("t.pnl_net < 0")
            elif pnl_filter == "breakeven":
                where_clauses.append("t.pnl_net = 0")

            if filters.get("exit_reason"):
                where_clauses.append("t.exit_reason = ?")
                params.append(filters["exit_reason"])

            if filters.get("direction"):
                where_clauses.append("t.direction = ?")
                params.append(filters["direction"])

            if filters.get("market_mode"):
                where_clauses.append("t.market_mode = ?")
                params.append(filters["market_mode"])

            if filters.get("is_partial") is not None:
                where_clauses.append("t.is_partial = ?")
                params.append(1 if filters["is_partial"] else 0)

            if filters.get("strategy_id") is not None:
                where_clauses.append("t.strategy_id = ?")
                params.append(filters["strategy_id"])

        where_sql = " AND ".join(where_clauses)

        join_sql = (
            "FROM generator_trades t "
            "LEFT JOIN generator_strategies s ON s.id = t.strategy_id"
        )

        async with conn.execute(
            f"SELECT COUNT(*) {join_sql} WHERE {where_sql}", params
        ) as cur:
            row = await cur.fetchone()
            total = row[0] if row else 0

        query = (
            f"SELECT t.*, COALESCE(t.strategy_name, s.strategy_name) AS strategy_name_resolved, "
            f"s.id AS _strat_id "
            f"{join_sql} WHERE {where_sql} "
            f"ORDER BY t.{sort} {order.upper()} "
            f"LIMIT ? OFFSET ?"
        )
        async with conn.execute(query, [*params, limit, offset]) as cur:
            rows = await cur.fetchall()
            cols = [d[0] for d in cur.description]
            result = []
            for r in rows:
                d = dict(zip(cols, r))
                # Normalizar strategy_name y strategy_id
                d["strategy_name"] = d.pop("strategy_name_resolved", d.get("strategy_name"))
                if d.get("_strat_id") is not None:
                    d["strategy_id"] = d.pop("_strat_id")
                else:
                    d.pop("_strat_id", None)
                result.append(d)

        return result, total

    async def get_strategy_trades_stats(self, strategy_id: int) -> dict:
        """Estadísticas agregadas de trades de una estrategia (SQL puro, sin cargar todos).

        Lanza KeyError si strategy_id no existe.
        Retorna dict con métricas: total_trades, wins, losses, breakevens, win_rate,
        total_pnl_net, avg_pnl_net, best_trade_pnl, worst_trade_pnl,
        avg_duration_seconds, exit_reasons, by_direction, by_market_mode,
        first_entry_time, last_exit_time.
        """
        conn = self._db._conn
        assert conn is not None

        # Verificar existencia
        async with conn.execute(
            "SELECT id FROM generator_strategies WHERE id = ?", (strategy_id,)
        ) as cur:
            if not await cur.fetchone():
                raise KeyError(f"Estrategia {strategy_id} no encontrada")

        # Métricas agregadas principales
        async with conn.execute(
            """
            SELECT
                COUNT(*)                        AS total_trades,
                SUM(CASE WHEN pnl_net > 0 THEN 1 ELSE 0 END)  AS wins,
                SUM(CASE WHEN pnl_net < 0 THEN 1 ELSE 0 END)  AS losses,
                SUM(CASE WHEN pnl_net = 0 THEN 1 ELSE 0 END)  AS breakevens,
                SUM(pnl_net)                    AS total_pnl_net,
                AVG(pnl_net)                    AS avg_pnl_net,
                MAX(pnl_net)                    AS best_trade_pnl,
                MIN(pnl_net)                    AS worst_trade_pnl,
                AVG(duration_seconds)           AS avg_duration_seconds,
                MIN(entry_time)                 AS first_entry_time,
                MAX(exit_time)                  AS last_exit_time
            FROM generator_trades
            WHERE strategy_id = ?
            """,
            (strategy_id,),
        ) as cur:
            row = await cur.fetchone()
            cols = [d[0] for d in cur.description]
            agg = dict(zip(cols, row)) if row else {}

        total = agg.get("total_trades") or 0
        wins = agg.get("wins") or 0
        win_rate = round(wins / total * 100.0, 2) if total > 0 else 0.0
        total_pnl_net = agg.get("total_pnl_net") or 0.0

        # exit_reasons
        exit_reasons: dict[str, int] = {}
        async with conn.execute(
            """
            SELECT exit_reason, COUNT(*) AS cnt
            FROM generator_trades
            WHERE strategy_id = ?
            GROUP BY exit_reason
            ORDER BY cnt DESC
            """,
            (strategy_id,),
        ) as cur:
            for r in await cur.fetchall():
                key = r[0] or "unknown"
                exit_reasons[key] = r[1]

        # by_direction
        by_direction: dict[str, int] = {}
        async with conn.execute(
            """
            SELECT direction, COUNT(*) AS cnt
            FROM generator_trades
            WHERE strategy_id = ?
            GROUP BY direction
            """,
            (strategy_id,),
        ) as cur:
            for r in await cur.fetchall():
                dir_key = r[0] or "UNKNOWN"
                by_direction[dir_key] = r[1] or 0

        # by_market_mode
        by_market_mode: dict[str, int] = {}
        async with conn.execute(
            """
            SELECT market_mode, COUNT(*) AS cnt
            FROM generator_trades
            WHERE strategy_id = ?
            GROUP BY market_mode
            """,
            (strategy_id,),
        ) as cur:
            for r in await cur.fetchall():
                mode_key = r[0] or "UNKNOWN"
                by_market_mode[mode_key] = r[1] or 0

        return {
            "strategy_id": strategy_id,
            "total_trades": total,
            "wins": wins,
            "losses": agg.get("losses") or 0,
            "breakevens": agg.get("breakevens") or 0,
            "win_rate": win_rate,
            "total_pnl_net": total_pnl_net,
            "avg_pnl_net": agg.get("avg_pnl_net"),
            "best_trade_pnl": agg.get("best_trade_pnl"),
            "worst_trade_pnl": agg.get("worst_trade_pnl"),
            "avg_duration_seconds": agg.get("avg_duration_seconds"),
            "exit_reasons": exit_reasons,
            "by_direction": by_direction,
            "by_market_mode": by_market_mode,
            "first_entry_time": agg.get("first_entry_time"),
            "last_exit_time": agg.get("last_exit_time"),
        }

    async def request_stop(self, run_id: str) -> bool:
        """Escribe stop_requested=1 para cualquier run (manual o LLM).

        Alias genérico sobre request_llm_stop para uso desde generator_routes
        sin acoplamiento al tipo de run. El worker subprocess detecta el flag
        en su ciclo de sondeo.

        Retorna True si se actualizó alguna fila (el run existe).
        """
        return await self.request_llm_stop(run_id)

    async def mark_run_stopped(self, run_id: str) -> None:
        """Marca el run como stopped (usado cuando el subprocess es terminado externamente via SIGTERM).

        Solo actúa si el status actual NO es ya un estado terminal (completed/stopped/error/failed),
        para no sobreescribir un resultado ya guardado por el worker.
        """
        conn = self._db._conn
        assert conn is not None
        now_iso = datetime.now(timezone.utc).isoformat()
        await conn.execute(
            """
            UPDATE generator_runs
               SET status = 'stopped', completed_at = ?, updated_at = ?
             WHERE run_id = ?
               AND status NOT IN ('completed', 'stopped', 'error', 'failed')
            """,
            (now_iso, now_iso, run_id),
        )
        await conn.commit()
