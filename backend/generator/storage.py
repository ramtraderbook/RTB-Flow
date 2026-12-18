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
import functools
import hashlib
import json
import os
import time
import threading
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.generator.engine import GeneratorResult
    from backend.generator.models import LLMRunConfig
    from backend.generator.strategy_intent import StrategyIntent, StrategyRequest
    from backend.storage.database import Database

logger = get_logger(__name__)


BATCH_LAUNCH_LEASE_SECONDS = 120


def _yaml_direction(content: str | None) -> str | None:
    """Extrae sólo una dirección explícita del YAML de nivel superior."""
    if not isinstance(content, str):
        return None
    try:
        parsed = yaml.safe_load(content)
    except yaml.YAMLError:
        return None
    direction = parsed.get('direction') if isinstance(parsed, dict) else None
    return direction if isinstance(direction, str) and direction in ('LONG', 'SHORT') else None


def batch_heartbeat_now() -> str:
    """UTC wall-clock telemetry for batch worker liveness, not backtest time."""
    return datetime.now(timezone.utc).isoformat()


def process_creation_time(pid: int) -> int | None:
    """Return the OS process creation identity, or None if unavailable."""
    try:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                return None
            try:
                created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
                if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel_time), ctypes.byref(user_time)):
                    return None
                return (created.dwHighDateTime << 32) | created.dwLowDateTime
            finally:
                kernel.CloseHandle(handle)
        data = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8')
        return int(data[data.rfind(')') + 2:].split()[19])
    except (OSError, ValueError, IndexError, AttributeError):
        return None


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

SCHEMA_VERSION = 19
CROSS_RUN_IDENTITY_CACHE_LIMIT = 50000


class StrategyIntentConflictError(ValueError):
    """An idempotency key was reused for a different request payload."""


class ValidatedCandidateExportError(ValueError):
    """A retained VALIDATED authority no longer proves its exact YAML export."""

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

