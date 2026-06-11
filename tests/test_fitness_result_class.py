"""Tests: FitnessResult.result_class + storage migration v11 (SDD WU 3.6 Phase 1).

Run with default venv:
    python -m pytest tests/test_fitness_result_class.py -v
"""
from __future__ import annotations

import asyncio
import sqlite3

import aiosqlite
import pytest


# ─── Phase 1.4a: FitnessResult.result_class ──────────────────────────────────


def _make_fitness_result(**overrides):
    from backend.generator.fitness import FitnessResult

    defaults = dict(
        strategy_name="test_strat",
        net_profit=50.0,
        profit_factor=1.5,
        max_drawdown_pct=-5.0,
        total_trades=40,
        win_rate=60.0,
        avg_trade_pnl=1.25,
        max_consecutive_losses=3,
        payout_ratio=2.0,
        sharpe=1.2,
        sortino=1.8,
        avg_duration_minutes=10.0,
        ret_dd_ratio=2.0,
        stagnation_pct=10.0,
        stability=0.9,
        fitness_score=0.7,
        passes_filters=True,
        filter_failures=[],
        backtest_mode="precise",
        period_days=10,
    )
    defaults.update(overrides)
    return FitnessResult(**defaults)


def test_fitness_result_class_default():
    """FitnessResult must have result_class field defaulting to 'LEGACY'."""
    result = _make_fitness_result()
    assert hasattr(result, "result_class"), "FitnessResult must have result_class field"
    assert result.result_class == "LEGACY", (
        f"result_class default must be 'LEGACY', got {result.result_class!r}"
    )


def test_fitness_result_class_explicit_screening():
    """FitnessResult.result_class can be set to 'SCREENING' explicitly."""
    result = _make_fitness_result(result_class="SCREENING")
    assert result.result_class == "SCREENING"


def test_fitness_result_to_dict_includes_result_class():
    """to_dict() must serialize result_class."""
    result = _make_fitness_result()
    d = result.to_dict()
    assert "result_class" in d, "to_dict() must include result_class"
    assert d["result_class"] == "LEGACY"


def test_fitness_result_to_dict_screening_value():
    """to_dict() preserves SCREENING value."""
    result = _make_fitness_result(result_class="SCREENING")
    d = result.to_dict()
    assert d["result_class"] == "SCREENING"


# ─── Phase 1.4b: migration v11 ────────────────────────────────────────────────

_DDL_V10_RUNS = """
CREATE TABLE generator_runs (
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
    completed_at TEXT,
    error_message TEXT,
    updated_at TEXT
)
"""

_DDL_V10_STRATEGIES = """
CREATE TABLE generator_strategies (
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
)
"""


async def _create_v10_db(db_path: str) -> None:
    """Create a minimal v10 DB without result_class column."""
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute(_DDL_V10_RUNS)
        await conn.execute(_DDL_V10_STRATEGIES)
        await conn.execute(
            "INSERT INTO generator_strategies "
            "(run_id, strategy_name, direction, yaml_content, passes_filters, created_at) "
            "VALUES ('run1', 'strat_legacy', 'LONG', 'name: strat_legacy', 1, '2026-01-01T00:00:00Z')"
        )
        await conn.execute("PRAGMA user_version = 10;")
        await conn.commit()


async def _columns(db_path: str, table: str) -> set[str]:
    async with aiosqlite.connect(db_path) as conn:
        async with conn.execute(f"PRAGMA table_info({table});") as cur:
            rows = await cur.fetchall()
    return {str(r[1]) for r in rows}


async def _apply_migration(db_path: str) -> None:
    """Apply GeneratorStorage.initialize() on an existing DB connection."""
    from backend.storage.database import Database
    from backend.generator.storage import GeneratorStorage

    conn = await aiosqlite.connect(db_path)
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute("PRAGMA busy_timeout=10000;")

    from backend.storage.database import Database
    db_wrapper = Database(db_path=db_path)
    db_wrapper._conn = conn  # reuse open connection (mirrors worker pattern)

    storage = GeneratorStorage(db_wrapper)
    await storage.initialize()
    await conn.close()


async def _read_result_class(db_path: str, run_id: str) -> str | None:
    async with aiosqlite.connect(db_path) as conn:
        async with conn.execute(
            "SELECT result_class FROM generator_strategies WHERE run_id = ?", (run_id,)
        ) as cur:
            row = await cur.fetchone()
    return row[0] if row else None


def test_migration_v11_adds_result_class(tmp_path):
    """Migration v11: result_class column is added to generator_strategies."""
    db_path = str(tmp_path / "gen_v10.db")

    asyncio.run(_create_v10_db(db_path))

    cols_before = asyncio.run(_columns(db_path, "generator_strategies"))
    assert "result_class" not in cols_before, (
        "result_class must NOT exist before migration v11"
    )

    asyncio.run(_apply_migration(db_path))

    cols_after = asyncio.run(_columns(db_path, "generator_strategies"))
    assert "result_class" in cols_after, (
        "result_class must be present after migration v11"
    )


def test_migration_v11_legacy_rows_default_to_legacy(tmp_path):
    """Migration v11: existing rows get result_class='LEGACY' via column DEFAULT."""
    db_path = str(tmp_path / "gen_legacy.db")

    asyncio.run(_create_v10_db(db_path))
    asyncio.run(_apply_migration(db_path))

    val = asyncio.run(_read_result_class(db_path, "run1"))
    assert val == "LEGACY", (
        f"Legacy row must default to 'LEGACY' after migration, got {val!r}"
    )


def test_migration_v11_idempotent(tmp_path):
    """Migration v11 applied twice must not raise and result_class must still be present."""
    db_path = str(tmp_path / "gen_idem.db")

    asyncio.run(_create_v10_db(db_path))

    # Apply twice
    asyncio.run(_apply_migration(db_path))
    asyncio.run(_apply_migration(db_path))

    cols = asyncio.run(_columns(db_path, "generator_strategies"))
    assert "result_class" in cols