CREATE_STRATEGY_FALLBACK_INTENT_REFS = """
CREATE TABLE IF NOT EXISTS strategy_fallback_intent_refs (
    run_id TEXT PRIMARY KEY,
    source_run_id TEXT NOT NULL,
    source_request_payload_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

CREATE_GENERATOR_MILESTONES = """
CREATE TABLE IF NOT EXISTS generator_milestones (
    run_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    state_version INTEGER NOT NULL DEFAULT 0,
    next_rank INTEGER NOT NULL DEFAULT 1,
    shortlist_sha256 TEXT,
    validated_candidate_id TEXT,
    lease_owner TEXT,
    lease_until TEXT,
    terminal_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES generator_runs(run_id) ON DELETE CASCADE
);
"""

CREATE_SCREENING_SHORTLIST = """
CREATE TABLE IF NOT EXISTS screening_shortlist (
    run_id TEXT NOT NULL,
    rank INTEGER NOT NULL,
    strategy_id INTEGER NOT NULL,
    yaml_sha256 TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    priority_key_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, rank),
    UNIQUE (run_id, strategy_id),
    FOREIGN KEY (run_id) REFERENCES generator_runs(run_id) ON DELETE CASCADE,
    FOREIGN KEY (strategy_id) REFERENCES generator_strategies(id) ON DELETE CASCADE
);
"""

CREATE_FRESH_VALIDATION_ATTEMPTS = """
CREATE TABLE IF NOT EXISTS fresh_validation_attempts (
    attempt_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    rank INTEGER NOT NULL,
    attempt_no INTEGER NOT NULL,
    strategy_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    expected_binding_json TEXT NOT NULL,
    nautilus_run_id TEXT,
    artifact_dir TEXT,
    receipt_json TEXT,
    receipt_sha256 TEXT,
    dispatch_id TEXT UNIQUE,
    dispatch_owner TEXT,
    dispatch_lease_until TEXT,
    dispatch_started_at TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    UNIQUE (run_id, rank, attempt_no),
    FOREIGN KEY (run_id) REFERENCES generator_runs(run_id) ON DELETE CASCADE
);
"""

CREATE_VALIDATED_CANDIDATES = """
CREATE TABLE IF NOT EXISTS validated_candidates (
    candidate_id TEXT PRIMARY KEY,
    run_id TEXT UNIQUE NOT NULL,
    strategy_id INTEGER NOT NULL,
    attempt_id TEXT UNIQUE NOT NULL,
    status TEXT NOT NULL CHECK (status = 'VALIDATED'),
    receipt_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES generator_runs(run_id) ON DELETE CASCADE,
    FOREIGN KEY (attempt_id) REFERENCES fresh_validation_attempts(attempt_id)
);
"""

CREATE_MILESTONE_AUDIT = """
CREATE TABLE IF NOT EXISTS milestone_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    event TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES generator_runs(run_id) ON DELETE CASCADE
);
"""

CREATE_FRESH_REPLAY_GENERATIONS = """
CREATE TABLE IF NOT EXISTS fresh_replay_generations (
    generation_id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL,
    generation_no INTEGER NOT NULL,
    sealed_binding_sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    supersedes_id TEXT,
    UNIQUE(operation_id, generation_no)
);
"""

CREATE_FRESH_DAILY_CHECKPOINTS = """
CREATE TABLE IF NOT EXISTS fresh_daily_checkpoints (
    generation_id TEXT NOT NULL,
    day_index INTEGER NOT NULL,
    interval_from TEXT NOT NULL,
    interval_to TEXT NOT NULL,
    progress_json TEXT NOT NULL,
    previous_sha256 TEXT,
    checkpoint_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(generation_id, day_index)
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


def shared_write(method):
    """Run a GeneratorStorage write on the Lab's shared connection as one serialized unit.

    The shared aiosqlite connection is used by every coroutine of the Lab. Holding
    Database.write_transaction for the whole method stops two writers from interleaving
    inside one implicit transaction, and rolls back only this method's uncommitted work if
    it fails or is cancelled. Nested decorated calls in the same task join the outer unit.
    """
    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        from backend.storage.database import shared_write_transaction

        conn = self._db._conn
        assert conn is not None
        # The write turn belongs to the connection, so this works the same with a real
        # Database or a lightweight wrapper around the connection (tests, worker).
        async with shared_write_transaction(conn):
            return await method(self, *args, **kwargs)
    return wrapper


# Per-task admission guard, inherited by the existing storage calls without changing callers.
from contextvars import ContextVar
admission_guard_context = ContextVar('generator_admission_guard', default=None)

# Same contention tolerance as the shared connection (backend/storage/database.py, busy_timeout 10000 ms).
DEDICATED_BUSY_TIMEOUT_S = 10.0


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
            current_version = 12
        if current_version < 13:
            await self._migrate_to_v13(conn)
            current_version = 13
        if current_version < 14:
            await self._migrate_to_v14(conn)
            current_version = 14
        if current_version < 15:
            await self._migrate_to_v15(conn)
            current_version = 15
        if current_version < 16:
            await self._migrate_to_v16(conn)
            current_version = 16
        if current_version < 17:
            await self._migrate_to_v17(conn)
            current_version = 17
        if current_version < 18:
            await self._migrate_to_v18(conn)
        if current_version < 19:
            await self._migrate_to_v19(conn)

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
        await conn.execute(CREATE_STRATEGY_FALLBACK_INTENT_REFS)
        await conn.execute("PRAGMA user_version = 12;")

    async def _migrate_to_v13(self, conn: Any) -> None:
        """Add durable screening-milestone state without touching legacy rows."""
        for statement in (
            CREATE_GENERATOR_MILESTONES,
            CREATE_SCREENING_SHORTLIST,
            CREATE_FRESH_VALIDATION_ATTEMPTS,
            CREATE_VALIDATED_CANDIDATES,
            CREATE_MILESTONE_AUDIT,
        ):
            await conn.execute(statement)
        await conn.execute("PRAGMA user_version = 13;")

    async def _migrate_to_v14(self, conn: Any) -> None:
        """Add observational Fresh replay generations and checkpoint chains."""
        await conn.execute(CREATE_FRESH_REPLAY_GENERATIONS)
        await conn.execute(CREATE_FRESH_DAILY_CHECKPOINTS)
        await conn.execute("PRAGMA user_version = 14;")

    async def _migrate_to_v15(self, conn: Any) -> None:
        """Add immutable references from fallback runs to their original intent."""
        await conn.execute(CREATE_STRATEGY_FALLBACK_INTENT_REFS)
        await conn.execute("PRAGMA user_version = 15;")

    async def _migrate_to_v16(self, conn: Any) -> None:
        """Add durable single-flight identity and lease to Fresh dispatch."""
        columns = await self._get_table_columns(conn, "fresh_validation_attempts")
        for name, ddl in (
            ("dispatch_id", "TEXT"),
            ("dispatch_owner", "TEXT"),
            ("dispatch_lease_until", "TEXT"),
            ("dispatch_started_at", "TEXT"),
        ):
            if name not in columns:
                await conn.execute(
                    f"ALTER TABLE fresh_validation_attempts ADD COLUMN {name} {ddl};"
                )
        await conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_fresh_attempt_dispatch_id "
            "ON fresh_validation_attempts(dispatch_id) WHERE dispatch_id IS NOT NULL"
        )
        await conn.execute("PRAGMA user_version = 16;")

    async def _migrate_to_v17(self, conn: Any) -> None:
        columns = await self._get_table_columns(conn, 'generator_runs')
        if 'worker_nonce' not in columns:
            await conn.execute('ALTER TABLE generator_runs ADD COLUMN worker_nonce TEXT')
        if 'worker_handshake' not in columns:
            await conn.execute('ALTER TABLE generator_runs ADD COLUMN worker_handshake INTEGER DEFAULT 0')
        await conn.execute('PRAGMA user_version = 17')

    async def _migrate_to_v18(self, conn: Any) -> None:
        """Add nullable batch-worker identity and heartbeat telemetry."""
        columns = await self._get_table_columns(conn, 'generator_runs')
        for name, ddl in (('worker_pid', 'INTEGER'), ('worker_created', 'INTEGER'),
                          ('worker_heartbeat_at', 'TEXT')):
            if name not in columns:
                await conn.execute(f'ALTER TABLE generator_runs ADD COLUMN {name} {ddl}')
        await conn.execute('PRAGMA user_version = 18')

    async def _migrate_to_v19(self, conn: Any) -> None:
        """Add a durable pre-spawn batch launch lease."""
        columns = await self._get_table_columns(conn, 'generator_runs')
        for name in ('launch_nonce', 'launch_started_at'):
            if name not in columns:
                await conn.execute(f'ALTER TABLE generator_runs ADD COLUMN {name} TEXT')
        await conn.execute('PRAGMA user_version = 19')

    @shared_write
    async def record_batch_launch_lease(self, run_id: str, nonce: str) -> None:
        conn = self._db._conn
        cur = await conn.execute("UPDATE generator_runs SET launch_nonce=?, launch_started_at=? WHERE run_id=? AND status='pending'", (nonce, datetime.now(timezone.utc).isoformat(), run_id))
        if cur.rowcount != 1:
            raise ValueError('batch launch reservation unavailable')

    async def get_batch_worker_liveness(self, run_id: str) -> dict | None:
        """Return persisted telemetry without inferring worker liveness."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            'SELECT worker_pid, worker_created, worker_heartbeat_at FROM generator_runs WHERE run_id = ?',
            (run_id,),
        ) as cur:
            row = await cur.fetchone()
        return dict(zip(('worker_pid', 'worker_created', 'worker_heartbeat_at'), row)) if row else None

    @shared_write
    async def record_batch_launch_identity(self, run_id: str, pid: int, created: int | None) -> None:
        """Publish launcher telemetry without overwriting the worker's identity."""
        conn = self._db._conn
        assert conn is not None
        cur = await conn.execute('UPDATE generator_runs SET worker_pid=?, worker_created=? WHERE run_id=? AND worker_pid IS NULL', (pid, created, run_id))
        if cur.rowcount == 0:
            current = await self.get_batch_worker_liveness(run_id)
            if current is None:
                raise ValueError('batch run missing after spawn')
            if (current['worker_pid'], current['worker_created']) != (pid, created):
                logger.warning('Batch identity disagreement for %s: launcher=%s/%s worker=%s/%s', run_id, pid, created, current['worker_pid'], current['worker_created'])

    @shared_write
    async def force_stop_legacy_batch(self, run_id: str, heartbeat: str | None = None) -> bool:
        """Clear only the observed unidentified batch, without a launch lease."""
        conn = self._db._conn
        now = batch_heartbeat_now()
        cur = await conn.execute("""UPDATE generator_runs SET status='stopped', completed_at=?, updated_at=?
            WHERE run_id=? AND run_type IN ('manual','auto') AND status IN ('pending','in_progress','running','paused')
              AND worker_pid IS NULL AND worker_created IS NULL AND worker_heartbeat_at IS ?
              AND launch_nonce IS NULL AND launch_started_at IS NULL""", (now, now, run_id, heartbeat))
        return cur.rowcount == 1

    @shared_write
    async def record_worker_launch(self, run_id: str, nonce: str) -> None:
        conn = self._db._conn
        cur = await conn.execute("UPDATE generator_runs SET worker_nonce=?, worker_handshake=0 WHERE run_id=? AND status='in_progress'", (nonce, run_id))
        if cur.rowcount != 1:
            raise ValueError('worker launch reservation unavailable')

    @shared_write
    async def record_worker_handshake(self, run_id: str, nonce: str) -> bool:
        conn = self._db._conn
        cur = await conn.execute("UPDATE generator_runs SET worker_handshake=1 WHERE run_id=? AND worker_nonce=? AND worker_handshake=0 AND status='in_progress'", (run_id, nonce))
        return cur.rowcount == 1

    async def get_recoverable_classic_runs(self) -> list[dict]:
        conn = self._db._conn
        async with conn.execute("""SELECT r.run_id, r.worker_nonce, r.worker_handshake, r.status
            FROM generator_runs r LEFT JOIN generator_milestones m ON m.run_id=r.run_id
            WHERE r.run_type='llm' AND (r.status IN ('in_progress','running')
              OR (r.worker_nonce IS NOT NULL AND r.status IN ('completed','stopped','error','failed','interrupted')))
              AND m.run_id IS NULL ORDER BY r.created_at, r.run_id""") as cur:
            rows = await cur.fetchall()
        return [dict(zip(('run_id', 'worker_nonce', 'worker_handshake', 'status'), row)) for row in rows]

    @shared_write
    async def clear_terminal_worker_lease(self, run_id: str, nonce: str) -> bool:
        """Forget only the same terminal reservation after verified lease cleanup."""
        conn = self._db._conn
        cur = await conn.execute("""UPDATE generator_runs SET worker_nonce=NULL, worker_handshake=0
            WHERE run_id=? AND worker_nonce=?
              AND status IN ('completed','stopped','error','failed','interrupted')""", (run_id, nonce))
        return cur.rowcount == 1

    @shared_write
    async def claim_classic_resume(self, run_id: str, nonce: str, snapshot: dict | None = None) -> bool:
        """Compare-and-set terminal → in_progress para `auto-run --resume` (exclusivo).

        Sólo runs LLM classic terminales, sin worker de la API asociado y sin milestone.
        """
        conn = self._db._conn
        assert conn is not None
        now = datetime.now(timezone.utc).isoformat()
        # Flags de control viejos (un stop de la web del run anterior) no deben
        # frenar el resume apenas arranca; el snapshot los restaura si no arranca.
        cur = await conn.execute("""UPDATE generator_runs SET status='in_progress', completed_at=NULL, updated_at=?, worker_nonce=?, worker_handshake=1,
                stop_requested=0, pause_requested=0
            WHERE run_id=? AND run_type='llm' AND worker_nonce IS NULL
              AND status IN ('completed','stopped','error','failed','interrupted')
              AND (? IS NULL OR (status IS ? AND updated_at IS ? AND completed_at IS ?))
              AND NOT EXISTS (SELECT 1 FROM generator_milestones WHERE run_id=generator_runs.run_id)""",
            (now, nonce, run_id, snapshot and snapshot.get('status'), snapshot and snapshot.get('status'),
             snapshot and snapshot.get('updated_at'), snapshot and snapshot.get('completed_at')))
        return cur.rowcount == 1

    @shared_write
    async def record_classic_resume_stop(self, run_id: str, nonce: str, stop_reason: str) -> bool:
        """Registra el stop_reason del resume (como el worker), sólo para el owner indicado."""
        conn = self._db._conn
        assert conn is not None
        now = datetime.now(timezone.utc).isoformat()
        status = 'stopped' if stop_reason in ('stopped', 'error') else 'completed'
        cur = await conn.execute("""UPDATE generator_runs SET status=?, stop_reason=?, updated_at=?
            WHERE run_id=? AND run_type='llm' AND worker_nonce=?
              AND status IN ('completed','stopped','error','failed','interrupted')""",
            (status, stop_reason, now, run_id, nonce))
        return cur.rowcount == 1

    @shared_write
    async def release_classic_resume(self, run_id: str, nonce: str, snapshot: dict | None = None) -> bool:
        """Liberar solamente el owner indicado; restaurar snapshot si no arrancó."""
        conn = self._db._conn
        assert conn is not None
        if snapshot is not None:
            cur = await conn.execute("""UPDATE generator_runs SET status=?, completed_at=?, updated_at=?,
                worker_nonce=NULL, worker_handshake=?, stop_requested=?, pause_requested=?
                WHERE run_id=? AND run_type='llm' AND worker_nonce=? AND status='in_progress'""",
                (snapshot['status'], snapshot['completed_at'], snapshot['updated_at'],
                 snapshot.get('worker_handshake'), snapshot.get('stop_requested') or 0,
                 snapshot.get('pause_requested') or 0, run_id, nonce))
        else:
            now = datetime.now(timezone.utc).isoformat()
            cur = await conn.execute("""UPDATE generator_runs SET status='interrupted', updated_at=?,
                worker_nonce=NULL, worker_handshake=0 WHERE run_id=? AND run_type='llm'
                AND worker_nonce=? AND status='in_progress'""", (now, run_id, nonce))
        return cur.rowcount == 1

    @shared_write
    async def discard_unfinished_iterations(self, run_id: str, nonce: str, iterations: list[int], estimate: float, operator_value: float, cost_source: str) -> list[dict]:
        """Descarta únicamente filas planificadas bajo la propiedad del resume."""
        conn = self._db._conn
        assert conn is not None
        originals = []
        try:
            for number in iterations:
                async with conn.execute("""SELECT iteration, outcome, rejection_layer, rejection_details, cost_usd
                    FROM llm_iterations WHERE run_id=? AND iteration=?
                      AND outcome IN ('backtesting','in_progress','prompting','validating')
                      AND EXISTS (SELECT 1 FROM generator_runs WHERE run_id=? AND worker_nonce=? AND status='in_progress')""",
                    (run_id, number, run_id, nonce)) as cur:
                    row = await cur.fetchone()
                if row is None:
                    raise ValueError('Cannot discard: iteration or ownership changed after preflight')
                original = dict(zip(('iteration', 'outcome', 'rejection_layer', 'rejection_details', 'cost_usd'), row))
                details = json.dumps({'layer': 'interrupted', 'payload': {'cost_usd_charged': estimate,
                                      'cost_source': cost_source, 'operator_value': operator_value},
                                      'summary': 'interrupted during evaluation; discarded on resume'})
                cur = await conn.execute("""UPDATE llm_iterations SET outcome='fail_backtest', rejection_layer='interrupted',
                    rejection_details=?, cost_usd=? WHERE run_id=? AND iteration=? AND outcome=?
                    AND EXISTS (SELECT 1 FROM generator_runs WHERE run_id=? AND worker_nonce=? AND status='in_progress')""",
                    (details, estimate, run_id, number, original['outcome'], run_id, nonce))
                if cur.rowcount != 1:
                    raise ValueError('Cannot discard: iteration or ownership changed after preflight')
                originals.append(original)
        except BaseException:
            raise
        return originals

    @shared_write
    async def restore_discarded_iterations(self, run_id: str, nonce: str, originals: list[dict]) -> None:
        """Restaura los valores originales sólo mientras el nonce conserve ownership."""
        conn = self._db._conn
        assert conn is not None
        try:
            for row in originals:
                cur = await conn.execute("""UPDATE llm_iterations SET outcome=?, rejection_layer=?, rejection_details=?, cost_usd=?
                    WHERE run_id=? AND iteration=? AND EXISTS
                    (SELECT 1 FROM generator_runs WHERE run_id=? AND worker_nonce=? AND status='in_progress')""",
                    (row['outcome'], row['rejection_layer'], row['rejection_details'], row['cost_usd'],
                     run_id, row['iteration'], run_id, nonce))
                if cur.rowcount != 1:
                    raise RuntimeError('Cannot restore discarded iteration: ownership lost')
        except BaseException:
            raise

    @shared_write
    async def resolve_worker_interrupted(self, run_id: str, nonce: str | None, handshake: int | None) -> bool:
        conn = self._db._conn
        now = datetime.now(timezone.utc).isoformat()
        cur = await conn.execute("""UPDATE generator_runs SET status='interrupted',
            error_message='LLM worker interrupted by operator', completed_at=?, updated_at=?
            WHERE run_id=? AND worker_nonce IS ? AND worker_handshake IS ?
              AND run_type='llm' AND status IN ('in_progress','running')
              AND NOT EXISTS (SELECT 1 FROM generator_milestones WHERE run_id=generator_runs.run_id)""",
            (now, now, run_id, nonce, handshake))
        return cur.rowcount == 1

    @shared_write
    async def mark_worker_interrupted(self, run_id: str, nonce: str) -> bool:
        conn = self._db._conn
        now = datetime.now(timezone.utc).isoformat()
        cur = await conn.execute("""UPDATE generator_runs SET status='error',
            error_message='LLM worker interrupted after backend restart', completed_at=?, updated_at=?
            WHERE run_id=? AND worker_nonce=? AND worker_handshake=1
              AND status IN ('in_progress','running')""", (now, now, run_id, nonce))
        return cur.rowcount == 1

    @shared_write
    async def save_stopped_llm_iteration(
        self, *, run_id: str, iteration: int, strategy_name: str,
        yaml_content: str, cost_usd: float, latency_ms: float,
        tokens_in: int, tokens_out: int, audit_blob: str,
    ) -> None:
        """Cierra una evaluación detenida sin crear estrategia ni silenciar errores."""
        conn = self._db._conn
        assert conn is not None
        await conn.execute(
            """INSERT OR REPLACE INTO llm_iterations (
                run_id, iteration, strategy_name, yaml_content, raw_yaml,
                passes_filters, accepted, created_at, outcome, rejection_layer,
                rejection_details, cost_usd, latency_ms, tokens_in, tokens_out, llm_audit_json
            ) VALUES (?, ?, ?, ?, ?, 0, 0, ?, 'skipped', 'stopped', ?, ?, ?, ?, ?, ?)""",
            (run_id, iteration, strategy_name, yaml_content, yaml_content,
             datetime.now(timezone.utc).isoformat(),
             json.dumps({'layer': 'stopped', 'summary': 'stopped by operator during Cribado evaluation',
                         'payload': None}),
             cost_usd, latency_ms, tokens_in, tokens_out, audit_blob),
        )
        # Fail-closed: si no se pudo persistir, el loop no informa STOPPED exitoso.

    @shared_write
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
        raise_on_error: bool = False,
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
            rejection_layer:  Capa que rechazó, por ejemplo 'config', 'parse', 'syntactic',
                              'archetype', 'fire_rate', 'provider' o 'cribado_gate'.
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
                    cost_usd, latency_ms, tokens_in, tokens_out, llm_audit_json, filter_failures
                ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?,
                          (SELECT filter_failures FROM llm_iterations WHERE run_id = ? AND iteration = ?))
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
                    run_id,
                    iteration_number,
                ),
            )
        except Exception as exc:
            if raise_on_error:
                raise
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

    @shared_write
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

        except Exception:
            raise

        logger.info(
            "GeneratorStorage: run %s guardado (id=%d, strategies=%d, trades=%d)",
            result.run_id, run_db_id, len(result.all_results), total_trades_inserted,
        )
        return run_db_id

    # ── Métodos LLM ───────────────────────────────────────────────────────────

    @shared_write
    async def save_llm_run(self, run_config: "LLMRunConfig", *, admission_guard=None) -> str:
        """Persiste un nuevo run LLM en generator_runs. Retorna run_id."""
        admission_guard = admission_guard or admission_guard_context.get()
        if admission_guard is not None:
            await admission_guard()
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
        if admission_guard is not None:
            await admission_guard()
        logger.info("GeneratorStorage: LLM run %s creado", run_config.run_id)
        return run_config.run_id

    async def admit_request_aware_llm_run(
        self,
        run_config: "LLMRunConfig",
        intent: "StrategyIntent",
        runtime_config: dict[str, Any],
        *,
        create_milestone: bool = False,
        legacy_request: "StrategyRequest | None" = None,
        legacy_run_config: "LLMRunConfig | None" = None,
        admission_guard=None,
    ) -> tuple[str, str, bool]:
        """Atomically persist a complete run and its immutable human intent."""
        admission_guard = admission_guard or admission_guard_context.get()
        async with self._request_admission_lock:
            return await self._admit_request_aware_llm_run_locked(
                run_config, intent, runtime_config, create_milestone=create_milestone,
                legacy_request=legacy_request, legacy_run_config=legacy_run_config,
                admission_guard=admission_guard,
            )

    async def _admit_request_aware_llm_run_locked(
        self,
        run_config: "LLMRunConfig",
        intent: "StrategyIntent",
        runtime_config: dict[str, Any],
        *,
        create_milestone: bool = False,
        legacy_request: "StrategyRequest | None" = None,
        legacy_run_config: "LLMRunConfig | None" = None,
        admission_guard=None,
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
        if create_milestone and run_config.holdout_window is not None:
            # Admission identity remains expressed in the operator's requested
            # range; the split is a derived execution policy, not a new request.
            stable_config["date_from"] = intent.date_window.date_from.isoformat()
            stable_config["date_to"] = intent.date_window.date_to.isoformat()
            stable_config.pop("design_window", None)
            stable_config.pop("holdout_window", None)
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
            stored_admission = json.loads(existing[3]).get("admission_sha256")
            if existing[2] != request_hash and legacy_request is not None and legacy_run_config is not None:
                legacy_hash = request_payload_sha256(legacy_request)
                legacy_stable = legacy_run_config.to_db_dict()
                legacy_stable.update(runtime_config)
                for field in (
                    "run_id", "request_id", "status", "created_at", "updated_at",
                    "best_fitness", "passed_count", "failed_count",
                ):
                    legacy_stable.pop(field, None)
                legacy_admission = hashlib.sha256(json.dumps(
                    {"request": legacy_hash, "executable_config": legacy_stable},
                    sort_keys=True, separators=(",", ":"), default=str,
                ).encode()).hexdigest()
                if existing[2] == legacy_hash:
                    if stored_admission != legacy_admission:
                        raise StrategyIntentConflictError(
                            "idempotency_key is already bound to different executable configuration"
                        )
                    return str(existing[0]), str(existing[1]), False
            if existing[2] != request_hash:
                raise StrategyIntentConflictError(
                    "idempotency_key is already bound to a different StrategyRequest"
                )
            if stored_admission != admission_hash:
                raise StrategyIntentConflictError(
                    "idempotency_key is already bound to different executable configuration"
                )
            return str(existing[0]), str(existing[1]), False

        now_iso = intent.created_at.isoformat()
        config_json = json.dumps(config_dict, sort_keys=True, separators=(",", ":"), default=str)
        # A dedicated connection prevents unrelated commits on Database's shared
        # connection from committing only one half of this two-row transaction.
        import aiosqlite
        tx = await aiosqlite.connect(self._db._path, timeout=DEDICATED_BUSY_TIMEOUT_S)
        try:
            await tx.execute("PRAGMA foreign_keys=ON")
            await tx.execute("BEGIN IMMEDIATE")
            if admission_guard is not None:
                await admission_guard()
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
            if create_milestone:
                await tx.execute(
                    """INSERT INTO generator_milestones (
                           run_id, state, state_version, next_rank, created_at, updated_at
                       ) VALUES (?, 'GENERATING', 0, 1, ?, ?)""",
                    (run_config.run_id, now_iso, now_iso),
                )
            if admission_guard is not None:
                await admission_guard()
            await tx.commit()
        except Exception as exc:
            await tx.rollback()
            from starlette.exceptions import HTTPException
            if isinstance(exc, HTTPException):
                raise
            async with conn.execute(
                "SELECT i.run_id, i.request_id, i.request_payload_sha256, r.config_json "
                "FROM strategy_intents i JOIN generator_runs r ON r.run_id = i.run_id "
                "WHERE i.idempotency_key = ?",
                (intent.idempotency_key,),
            ) as cur:
                raced = await cur.fetchone()
            if raced:
                if (
                    raced[2] == request_hash
                    and json.loads(raced[3]).get("admission_sha256") == admission_hash
                ):
                    return str(raced[0]), str(raced[1]), False
                raise StrategyIntentConflictError(
                    "idempotency_key is already bound to different executable configuration"
                ) from exc
            raise
        finally:
            await tx.close()
        return run_config.run_id, intent.request_id, True

    async def admit_screening_milestone(
        self,
        run_config: "LLMRunConfig",
        intent: "StrategyIntent",
        runtime_config: dict[str, Any],
        *, admission_guard=None,
    ) -> tuple[str, str, bool]:
        """Atomically persist the run, intent, and milestone authority row."""
        return await self.admit_request_aware_llm_run(
            run_config, intent, runtime_config, create_milestone=True, admission_guard=admission_guard
        )

    async def admit_fallback_screening_milestone(
        self, *, source_run_id: str, fallback_run_id: str,
        generated_strategies: list[dict[str, str]],
        acceptance_examples: dict[str, list[dict[str, Any]]],
    ) -> bool:
        """Create one provider-free run that references an existing sealed intent."""
        if not generated_strategies:
            raise ValueError("fallback run requires authored candidates")
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT * FROM generator_runs WHERE run_id=?", (source_run_id,)
        ) as cursor:
            source = await cursor.fetchone()
            columns = [item[0] for item in cursor.description or ()]
        if source is None:
            raise ValueError("fallback source run is missing")
        intent = await self.get_strategy_intent(source_run_id)
        from backend.generator.strategy_intent import request_payload_sha256
        source_hash = request_payload_sha256(intent)
        async with conn.execute(
            "SELECT source_run_id,source_request_payload_sha256 FROM strategy_fallback_intent_refs WHERE run_id=?",
            (fallback_run_id,),
        ) as cursor:
            existing = await cursor.fetchone()
        if existing:
            if tuple(existing) != (source_run_id, source_hash):
                raise StrategyIntentConflictError("fallback run is bound to another StrategyIntent")
            return False
        row = dict(zip(columns, source))
        row.pop("id", None)
        runtime = json.loads(row["config_json"])
        runtime.update({
            "run_id": fallback_run_id,
            "provider": "none",
            "bundle_source": "codex-fallback",
            "generated_strategies": generated_strategies,
            "acceptance_examples": acceptance_examples,
            "result_class": "SCREENING",
            "result_usage": "SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED",
        })
        now = datetime.now(timezone.utc).isoformat()
        row.update({
            "run_id": fallback_run_id,
            "status": "staged",
            "config_json": json.dumps(runtime, sort_keys=True, separators=(",", ":"), default=str),
            "created_at": now,
            "updated_at": now,
            "completed_at": None,
            "total_generated": 0,
            "total_tested": 0,
            "total_passed": 0,
            "total_failed": 0,
            "elapsed_seconds": 0,
            "best_fitness": 0,
            "passed_count": 0,
            "failed_count": 0,
            "error_message": None,
            "stop_reason": None,
            "stop_requested": 0,
            "pause_requested": 0,
        })
        names = list(row)
        placeholders = ",".join("?" for _ in names)
        import aiosqlite
        tx = await aiosqlite.connect(self._db._path, timeout=DEDICATED_BUSY_TIMEOUT_S)
        try:
            await tx.execute("BEGIN IMMEDIATE")
            await tx.execute(
                f"INSERT INTO generator_runs ({','.join(names)}) VALUES ({placeholders})",
                tuple(row[name] for name in names),
            )
            await tx.execute(
                "INSERT INTO strategy_fallback_intent_refs VALUES(?,?,?,?)",
                (fallback_run_id, source_run_id, source_hash, now),
            )
            await tx.execute(
                """INSERT INTO generator_milestones
                (run_id,state,state_version,next_rank,created_at,updated_at)
                VALUES(?,'GENERATING',0,1,?,?)""",
                (fallback_run_id, now, now),
            )
            await tx.commit()
        except Exception:
            await tx.rollback()
            raise
        finally:
            await tx.close()
        return True

    async def get_milestone(self, run_id: str) -> dict[str, Any] | None:
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT * FROM generator_milestones WHERE run_id = ?", (run_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row is None:
                return None
            columns = [item[0] for item in cursor.description or ()]
            return dict(zip(columns, row))

    async def claim_milestone(
        self, run_id: str, owner: str, *, lease_seconds: int
    ) -> bool:
        now = datetime.now(timezone.utc)
        lease_until = (now + timedelta(seconds=lease_seconds)).isoformat()
        rowcount = await self._milestone_write(
            """UPDATE generator_milestones
                  SET lease_owner=?, lease_until=?, updated_at=?
                WHERE run_id=?
                  AND (lease_owner IS NULL OR lease_owner=? OR lease_until < ?)""",
            (owner, lease_until, now.isoformat(), run_id, owner, now.isoformat()),
        )
        return rowcount == 1

    async def _milestone_write(self, sql: str, params: tuple) -> int:
        """Isolate milestone writes from concurrent shared-connection transactions."""
        import aiosqlite

        async def connect():
            return await aiosqlite.connect(self._db._path, timeout=DEDICATED_BUSY_TIMEOUT_S)

        opening = asyncio.create_task(connect())
        try:
            tx = await asyncio.shield(opening)
        except asyncio.CancelledError:
            tx = await opening
            await tx.close()
            raise
        try:
            await tx.execute("BEGIN IMMEDIATE")
            cursor = await tx.execute(sql, params)
            rowcount = cursor.rowcount
            await tx.commit()
            return rowcount
        except Exception:
            await tx.rollback()
            raise
        finally:
            # Close is queued after any cancelled statement, releasing its lock too.
            await tx.close()

    async def get_latest_milestone(self) -> dict[str, Any] | None:
        """Return the durable newest milestone for passive client rehydration."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT * FROM generator_milestones ORDER BY updated_at DESC, run_id DESC LIMIT 1"
        ) as cursor:
            row = await cursor.fetchone()
            columns = [item[0] for item in cursor.description or ()]
        return dict(zip(columns, row)) if row else None

    async def list_nonterminal_milestones(self) -> list[str]:
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """SELECT run_id FROM generator_milestones
                 WHERE state NOT IN ('VALIDATED', 'COMPLETED_NO_VALIDATED_CANDIDATE', 'FAILED')
                 ORDER BY created_at, run_id"""
        ) as cursor:
            return [str(row[0]) for row in await cursor.fetchall()]

    async def release_milestone(self, run_id: str, owner: str) -> None:
        await self._milestone_write(
            """UPDATE generator_milestones
                  SET lease_owner=NULL, lease_until=NULL, updated_at=?
                WHERE run_id=? AND lease_owner=?""",
            (datetime.now(timezone.utc).isoformat(), run_id, owner),
        )

    async def list_screening_candidates(self, run_id: str) -> list[dict[str, Any]]:
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """SELECT id AS strategy_id, yaml_content, fitness_json, result_class
                 FROM generator_strategies
                WHERE run_id=? AND result_class='SCREENING'
                ORDER BY id""",
            (run_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            columns = [item[0] for item in cursor.description or ()]
        result = []
        from backend.generator.screening_priority import (
            canonical_yaml_sha256,
            diversity_fingerprint,
        )
        for row in rows:
            item = dict(zip(columns, row))
            try:
                payload = json.loads(item.get("fitness_json") or "{}")
            except Exception:
                payload = {}
            item["screening_evidence"] = payload.get("screening_evidence") or {}
            try:
                item["yaml_sha256"] = canonical_yaml_sha256(item["yaml_content"])
                item["diversity_key"] = diversity_fingerprint(item["yaml_content"])
            except Exception:
                item["yaml_sha256"] = ""
                item["diversity_key"] = ""
            result.append(item)
        return result

    async def find_cross_run_match(self, run_id: str, yaml_content: str) -> dict[str, Any] | None:
        """Find a persisted evaluated strategy, preferring exact identity over thesis."""
        from backend.generator.screening_priority import canonical_yaml_sha256, thesis_fingerprint
        from backend.generator.replay_approval import run_economics, operator_filters_from_run_config
        from dataclasses import asdict
        import yaml

        def context(raw):
            try:
                config = json.loads(raw)
                if not isinstance(config, dict):
                    return None
                dates = (config['date_from'], config['date_to'])
                if not all(isinstance(x, str) and x for x in dates):
                    return None
                capital, leverage = config['initial_capital'], config['leverage']
                if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not 0 < x < float('inf') for x in (capital, leverage)):
                    return None
                filters = operator_filters_from_run_config(config)
                if filters is None:
                    return None
                extra = {name: config.get(name, {}) for name in ('screening_gates', 'indicator_filters')}
                if any(not isinstance(value, dict) for value in extra.values()):
                    return None
                return json.dumps([dates, run_economics(config)[0], capital, leverage, asdict(filters), extra], sort_keys=True, allow_nan=False)
            except (ValueError, TypeError, KeyError, OverflowError):
                return None

        conn = self._db._conn
        assert conn is not None
        async with conn.execute('SELECT run_id, config_json FROM generator_runs') as cursor:
            configs = await cursor.fetchall()
        contexts = await asyncio.to_thread(lambda: {key: context(raw) for key, raw in configs})
        current = contexts.get(run_id)
        # Bounded lookup (S7): only runs with the same evaluation context
        # (window, economics, filters) are read at all. Duplicates require
        # that context by owner decision, and the same-thesis annotation is
        # scoped to it too, so unrelated history is never fetched or parsed.
        compatible_runs = sorted(
            key for key, value in contexts.items()
            if key != run_id and current is not None and value == current
        )
        if not compatible_runs:
            return None
        rows = []
        for start in range(0, len(compatible_runs), 500):
            batch = compatible_runs[start:start + 500]
            placeholders = ','.join('?' for _ in batch)
            async with conn.execute(
                f"""SELECT s.id, s.run_id, s.yaml_content FROM generator_strategies s
                   LEFT JOIN llm_iterations i ON i.run_id=s.run_id AND i.iteration=s.iteration_number
                   WHERE s.run_id IN ({placeholders})
                     AND (s.iteration_number IS NULL OR i.outcome IN ('pass','fail_fitness'))""",
                batch,
            ) as cursor:
                rows.extend(await cursor.fetchall())
        rows.sort(key=lambda row: row[0])
        identity, thesis = await asyncio.to_thread(lambda: (canonical_yaml_sha256(yaml_content), thesis_fingerprint(yaml_content)))
        cache = self.__dict__.setdefault('_cross_run_identity_cache', OrderedDict())
        lock = self.__dict__.setdefault('_cross_run_identity_lock', threading.Lock())

        def scan(chunk):
            note = None
            with lock:
                for strategy_id, prior_run, text in chunk:
                    if not isinstance(text, str):
                        continue
                    key = hashlib.sha256(text.encode('utf-8')).hexdigest()
                    compatible = current is not None and contexts.get(prior_run) == current
                    if key not in cache:
                        try:
                            cache[key] = (None, thesis_fingerprint(text))
                        except (ValueError, TypeError, AttributeError, yaml.YAMLError):
                            cache[key] = None
                        if len(cache) > CROSS_RUN_IDENTITY_CACHE_LIMIT:
                            cache.popitem(last=False)
                    else:
                        cache.move_to_end(key)
                    entry = cache[key]
                    if entry is None:
                        continue
                    prior_identity, prior_thesis = entry
                    if compatible and prior_identity is None:
                        try:
                            prior_identity = canonical_yaml_sha256(text)
                            cache[key] = (prior_identity, prior_thesis)
                        except (ValueError, TypeError, AttributeError, yaml.YAMLError):
                            cache[key] = None
                            continue
                    if compatible and prior_identity == identity:
                        return {'kind': 'duplicate', 'run_id': prior_run, 'strategy_id': strategy_id}, note
                    if note is None and prior_thesis == thesis:
                        note = {'kind': 'same_thesis', 'run_id': prior_run, 'strategy_id': strategy_id}
            return None, note

        same_thesis = None
        for start in range(0, len(rows), 500):
            duplicate, note = await asyncio.to_thread(scan, rows[start:start + 500])
            if duplicate:
                return duplicate
            if same_thesis is None:
                same_thesis = note
        return same_thesis

    async def count_distinct_canonical_screening_yamls(self, run_id: str) -> int:
        """Count durable, parseable SCREENING YAML identities without trusting row count."""
        candidates = await self.list_screening_candidates(run_id)
        return len({candidate["yaml_sha256"] for candidate in candidates if candidate["yaml_sha256"]})

    async def persist_shortlist(self, run_id: str, ranked: list[Any]) -> dict[str, Any]:
        import aiosqlite
        payload = [
            {
                "rank": item.rank,
                "strategy_id": item.strategy_id,
                "yaml_sha256": item.yaml_sha256,
                "evidence": item.evidence,
                "priority_key": item.priority_key,
            }
            for item in ranked
        ]
        shortlist_hash = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
        ).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        tx = await aiosqlite.connect(self._db._path, timeout=DEDICATED_BUSY_TIMEOUT_S)
        try:
            await tx.execute("PRAGMA foreign_keys=ON")
            await tx.execute("BEGIN IMMEDIATE")
            async with tx.execute(
                "SELECT state FROM generator_milestones WHERE run_id=?", (run_id,)
            ) as cursor:
                state_row = await cursor.fetchone()
            if not state_row:
                raise KeyError(run_id)
            async with tx.execute(
                "SELECT COUNT(*) FROM screening_shortlist WHERE run_id=?", (run_id,)
            ) as cursor:
                existing = int((await cursor.fetchone())[0])
            if existing:
                await tx.rollback()
                return (await self.get_milestone(run_id)) or {}
            for item in ranked:
                await tx.execute(
                    """INSERT INTO screening_shortlist (
                           run_id, rank, strategy_id, yaml_sha256, evidence_json,
                           priority_key_json, created_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        run_id, item.rank, item.strategy_id, item.yaml_sha256,
                        json.dumps(item.evidence, sort_keys=True),
                        json.dumps(item.priority_key), now,
                    ),
                )
            new_state = "SHORTLISTED" if ranked else "COMPLETED_NO_VALIDATED_CANDIDATE"
            await tx.execute(
                """UPDATE generator_milestones
                      SET state=?, state_version=state_version+1,
                          shortlist_sha256=?, terminal_reason=?, updated_at=?
                    WHERE run_id=? AND state='GENERATING'""",
                (
                    new_state, shortlist_hash,
                    None if ranked else "empty_shortlist", now, run_id,
                ),
            )
            await tx.commit()
        except Exception:
            await tx.rollback()
            raise
        finally:
            await tx.close()
        return (await self.get_milestone(run_id)) or {}

    async def get_shortlist(self, run_id: str) -> list[dict[str, Any]]:
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """SELECT s.*, g.strategy_name, g.yaml_content
                 FROM screening_shortlist s
                 JOIN generator_strategies g ON g.id=s.strategy_id
                WHERE s.run_id=? ORDER BY s.rank""",
            (run_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            columns = [item[0] for item in cursor.description or ()]
        result = []
        for row in rows:
            item = dict(zip(columns, row))
            item["evidence"] = json.loads(item.pop("evidence_json"))
            item["priority_key"] = json.loads(item.pop("priority_key_json"))
            result.append(item)
        return result

    async def create_validation_attempt(
        self, run_id: str, shortlist_row: dict[str, Any], expected_binding: dict[str, Any]
    ) -> dict[str, Any]:
        return await self.claim_validation_dispatch(
            run_id,
            shortlist_row,
            expected_binding,
            owner="legacy-create-validation-attempt",
            lease_seconds=30,
        )

    @staticmethod
    def _decode_validation_attempt(columns: list[str], row: Any) -> dict[str, Any]:
        item = dict(zip(columns, row))
        item["expected_binding"] = json.loads(item.pop("expected_binding_json"))
        if item.get("receipt_json"):
            item["receipt"] = json.loads(item["receipt_json"])
        return item

    async def claim_validation_dispatch(
        self,
        run_id: str,
        shortlist_row: dict[str, Any],
        expected_binding: dict[str, Any],
        *,
        owner: str,
        lease_seconds: int,
    ) -> dict[str, Any]:
        """Atomically create and lease the sole external Fresh dispatch."""
        from uuid import uuid4

        import aiosqlite

        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_until = (now_dt + timedelta(seconds=max(0, lease_seconds))).isoformat()
        tx = await aiosqlite.connect(self._db._path, timeout=DEDICATED_BUSY_TIMEOUT_S)
        try:
            await tx.execute("PRAGMA foreign_keys=ON")
            await tx.execute("BEGIN IMMEDIATE")
            async with tx.execute(
                "SELECT state FROM generator_milestones WHERE run_id=?", (run_id,)
            ) as cursor:
                milestone = await cursor.fetchone()
            if milestone is None:
                raise KeyError(run_id)
            async with tx.execute(
                """SELECT * FROM fresh_validation_attempts
                     WHERE run_id=? AND status IN ('DISPATCHING','RUNNING')
                     ORDER BY attempt_no DESC LIMIT 1""",
                (run_id,),
            ) as cursor:
                active = await cursor.fetchone()
                columns = [item[0] for item in cursor.description or ()]
            if active is not None:
                attempt = self._decode_validation_attempt(columns, active)
                expired = (
                    attempt["status"] == "DISPATCHING"
                    and (
                        not attempt.get("dispatch_lease_until")
                        or str(attempt["dispatch_lease_until"]) <= now
                    )
                )
                claimed = False
                if expired:
                    cursor = await tx.execute(
                        """UPDATE fresh_validation_attempts
                              SET dispatch_owner=?,dispatch_lease_until=?
                            WHERE attempt_id=? AND status='DISPATCHING'
                              AND (dispatch_lease_until IS NULL OR dispatch_lease_until<=?)""",
                        (owner, lease_until, attempt["attempt_id"], now),
                    )
                    claimed = cursor.rowcount == 1
                    if claimed:
                        attempt["dispatch_owner"] = owner
                        attempt["dispatch_lease_until"] = lease_until
                await tx.commit()
                attempt["dispatch_claimed"] = claimed
                return attempt
            if milestone[0] != "SHORTLISTED":
                await tx.commit()
                raise RuntimeError(
                    f"cannot create Fresh dispatch while milestone is {milestone[0]}"
                )

            rank = int(shortlist_row["rank"])
            async with tx.execute(
                "SELECT COALESCE(MAX(attempt_no),0) FROM fresh_validation_attempts "
                "WHERE run_id=? AND rank=?",
                (run_id, rank),
            ) as cursor:
                attempt_no = int((await cursor.fetchone())[0]) + 1
            attempt_id = f"attempt_{uuid4().hex}"
            dispatch_id = f"dispatch_{uuid4().hex}"
            bound = json.loads(json.dumps(expected_binding))
            bound["dispatch_id"] = dispatch_id
            fresh_operation_id = bound.get("fresh_operation_id")
            sealed_binding_sha256 = bound.get("sealed_binding_sha256")
            if fresh_operation_id is not None or sealed_binding_sha256 is not None:
                if not isinstance(fresh_operation_id, str) or not isinstance(
                    sealed_binding_sha256, str
                ):
                    raise ValueError("bounded Fresh generation identity is incomplete")
                async with tx.execute(
                    """SELECT generation_id,generation_no,sealed_binding_sha256,status
                         FROM fresh_replay_generations WHERE operation_id=?
                         ORDER BY generation_no DESC LIMIT 1""",
                    (fresh_operation_id,),
                ) as cursor:
                    prior = await cursor.fetchone()
                if prior is None:
                    generation_no, supersedes_id = 1, None
                else:
                    if prior[2] != sealed_binding_sha256:
                        raise ValueError("sealed binding mutation is not recoverable")
                    if prior[3] == "COMPLETE":
                        raise ValueError("complete Fresh generation cannot be recovered")
                    await tx.execute(
                        """UPDATE fresh_replay_generations SET status='SUPERSEDED'
                             WHERE generation_id=? AND status='RUNNING'""",
                        (prior[0],),
                    )
                    generation_no, supersedes_id = int(prior[1]) + 1, prior[0]
                generation_id = f"freshgen_{uuid4().hex}"
                await tx.execute(
                    """INSERT INTO fresh_replay_generations(
                           generation_id,operation_id,generation_no,
                           sealed_binding_sha256,status,started_at,supersedes_id
                       ) VALUES(?,?,?,?, 'RUNNING',?,?)""",
                    (
                        generation_id,
                        fresh_operation_id,
                        generation_no,
                        sealed_binding_sha256,
                        now,
                        supersedes_id,
                    ),
                )
                bound["generation_id"] = generation_id
            await tx.execute(
                """INSERT INTO fresh_validation_attempts (
                       attempt_id,run_id,rank,attempt_no,strategy_id,status,
                       expected_binding_json,dispatch_id,dispatch_owner,
                       dispatch_lease_until,dispatch_started_at,created_at
                   ) VALUES(?,?,?,?,?,'DISPATCHING',?,?,?,?,?,?)""",
                (
                    attempt_id,
                    run_id,
                    rank,
                    attempt_no,
                    shortlist_row["strategy_id"],
                    json.dumps(bound, sort_keys=True, separators=(",", ":")),
                    dispatch_id,
                    owner,
                    lease_until,
                    now,
                    now,
                ),
            )
            cursor = await tx.execute(
                """UPDATE generator_milestones
                      SET state='DISPATCHING',state_version=state_version+1,updated_at=?
                    WHERE run_id=? AND state='SHORTLISTED'""",
                (now, run_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Fresh dispatch milestone CAS failed")
            await tx.commit()
            return {
                "attempt_id": attempt_id,
                "run_id": run_id,
                "rank": rank,
                "attempt_no": attempt_no,
                "strategy_id": shortlist_row["strategy_id"],
                "status": "DISPATCHING",
                "expected_binding": bound,
                "dispatch_id": dispatch_id,
                "dispatch_owner": owner,
                "dispatch_lease_until": lease_until,
                "dispatch_started_at": now,
                "dispatch_claimed": True,
            }

        except Exception:
            await tx.rollback()
            raise
        finally:
            await tx.close()

    async def claim_active_validation_dispatch(
        self, run_id: str, *, owner: str, lease_seconds: int
    ) -> dict[str, Any] | None:
        attempt = await self.get_active_validation_attempt(run_id)
        if attempt is None:
            return None
        return await self.claim_validation_dispatch(
            run_id,
            {"rank": attempt["rank"], "strategy_id": attempt["strategy_id"]},
            attempt["expected_binding"],
            owner=owner,
            lease_seconds=lease_seconds,
        )

    @shared_write
    async def record_attempt_dispatch(
        self, attempt_id: str, nautilus_run_id: str, artifact_dir: str
    ) -> bool:
        conn = self._db._conn
        assert conn is not None
        cursor = await conn.execute(
            """UPDATE fresh_validation_attempts
                  SET status='RUNNING', nautilus_run_id=?, artifact_dir=?
                WHERE attempt_id=? AND status='DISPATCHING'""",
            (nautilus_run_id, artifact_dir, attempt_id),
        )
        if cursor.rowcount:
            await conn.execute(
                """UPDATE generator_milestones SET state='VALIDATING',
                          state_version=state_version+1, updated_at=?
                    WHERE run_id=(SELECT run_id FROM fresh_validation_attempts WHERE attempt_id=?)
                      AND state='DISPATCHING'""",
                (datetime.now(timezone.utc).isoformat(), attempt_id),
            )
        return cursor.rowcount == 1

    async def get_active_validation_attempt(self, run_id: str) -> dict[str, Any] | None:
        attempts = await self.get_validation_attempts(run_id, active_only=True)
        return attempts[-1] if attempts else None

    async def get_validation_attempts(
        self, run_id: str, *, active_only: bool = False
    ) -> list[dict[str, Any]]:
        conn = self._db._conn
        assert conn is not None
        where = " AND status IN ('DISPATCHING','RUNNING')" if active_only else ""
        async with conn.execute(
            f"SELECT * FROM fresh_validation_attempts WHERE run_id=?{where} ORDER BY rank, attempt_no",
            (run_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            columns = [item[0] for item in cursor.description or ()]
        result = []
        for row in rows:
            result.append(self._decode_validation_attempt(columns, row))
        return result

    async def reject_bounded_preflight(self, run_id: str, row: dict[str, Any], binding: dict[str, Any], receipt: dict[str, Any]) -> None:
        """Atomically record a pre-dispatch rejection and advance the shortlist."""
        import aiosqlite
        from uuid import uuid4

        now = datetime.now(timezone.utc).isoformat()
        tx = await aiosqlite.connect(self._db._path, timeout=DEDICATED_BUSY_TIMEOUT_S)
        try:
            await tx.execute('BEGIN IMMEDIATE')
            cursor = await tx.execute(
                "UPDATE generator_milestones SET next_rank=?, state_version=state_version+1, updated_at=? "
                "WHERE run_id=? AND state='SHORTLISTED' AND next_rank=?",
                (int(row['rank']) + 1, now, run_id, int(row['rank'])),
            )
            if cursor.rowcount != 1:
                raise RuntimeError('bounded preflight milestone CAS failed')
            await tx.execute(
                "INSERT INTO fresh_validation_attempts (attempt_id,run_id,rank,attempt_no,strategy_id,status,expected_binding_json,receipt_json,created_at,completed_at) "
                "VALUES (?,?,?,(SELECT COALESCE(MAX(attempt_no),0)+1 FROM fresh_validation_attempts WHERE run_id=? AND rank=?),?,'REJECTED',?,?,?,?)",
                (f'attempt_{uuid4().hex}', run_id, row['rank'], run_id, row['rank'], row['strategy_id'],
                 json.dumps(binding, sort_keys=True), json.dumps(receipt, sort_keys=True), now, now),
            )
            await tx.commit()
        except BaseException:
            await tx.rollback()
            raise
        finally:
            await tx.close()

    @shared_write
    async def reject_validation_attempt(
        self, attempt: dict[str, Any], receipt: dict[str, Any]
    ) -> None:
        conn = self._db._conn
        assert conn is not None
        now = datetime.now(timezone.utc).isoformat()
        await conn.execute(
            """UPDATE fresh_validation_attempts
                  SET status='REJECTED', receipt_json=?, receipt_sha256=?, completed_at=?
                WHERE attempt_id=? AND status IN ('DISPATCHING','RUNNING')""",
            (
                json.dumps(receipt, sort_keys=True), receipt.get("receipt_sha256"), now,
                attempt["attempt_id"],
            ),
        )
        await conn.execute(
            """UPDATE generator_milestones SET state='SHORTLISTED', next_rank=?,
                      state_version=state_version+1, updated_at=?
                WHERE run_id=? AND state IN ('DISPATCHING','VALIDATING')""",
            (int(attempt["rank"]) + 1, now, attempt["run_id"]),
        )
        generation_id = attempt.get("expected_binding", {}).get("generation_id")
        if generation_id:
            await conn.execute(
                """UPDATE fresh_replay_generations
                      SET status='SUPERSEDED', completed_at=?
                    WHERE generation_id=? AND status='RUNNING'""",
                (now, generation_id),
            )

    @shared_write
    async def interrupt_validation_attempt(
        self, attempt: dict[str, Any], receipt: dict[str, Any]
    ) -> None:
        """Retain candidate rank so recovery can supersede and replay its full window."""
        conn = self._db._conn
        assert conn is not None
        now = datetime.now(timezone.utc).isoformat()
        cursor = await conn.execute(
            """UPDATE fresh_validation_attempts SET status='INTERRUPTED',receipt_json=?,completed_at=?
                 WHERE attempt_id=? AND status IN ('DISPATCHING','RUNNING')""",
            (json.dumps(receipt, sort_keys=True), now, attempt["attempt_id"]),
        )
        if cursor.rowcount != 1:
            return
        async with conn.execute(
            "SELECT COUNT(*) FROM fresh_validation_attempts WHERE run_id=? AND rank=? AND status='INTERRUPTED'",
            (attempt["run_id"], attempt["rank"]),
        ) as cursor:
            interrupted_count = (await cursor.fetchone())[0]
        reason = receipt.get("terminal_reason")
        if not reason and interrupted_count >= 3:
            reason = "validation_retries_exhausted"
        await conn.execute(
            """UPDATE generator_milestones SET state=?,terminal_reason=?,state_version=state_version+1,
                      updated_at=? WHERE run_id=? AND state IN ('DISPATCHING','VALIDATING')""",
            ("FAILED" if reason else "SHORTLISTED", reason, now, attempt["run_id"]),
        )

    async def commit_validated_candidate(
        self, attempt: dict[str, Any], receipt: dict[str, Any]
    ) -> bool:
        from uuid import uuid4
        import aiosqlite
        now = datetime.now(timezone.utc).isoformat()
        candidate_id = f"candidate_{uuid4().hex}"
        tx = await aiosqlite.connect(self._db._path, timeout=DEDICATED_BUSY_TIMEOUT_S)
        try:
            await tx.execute("PRAGMA foreign_keys=ON")
            await tx.execute("BEGIN IMMEDIATE")
            async with tx.execute(
                "SELECT validated_candidate_id FROM generator_milestones WHERE run_id=?",
                (attempt["run_id"],),
            ) as cursor:
                existing = await cursor.fetchone()
            if existing and existing[0]:
                await tx.rollback()
                return False
            await tx.execute(
                """UPDATE fresh_validation_attempts SET status='ACCEPTED', receipt_json=?,
                          receipt_sha256=?, completed_at=? WHERE attempt_id=?""",
                (
                    json.dumps(receipt, sort_keys=True), receipt["receipt_sha256"], now,
                    attempt["attempt_id"],
                ),
            )
            await tx.execute(
                """INSERT INTO validated_candidates (
                       candidate_id, run_id, strategy_id, attempt_id, status,
                       receipt_sha256, created_at
                   ) VALUES (?, ?, ?, ?, 'VALIDATED', ?, ?)""",
                (
                    candidate_id, attempt["run_id"], attempt["strategy_id"],
                    attempt["attempt_id"], receipt["receipt_sha256"], now,
                ),
            )
            await tx.execute(
                """UPDATE generator_milestones SET state='VALIDATED',
                          validated_candidate_id=?, state_version=state_version+1,
                          updated_at=? WHERE run_id=? AND state='VALIDATING'""",
                (candidate_id, now, attempt["run_id"]),
            )
            await tx.commit()
            return True
        except Exception:
            await tx.rollback()
            raise
        finally:
            await tx.close()

    async def get_validated_candidate(self, run_id: str) -> dict[str, Any] | None:
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT * FROM validated_candidates WHERE run_id=?", (run_id,)
        ) as cursor:
            row = await cursor.fetchone()
            columns = [item[0] for item in cursor.description or ()]
        return dict(zip(columns, row)) if row else None

    async def get_validated_candidate_export(self, run_id: str) -> dict[str, Any] | None:
        """Return the exact P0-5 candidate/YAML/fresh binding for Campaign bridging."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """SELECT v.candidate_id,v.run_id,v.strategy_id,v.attempt_id,v.status,
                      v.receipt_sha256,s.strategy_name,s.yaml_content,
                      a.expected_binding_json,a.receipt_json,a.artifact_dir
                 FROM validated_candidates v
                 JOIN generator_strategies s ON s.id=v.strategy_id
                 JOIN fresh_validation_attempts a ON a.attempt_id=v.attempt_id
                WHERE v.run_id=?""",
            (run_id,),
        ) as cursor:
            row = await cursor.fetchone()
            columns = [item[0] for item in cursor.description or ()]
        if not row:
            return None
        value = dict(zip(columns, row))
        from backend.generator.screening_priority import canonical_yaml_sha256

        yaml_bytes = value["yaml_content"].encode("utf-8")
        raw_yaml_sha256 = hashlib.sha256(yaml_bytes).hexdigest()
        canonical_yaml_hash = canonical_yaml_sha256(value["yaml_content"])
        expected_binding = json.loads(value.pop("expected_binding_json"))
        fresh_receipt = json.loads(value.pop("receipt_json"))
        receipt_sha256 = fresh_receipt.pop("receipt_sha256", None)
        receipt_body = dict(fresh_receipt)
        computed_receipt_sha256 = hashlib.sha256(
            json.dumps(
                receipt_body, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        fresh_receipt["receipt_sha256"] = receipt_sha256
        fresh_artifact_raw_yaml_sha256 = (fresh_receipt.get("artifact_hashes") or {}).get(
            "strategy.yaml"
        )
        if (
            fresh_receipt.get("accepted") is not True
            or fresh_receipt.get("result_class") != "VALIDATED"
            or receipt_sha256 != value["receipt_sha256"]
            or receipt_sha256 != computed_receipt_sha256
        ):
            raise ValidatedCandidateExportError("Fresh receipt authority is invalid")
        if raw_yaml_sha256 != fresh_artifact_raw_yaml_sha256:
            raise ValidatedCandidateExportError(
                "validated export raw YAML does not match the Fresh strategy artifact"
            )
        if canonical_yaml_hash != expected_binding.get("yaml_sha256"):
            raise ValidatedCandidateExportError(
                "validated export canonical YAML does not match the Fresh binding"
            )
        value["raw_yaml_sha256"] = raw_yaml_sha256
        value["fresh_artifact_raw_yaml_sha256"] = fresh_artifact_raw_yaml_sha256
        value["canonical_yaml_sha256"] = canonical_yaml_hash
        value["expected_binding"] = expected_binding
        value["fresh_receipt"] = fresh_receipt
        return value

    async def mark_milestone_exhausted(self, run_id: str, reason: str) -> None:
        await self._milestone_write(
            """UPDATE generator_milestones SET state='COMPLETED_NO_VALIDATED_CANDIDATE',
                      terminal_reason=?, state_version=state_version+1, updated_at=?
                WHERE run_id=? AND state IN ('GENERATING','SHORTLISTED')""",
            (reason, datetime.now(timezone.utc).isoformat(), run_id),
        )

    @shared_write
    async def fail_milestone_admission(self, run_id: str, reason: str) -> None:
        """Fail a bundle after durable admission but before SCREENING dispatch."""
        conn = self._db._conn
        assert conn is not None
        now = datetime.now(timezone.utc).isoformat()
        await conn.execute(
            """UPDATE generator_milestones SET state='FAILED', terminal_reason=?,
                      state_version=state_version+1, updated_at=?
                WHERE run_id=? AND state='GENERATING'""",
            (reason, now, run_id),
        )
        await conn.execute(
            """UPDATE generator_runs SET status='error', error_message=?, updated_at=?,
                      completed_at=? WHERE run_id=? AND status='staged'""",
            (reason, now, now, run_id),
        )

    @shared_write
    async def append_milestone_audit(
        self, run_id: str, event: str, details: dict[str, Any]
    ) -> None:
        conn = self._db._conn
        assert conn is not None
        await conn.execute(
            "INSERT INTO milestone_audit (run_id,event,details_json,created_at) VALUES (?,?,?,?)",
            (
                run_id, event, json.dumps(details, sort_keys=True),
                datetime.now(timezone.utc).isoformat(),
            ),
        )

    async def get_milestone_audit(self, run_id: str) -> list[dict[str, Any]]:
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT event,details_json,created_at FROM milestone_audit WHERE run_id=? ORDER BY id",
            (run_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            {"event": row[0], "details": json.loads(row[1]), "created_at": row[2]}
            for row in rows
        ]

    @shared_write
    async def prepare_request_run_retry(self, run_id: str, *, admission_guard=None) -> bool:
        """Atomically move a staged/launch-error reservation back to runnable."""
        admission_guard = admission_guard or admission_guard_context.get()
        if admission_guard is not None:
            await admission_guard()
        conn = self._db._conn
        assert conn is not None
        cursor = await conn.execute(
            """UPDATE generator_runs SET status='in_progress', completed_at=NULL,
                      error_message=NULL, updated_at=?
                 WHERE run_id=? AND status IN ('staged', 'error')""",
            (datetime.now(timezone.utc).isoformat(), run_id),
        )
        if admission_guard is not None:
            await admission_guard()
        return cursor.rowcount == 1

    async def find_idempotent_request(
        self, request: "StrategyRequest", *, legacy_request: "StrategyRequest | None" = None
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
        if (row[2] != request_payload_sha256(request)
                and (legacy_request is None or row[2] != request_payload_sha256(legacy_request))):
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
        if row and not row[1]:
            async with conn.execute(
                "SELECT source_run_id,source_request_payload_sha256 FROM strategy_fallback_intent_refs WHERE run_id=?",
                (run_id,),
            ) as cur:
                reference = await cur.fetchone()
            if reference is not None:
                source_intent = await self.get_strategy_intent(str(reference[0]))
                if request_payload_sha256(source_intent) != reference[1]:
                    raise ValueError(f"StrategyIntent reference for run '{run_id}' is corrupt")
                return source_intent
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

    @shared_write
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

    @shared_write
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
        updated = cursor.rowcount > 0
        if updated:
            logger.info("GeneratorStorage: stop_requested=1 para run %s", run_id)
        return updated

    @shared_write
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
        updated = cursor.rowcount > 0
        if updated:
            logger.info("GeneratorStorage: pause_requested=1 para run %s", run_id)
        return updated

    @shared_write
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

    @shared_write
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
        except Exception as exc:
            logger.warning(
                "upsert_llm_iteration_early: no se pudo persistir fila provisional "
                "run=%s iter=%d: %s", run_id, iteration_number, exc
            )

    @shared_write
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
        direction = fitness_result.get("direction") or backtest_result.get("direction")
        if not direction:
            direction = (_yaml_direction(yaml_content) or "") if backtest_result.get("outcome") in ("fail_parse", "fail_validate", "fail_provider", "fail_backtest", "skipped") else "LONG"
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
                    llm_audit_json, rejection_layer, rejection_details
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    json.dumps({**fitness_result, **({'cross_run_note': backtest_result['cross_run_note']} if backtest_result.get('cross_run_note') else {})}, default=str),
                    now_iso,
                    outcome,
                    cost_usd,
                    latency_ms,
                    tokens_in,
                    tokens_out,
                    strategy_yaml or "",  # raw_yaml: YAML crudo del LLM
                    audit_blob or "",     # llm_audit_json: audit del contrato v2
                    None,
                    None,
                ),
            )
        except Exception:
            raise

        return int(strategy_id)

    @shared_write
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
            # Iterations that are neither passed nor failed still count in the run.
            async with conn.execute("SELECT COUNT(*), SUM(CASE WHEN outcome='duplicate' THEN 1 ELSE 0 END), SUM(CASE WHEN outcome='skipped' THEN 1 ELSE 0 END) FROM llm_iterations WHERE run_id=? AND outcome NOT IN ('backtesting','in_progress','prompting','validating')", (run_id,)) as cur:
                counts = await cur.fetchone()
            total = max(passed_count + failed_count, int(counts[0] or 0))
            # Atomic single-key update: never rewrite the whole config blob from a
            # snapshot (a concurrent config change would be lost). Only valid JSON
            # objects are touched; anything else is left as stored.
            stats = json.dumps({'duplicate_count': int(counts[1] or 0), 'other_count': int(counts[2] or 0)})
            await conn.execute(
                """UPDATE generator_runs
                   SET config_json = json_set(config_json, '$.iteration_stats', json(?))
                   WHERE run_id = ? AND json_valid(config_json) AND json_type(config_json) = 'object'""",
                (stats, run_id),
            )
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
                    total,  # includes duplicate and skipped iterations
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
            pass  # commit/rollback owned by @shared_write (Database.write_transaction)

    @shared_write
    async def save_exploration_checkpoint(self, run_id: str, iteration: int, checkpoint: dict) -> bool:
        """Agrega evidencia ligada a una fila final sin reemplazar el resto de su audit.

        Retorna False si ninguna fila final coincide (run, iteración y outcome).
        """
        if checkpoint.get('run_id') != run_id or checkpoint.get('iteration') != iteration:
            raise ValueError('Exploration checkpoint identity mismatch')
        conn = self._db._conn
        assert conn is not None
        # JSON_SET conserva los campos existentes y evita un read/modify/write del audit.
        cur = await conn.execute(
            """UPDATE llm_iterations SET llm_audit_json = json_set(
                CASE WHEN json_valid(llm_audit_json) AND json_type(llm_audit_json) = 'object'
                     THEN llm_audit_json ELSE json_object('audit_raw', COALESCE(llm_audit_json, '')) END,
                '$.exploration_checkpoint', json(?))
               WHERE run_id = ? AND iteration = ? AND outcome = ?""",
            (json.dumps(checkpoint, ensure_ascii=False), run_id, iteration, checkpoint['outcome']),
        )
        return cur.rowcount > 0

    async def get_prior_niche_counts(self, run_id: str, catalog_version: str) -> dict:
        """Count only completed-before-start runs with an identical catalog identity."""
        from collections import Counter
        from backend.generator.llm_designer.diversity import _audit
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """SELECT li.llm_audit_json FROM llm_iterations li
               JOIN generator_runs r ON r.run_id = li.run_id
               JOIN generator_runs current ON current.run_id = ?
               WHERE r.run_id != current.run_id AND r.completed_at IS NOT NULL
                 AND r.completed_at <= current.created_at
                 AND li.outcome NOT IN ('backtesting','in_progress','prompting','validating')""",
            (run_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        counts = Counter()
        for (raw,) in rows:
            audit = _audit({'llm_audit_json': raw})
            niche = audit.get('niche_v1')
            if (audit.get('catalog_version_v1') == catalog_version and isinstance(niche, list)
                    and len(niche) in (4, 5) and all(isinstance(value, str) and value for value in niche)):
                counts[tuple(niche)] += 1
        return dict(counts)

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
                   li.rejection_layer, li.rejection_details, li.llm_audit_json,
                   gs.id AS strategy_id, gs.direction, gs.equity_curve_json, gs.fitness_json,
                   gs.result_class AS strategy_result_class, gs.yaml_content AS strategy_yaml_content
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
                if d.get('outcome') in ('fail_parse', 'fail_validate', 'fail_provider', 'fail_backtest', 'skipped'):
                    d['direction'] = _yaml_direction(d.get('yaml_content'))
                # Deserializar campos JSON (incluyendo rejection_details)
                for field in ("filter_failures", "exit_reasons_json", "fitness_breakdown_json", "equity_curve_json", "fitness_json", "rejection_details"):
                    raw = d.get(field)
                    if raw and isinstance(raw, str):
                        try:
                            d[field] = json.loads(raw)
                        except Exception:
                            pass
                breakdown = d.get('fitness_breakdown_json')
                d['cross_run_note'] = breakdown.get('cross_run_note') if isinstance(breakdown, dict) else None
                if d.get('rejection_layer') == 'same_thesis':
                    details = d.get('rejection_details')
                    if not d['cross_run_note']:
                        d['cross_run_note'] = details.get('summary') if isinstance(details, dict) else details
                    d['rejection_layer'] = None
                    d['rejection_details'] = None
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

    @shared_write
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


    @shared_write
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

    @shared_write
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
                   best_fitness, passed_count, failed_count, updated_at, config_json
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
                raw_config = d.pop("config_json", None)
                try:
                    config = json.loads(raw_config or "{}")
                except (TypeError, ValueError):
                    config = {}
                launch_mode = config.get("launch_mode", config.get("mode")) if isinstance(config, dict) else None
                d["launch_mode"] = launch_mode if launch_mode in ("auto", "manual") else None
                if isinstance(config, dict) and config.get("execution"):
                    d["execution"] = config["execution"]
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

        async with conn.execute(
            "SELECT outcome, yaml_content FROM llm_iterations WHERE run_id = ? AND iteration = ?",
            (result['run_id'], result['iteration_number']),
        ) as cursor:
            iteration = await cursor.fetchone()
        if iteration and iteration[0] in ('fail_parse', 'fail_validate', 'fail_provider', 'fail_backtest', 'skipped'):
            result['direction'] = _yaml_direction(iteration[1])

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

    @shared_write
    async def start_fresh_generation(
        self, operation_id: str, sealed_binding_sha256: str,
        *, supersedes_id: str | None = None,
    ) -> dict[str, Any]:
        """Allocate an append-only replay generation for one immutable window."""
        from uuid import uuid4

        if len(sealed_binding_sha256) != 64:
            raise ValueError("sealed binding sha256 is required")
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT COALESCE(MAX(generation_no),0) FROM fresh_replay_generations WHERE operation_id=?",
            (operation_id,),
        ) as cursor:
            generation_no = int((await cursor.fetchone())[0]) + 1
        generation_id = f"freshgen_{uuid4().hex}"
        now = datetime.now(timezone.utc).isoformat()
        await conn.execute(
            """INSERT INTO fresh_replay_generations(
                   generation_id,operation_id,generation_no,sealed_binding_sha256,
                   status,started_at,supersedes_id
               ) VALUES(?,?,?,?, 'RUNNING',?,?)""",
            (generation_id, operation_id, generation_no, sealed_binding_sha256, now, supersedes_id),
        )
        return {
            "generation_id": generation_id, "operation_id": operation_id,
            "generation_no": generation_no, "sealed_binding_sha256": sealed_binding_sha256,
            "status": "RUNNING", "supersedes_id": supersedes_id,
        }

    @shared_write
    async def append_fresh_checkpoint(
        self, generation_id: str, day_index: int, interval_from: str,
        interval_to: str, progress: dict[str, Any], previous_sha256: str | None,
    ) -> dict[str, Any]:
        """CAS-append one observational day; never stores resumable engine state."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT status FROM fresh_replay_generations WHERE generation_id=?",
            (generation_id,),
        ) as cursor:
            generation = await cursor.fetchone()
        if generation is None or generation[0] != "RUNNING":
            raise ValueError("Fresh generation is not running")
        async with conn.execute(
            """SELECT day_index,checkpoint_sha256 FROM fresh_daily_checkpoints
                 WHERE generation_id=? ORDER BY day_index DESC LIMIT 1""",
            (generation_id,),
        ) as cursor:
            prior = await cursor.fetchone()
        expected_index = 0 if prior is None else int(prior[0]) + 1
        expected_previous = None if prior is None else prior[1]
        if day_index != expected_index or previous_sha256 != expected_previous:
            raise ValueError("checkpoint previous hash or day index mismatch")
        canonical = {
            "generation_id": generation_id, "day_index": int(day_index),
            "interval_from": interval_from, "interval_to": interval_to,
            "progress": progress, "previous_sha256": previous_sha256,
        }
        checkpoint_sha256 = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest()
        await conn.execute(
            """INSERT INTO fresh_daily_checkpoints(
                   generation_id,day_index,interval_from,interval_to,progress_json,
                   previous_sha256,checkpoint_sha256,created_at
               ) VALUES(?,?,?,?,?,?,?,?)""",
            (generation_id, day_index, interval_from, interval_to,
             json.dumps(progress, sort_keys=True, separators=(",", ":")),
             previous_sha256, checkpoint_sha256, datetime.now(timezone.utc).isoformat()),
        )
        return canonical | {"checkpoint_sha256": checkpoint_sha256}

    @shared_write
    async def complete_fresh_generation(
        self, generation_id: str, *, expected_days: int,
    ) -> dict[str, Any]:
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT COUNT(*),MIN(day_index),MAX(day_index) FROM fresh_daily_checkpoints WHERE generation_id=?",
            (generation_id,),
        ) as cursor:
            count, minimum, maximum = await cursor.fetchone()
        if int(count) != expected_days or minimum != 0 or maximum != expected_days - 1:
            raise ValueError("complete window checkpoint chain is required")
        now = datetime.now(timezone.utc).isoformat()
        cursor = await conn.execute(
            """UPDATE fresh_replay_generations SET status='COMPLETE',completed_at=?
                 WHERE generation_id=? AND status='RUNNING'""",
            (now, generation_id),
        )
        if cursor.rowcount != 1:
            raise ValueError("Fresh generation cannot be completed")
        return {"generation_id": generation_id, "status": "COMPLETE", "expected_days": expected_days}

    @shared_write
    async def recover_fresh_generation(
        self, operation_id: str, *, sealed_binding_sha256: str,
    ) -> dict[str, Any]:
        """Supersede partial work and restart from the sealed beginning."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """SELECT generation_id,sealed_binding_sha256,status
                 FROM fresh_replay_generations WHERE operation_id=?
                 ORDER BY generation_no DESC LIMIT 1""",
            (operation_id,),
        ) as cursor:
            prior = await cursor.fetchone()
        if prior is None:
            return await self.start_fresh_generation(operation_id, sealed_binding_sha256)
        if prior[1] != sealed_binding_sha256:
            raise ValueError("sealed binding mutation is not recoverable")
        if prior[2] == "COMPLETE":
            raise ValueError("complete Fresh generation cannot be recovered")
        await conn.execute(
            "UPDATE fresh_replay_generations SET status='SUPERSEDED' WHERE generation_id=? AND status='RUNNING'",
            (prior[0],),
        )
        return await self.start_fresh_generation(
            operation_id, sealed_binding_sha256, supersedes_id=prior[0]
        )

    async def get_strategy_yaml(self, strategy_id: int) -> str | None:
        """Retorna solo el YAML de una estrategia (para download)."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            "SELECT yaml_content FROM generator_strategies WHERE id = ?", (strategy_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None

    @shared_write
    async def record_strategy_promotion(
        self, strategy_id: int, nautilus_run_id: str, replay_approval: dict | None = None
    ) -> None:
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
            # Filter verdict of that same fresh Replay (see replay_approval.py).
            # Written together with the lineage so the two can never disagree.
            if replay_approval is not None:
                existing["replay_approval"] = replay_approval
            await conn.execute(
                "UPDATE generator_strategies SET fitness_json = ? WHERE id = ?",
                (json.dumps(existing, default=str), strategy_id),
            )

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

    @shared_write
    async def delete_run(self, run_id: str) -> bool:
        """Elimina un run y todas sus estrategias."""
        conn = self._db._conn
        assert conn is not None

        cursor = await conn.execute(
            "DELETE FROM llm_iterations WHERE run_id = ?", (run_id,)
        )

        validated = await self.get_validated_candidate(run_id)
        if validated is None:
            cursor = await conn.execute(
                "DELETE FROM generator_strategies WHERE run_id = ?", (run_id,)
            )
        else:
            # A VALIDATED candidate is content-bound authority. Keep its YAML and
            # bound Fresh attempt so deletion cannot turn a durable export into a lie.
            cursor = await conn.execute(
                "DELETE FROM generator_strategies WHERE run_id = ? AND id != ?",
                (run_id, validated["strategy_id"]),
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

    @shared_write
    async def save_manual_run_config(
        self,
        run_id: str,
        config_json: str,
        date_from: str = "",
        date_to: str = "",
        initial_capital: float = 500.0,
        leverage: int = 5,
        backtest_mode: str = "precise",
        mode: str = "manual",
    ) -> None:
        """Persiste un batch AUTO o manual pendiente en generator_runs.

        El worker lee config_json para reconstruir GeneratorConfig.

        Args:
            run_id:           ID anticipado (gen_manual_<ts>).
            config_json:      JSON con manual_yaml, combinator, fecha, fees, etc.
            date_from:        Inicio del período (para columnas dedicadas en DB).
            date_to:          Fin del período.
            initial_capital:  Capital inicial.
            leverage:         Apalancamiento.
            backtest_mode:    Modo de backtest para columna dedicada.
        """
        if mode not in ("auto", "manual"):
            raise ValueError("Invalid batch run mode")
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
            ) VALUES (?, 'pending', ?, ?,
                      ?, 'web',
                      ?, ?, ?, ?, ?,
                      0, 0, 0, 0,
                      0, ?, NULL,
                      0, 0, 0, ?)
            """,
            (
                run_id,
                mode,
                config_json,
                mode,
                date_from,
                date_to,
                initial_capital,
                leverage,
                backtest_mode,
                now_iso,
                now_iso,
            ),
        )
        logger.info("GeneratorStorage: %s run %s creado (pending)", mode, run_id)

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

    async def get_batch_recovery_state(self, run_id: str) -> dict | None:
        """Read only fields needed by the recovered-worker poller."""
        conn = self._db._conn
        async with conn.execute('SELECT run_id, status, run_type, worker_pid, worker_created, worker_heartbeat_at, launch_nonce, launch_started_at FROM generator_runs WHERE run_id=?', (run_id,)) as cur:
            row = await cur.fetchone()
        return dict(zip(('run_id', 'status', 'run_type', 'worker_pid', 'worker_created', 'worker_heartbeat_at', 'launch_nonce', 'launch_started_at'), row)) if row else None

    @shared_write
    async def stop_verified_batch(self, row: dict) -> bool:
        """Close the same identity only, preserving concurrent terminal results."""
        conn = self._db._conn
        now = datetime.now(timezone.utc).isoformat()
        cur = await conn.execute("""UPDATE generator_runs SET status='stopped', completed_at=?, updated_at=?
            WHERE run_id=? AND run_type IN ('manual','auto') AND status IN ('pending','in_progress','running','paused')
              AND worker_pid IS ? AND worker_created IS ?""", (now, now, row['run_id'], row.get('worker_pid'), row.get('worker_created')))
        return cur.rowcount == 1

    async def list_running_batch_runs(self) -> list[dict]:
        """List persisted batches in deterministic admission order."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute("""SELECT run_id FROM generator_runs
            WHERE run_type IN ('manual', 'auto') AND (status IN ('in_progress', 'running', 'paused')
              OR (status='pending' AND (worker_pid IS NOT NULL OR launch_nonce IS NOT NULL OR worker_heartbeat_at IS NOT NULL)))
            ORDER BY created_at, run_id""") as cur:
            rows = await cur.fetchall()
        return [detail for row in rows if (detail := await self.get_run_detail(row[0])) is not None]

    @shared_write
    async def interrupt_batch_if_unchanged(self, row: dict) -> bool:
        """Do not overwrite a concurrent heartbeat or terminal update."""
        conn = self._db._conn
        assert conn is not None
        now = datetime.now(timezone.utc).isoformat()
        cur = await conn.execute("""UPDATE generator_runs SET status='interrupted', completed_at=?, updated_at=?
            WHERE run_id=? AND run_type IN ('manual','auto') AND status IN ('pending','in_progress','running','paused')
              AND worker_pid IS ? AND worker_created IS ? AND worker_heartbeat_at IS ?
              AND launch_nonce IS ? AND launch_started_at IS ? AND status IS ?""",
            (now, now, row['run_id'], row.get('worker_pid'), row.get('worker_created'), row.get('worker_heartbeat_at'), row.get('launch_nonce'), row.get('launch_started_at'), row.get('status')))
        return cur.rowcount == 1

    async def get_running_batch_run(self) -> dict | None:
        """Find a persisted AUTO/MANUAL batch whose worker may still be running."""
        conn = self._db._conn
        assert conn is not None
        async with conn.execute(
            """SELECT run_id FROM generator_runs
               WHERE run_type IN ('manual', 'auto')
                 AND (status IN ('in_progress', 'running', 'paused')
                   OR (status='pending' AND (worker_pid IS NOT NULL OR launch_nonce IS NOT NULL OR worker_heartbeat_at IS NOT NULL)))
               ORDER BY created_at, run_id LIMIT 1"""
        ) as cur:
            row = await cur.fetchone()
        return await self.get_run_detail(row[0]) if row else None

    @shared_write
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
               AND status NOT IN ('completed', 'stopped', 'error', 'failed', 'interrupted')
            """,
            (now_iso, now_iso, run_id),
        )
