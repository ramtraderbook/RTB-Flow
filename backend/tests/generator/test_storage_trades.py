"""
Tests para persistencia de trades en GeneratorStorage (generator_trades, v10).

Cubre:
  - Migración v10 crea tabla e índices
  - _bulk_insert_trades vacío retorna 0
  - _bulk_insert_trades básico inserta correctamente
  - save_llm_iteration persiste trades con strategy_id correcto
  - save_run persiste trades modo auto
  - Atomicidad: fallo en bulk => rollback, estrategia no persiste
  - Cascade delete (DELETE generator_strategies => generator_trades se elimina por FK)
"""
from __future__ import annotations

from typing import Any

import pytest
import aiosqlite

from backend.generator.storage import GeneratorStorage, SCHEMA_VERSION


# ── Helpers ──────────────────────────────────────────────────────────────────


def _make_trade(
    trade_id: int = 1,
    strategy_name: str = "test_strat",
    direction: str = "LONG",
    entry_time: float = 1_700_000_000_000.0,
    exit_time: float | None = 1_700_000_300_000.0,
    pnl_net: float = 12.5,
) -> dict:
    """Retorna un dict que imita SimulatedTrade.to_dict()."""
    return {
        "id": trade_id,
        "strategy_name": strategy_name,
        "direction": direction,
        "entry_time": entry_time,
        "entry_price": 50_000.0,
        "exit_time": exit_time,
        "exit_price": 50_200.0 if exit_time else None,
        "exit_reason": "take_profit_2" if exit_time else None,
        "pnl_gross": 13.0,
        "pnl_net": pnl_net,
        "pnl_pct": 0.025,
        "duration_seconds": 300.0 if exit_time else None,
        "max_favorable": 15.0,
        "max_adverse": -3.0,
        "convergence_score": 4,
        "market_mode": "TRENDING_BULLISH",
        "position_size_usdt": 500.0,
        "leverage": 5,
        "entry_fee": 0.275,
        "exit_fee": 0.276,
        "is_partial": False,
    }


class _FakeDB:
    """Wrapper mínimo que imita Database._conn para GeneratorStorage."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn


async def _make_storage(conn: Any) -> GeneratorStorage:
    """Crea un GeneratorStorage con una DB en memoria ya inicializada."""
    db = _FakeDB(conn)
    storage = GeneratorStorage(db)  # type: ignore[arg-type]
    await storage.initialize()
    return storage


async def _open_memory_db() -> aiosqlite.Connection:
    conn = await aiosqlite.connect(":memory:")
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute("PRAGMA foreign_keys=ON;")
    conn.row_factory = aiosqlite.Row
    return conn


async def _insert_strategy(conn: Any, run_id: str = "run_x") -> int:
    """Inserta una strategy mínima y retorna su id para satisfacer la FK."""
    cur = await conn.execute(
        """
        INSERT INTO generator_strategies (
            run_id, strategy_name, direction, yaml_content,
            passes_filters, created_at
        ) VALUES (?, 'test_strat', 'LONG', 'name: test_strat\n', 1, '2026-01-01T00:00:00+00:00')
        """,
        (run_id,),
    )
    return int(cur.lastrowid or 0)


def _make_fitness_result(
    strategy_name: str = "strat_a",
    trades: list[dict] | None = None,
) -> Any:
    """Crea un FitnessResult mínimo válido para save_run."""
    from backend.generator.fitness import FitnessResult

    r = FitnessResult(
        strategy_name=strategy_name,
        net_profit=10.0,
        profit_factor=1.5,
        max_drawdown_pct=-5.0,
        total_trades=len(trades) if trades else 0,
        win_rate=60.0,
        avg_trade_pnl=2.0,
        max_consecutive_losses=2,
        payout_ratio=1.2,
        sharpe=1.1,
        sortino=1.3,
        avg_duration_minutes=10.0,
        ret_dd_ratio=2.0,
        stagnation_pct=20.0,
        stability=0.8,
        fitness_score=0.65,
        passes_filters=True,
        filter_failures=[],
        backtest_mode="fast",
        period_days=7,
    )
    r.direction = "LONG"
    r.yaml_content = "name: strat_a\n"
    r.equity_curve = []
    r.exit_reasons_summary = {}
    r.trades = trades or []
    return r


def _make_generator_result(
    run_id: str = "gen_test_001",
    all_results: list | None = None,
) -> Any:
    """Crea un GeneratorResult mínimo válido para save_run."""
    from backend.generator.engine import GeneratorResult

    return GeneratorResult(
        run_id=run_id,
        status="completed",
        config={"mode": "auto"},
        total_generated=1,
        total_tested=1,
        total_passed=1,
        total_failed=0,
        elapsed_seconds=1.0,
        results=all_results or [],
        all_results=all_results or [],
    )


# ── Tests ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_migration_v10_creates_table():
    """v10: generator_trades existe con los índices esperados."""
    conn = await _open_memory_db()
    try:
        await _make_storage(conn)

        # Verificar tabla
        async with conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='generator_trades';"
        ) as cur:
            row = await cur.fetchone()
        assert row is not None, "tabla generator_trades no fue creada"

        # Verificar índices
        async with conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_gen_trades%';"
        ) as cur:
            rows = await cur.fetchall()
        index_names = {r[0] for r in rows}
        assert "idx_gen_trades_strategy" in index_names
        assert "idx_gen_trades_run" in index_names
        assert "idx_gen_trades_exit_time" in index_names

        # El user_version debe coincidir con el SCHEMA_VERSION vigente (no
        # hardcodear un número: el schema evoluciona con cada migración).
        async with conn.execute("PRAGMA user_version;") as cur:
            row = await cur.fetchone()
        assert row[0] == SCHEMA_VERSION
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_bulk_insert_empty_returns_zero():
    """_bulk_insert_trades con lista vacía retorna 0 sin error."""
    conn = await _open_memory_db()
    try:
        storage = await _make_storage(conn)
        strategy_id = await _insert_strategy(conn, run_id="r1")
        result = await storage._bulk_insert_trades(conn, strategy_id=strategy_id, run_id="r1", trades=[])
        assert result == 0

        # Verificar que no se insertó nada
        async with conn.execute("SELECT COUNT(*) FROM generator_trades;") as cur:
            row = await cur.fetchone()
        assert row[0] == 0
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_bulk_insert_basic():
    """_bulk_insert_trades inserta N trades con los campos correctos."""
    conn = await _open_memory_db()
    try:
        storage = await _make_storage(conn)

        strategy_id = await _insert_strategy(conn, run_id="run_x")
        trades = [_make_trade(i, exit_time=None if i == 2 else 1_700_000_300_000.0) for i in range(1, 4)]
        n = await storage._bulk_insert_trades(conn, strategy_id=strategy_id, run_id="run_x", trades=trades)
        await conn.commit()

        assert n == 3

        async with conn.execute(
            "SELECT * FROM generator_trades WHERE run_id = 'run_x' ORDER BY trade_idx;"
        ) as cur:
            rows = await cur.fetchall()
        assert len(rows) == 3

        # Verificar trade con exit_time=None => NULL
        row_2 = rows[1]  # trade id=2, exit_time=None
        assert row_2["exit_time"] is None
        assert row_2["strategy_id"] == strategy_id
        assert row_2["direction"] == "LONG"
        assert row_2["run_id"] == "run_x"
        assert row_2["trade_idx"] == 1
        assert row_2["fees"] == pytest.approx(0.551)

        # Verificar que entry_time se guardó como int
        row_1 = rows[0]
        assert isinstance(row_1["entry_time"], int)
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_save_llm_iteration_persists_trades():
    """save_llm_iteration persiste trades con strategy_id correcto."""
    conn = await _open_memory_db()
    try:
        storage = await _make_storage(conn)

        trades = [_make_trade(1), _make_trade(2)]
        backtest_result = {
            "metrics": {"total_pnl": 20.0},
            "equity_curve": [],
            "trades": trades,
            "outcome": "PASS",
        }
        fitness_result = {
            "strategy_name": "llm_strat_1",
            "direction": "LONG",
            "passes_filters": True,
            "filter_failures": [],
            "fitness_score": 0.72,
            "profit_factor": 1.6,
            "win_rate": 65.0,
            "max_drawdown_pct": -4.0,
            "total_trades": 2,
            "net_profit": 20.0,
            "ret_dd_ratio": 5.0,
            "stagnation_pct": 10.0,
            "stability": 0.9,
            "sharpe": 1.4,
            "avg_duration_minutes": 8.0,
            "payout_ratio": 1.3,
            "max_consecutive_losses": 1,
        }

        strategy_id = await storage.save_llm_iteration(
            run_id="run_llm_001",
            iteration_number=1,
            strategy_yaml="name: llm_strat_1\n",
            yaml_content="name: llm_strat_1\n",
            backtest_result=backtest_result,
            fitness_result=fitness_result,
        )

        assert strategy_id > 0

        # Verificar trades persistidos
        async with conn.execute(
            "SELECT * FROM generator_trades WHERE strategy_id = ?;",
            (strategy_id,),
        ) as cur:
            rows = await cur.fetchall()

        assert len(rows) == 2
        assert rows[0]["run_id"] == "run_llm_001"
        assert rows[0]["strategy_id"] == strategy_id
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_save_llm_iteration_propagates_screening_result_class():
    """LLM Nautilus iterations must persist result_class=SCREENING from metrics.

    Regression for the production-gate bypass: save_llm_iteration previously omitted
    result_class, so the DB default ('LEGACY') let SCREENING results skip the
    SCREENING→production gate. The eval's metrics.result_class must be propagated.
    """
    conn = await _open_memory_db()
    try:
        storage = await _make_storage(conn)
        backtest_result = {
            "metrics": {"total_pnl": 5.0, "result_class": "SCREENING"},
            "equity_curve": [],
            "trades": [],
            "outcome": "PASS",
        }
        fitness_result = {"strategy_name": "llm_screen", "direction": "LONG", "passes_filters": True}
        sid = await storage.save_llm_iteration(
            run_id="run_screen", iteration_number=1,
            strategy_yaml="name: llm_screen\n", yaml_content="name: llm_screen\n",
            backtest_result=backtest_result, fitness_result=fitness_result,
        )
        async with conn.execute(
            "SELECT result_class FROM generator_strategies WHERE id = ?;", (sid,)
        ) as cur:
            row = await cur.fetchone()
        assert row["result_class"] == "SCREENING"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_save_llm_iteration_defaults_legacy_when_no_result_class():
    """No result_class in metrics (legacy eval) → defaults to LEGACY (gate not applied)."""
    conn = await _open_memory_db()
    try:
        storage = await _make_storage(conn)
        backtest_result = {"metrics": {"total_pnl": 5.0}, "equity_curve": [], "trades": [], "outcome": "PASS"}
        fitness_result = {"strategy_name": "llm_legacy", "direction": "LONG", "passes_filters": True}
        sid = await storage.save_llm_iteration(
            run_id="run_legacy", iteration_number=1,
            strategy_yaml="name: llm_legacy\n", yaml_content="name: llm_legacy\n",
            backtest_result=backtest_result, fitness_result=fitness_result,
        )
        async with conn.execute(
            "SELECT result_class FROM generator_strategies WHERE id = ?;", (sid,)
        ) as cur:
            row = await cur.fetchone()
        assert row["result_class"] == "LEGACY"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_save_run_persists_trades_auto_mode():
    """save_run (modo auto) persiste los trades de cada FitnessResult."""
    conn = await _open_memory_db()
    try:
        storage = await _make_storage(conn)

        trades_a = [_make_trade(1, strategy_name="s_a"), _make_trade(2, strategy_name="s_a")]
        trades_b = [_make_trade(3, strategy_name="s_b")]

        r_a = _make_fitness_result("s_a", trades=trades_a)
        r_b = _make_fitness_result("s_b", trades=trades_b)

        gen_result = _make_generator_result("gen_auto_001", all_results=[r_a, r_b])
        run_db_id = await storage.save_run(gen_result)

        assert run_db_id > 0

        # Verificar total de trades
        async with conn.execute(
            "SELECT COUNT(*) FROM generator_trades WHERE run_id = 'gen_auto_001';"
        ) as cur:
            row = await cur.fetchone()
        assert row[0] == 3  # 2 + 1

        # Verificar que cada trade tiene el strategy_id correcto
        async with conn.execute(
            """
            SELECT t.strategy_id, s.strategy_name, COUNT(*) as cnt
            FROM generator_trades t
            JOIN generator_strategies s ON s.id = t.strategy_id
            WHERE t.run_id = 'gen_auto_001'
            GROUP BY t.strategy_id, s.strategy_name
            ORDER BY s.strategy_name;
            """
        ) as cur:
            rows = await cur.fetchall()

        assert len(rows) == 2
        assert rows[0]["strategy_name"] == "s_a"
        assert rows[0]["cnt"] == 2
        assert rows[1]["strategy_name"] == "s_b"
        assert rows[1]["cnt"] == 1
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_atomicity_bulk_failure_rollbacks_strategy():
    """Si _bulk_insert_trades falla, la transacción hace rollback y no persiste la estrategia."""
    conn = await _open_memory_db()
    try:
        storage = await _make_storage(conn)

        trades = [_make_trade(1)]
        r = _make_fitness_result("strat_fail", trades=trades)
        gen_result = _make_generator_result("gen_fail_001", all_results=[r])

        # Parchear _bulk_insert_trades para que lance una excepción
        original = storage._bulk_insert_trades

        async def _boom(conn, strategy_id, run_id, trades):
            raise RuntimeError("simulated bulk failure")

        storage._bulk_insert_trades = _boom  # type: ignore[assignment]

        with pytest.raises(RuntimeError, match="simulated bulk failure"):
            await storage.save_run(gen_result)

        # La estrategia NO debe haberse persistido (rollback)
        async with conn.execute(
            "SELECT COUNT(*) FROM generator_strategies WHERE run_id = 'gen_fail_001';"
        ) as cur:
            row = await cur.fetchone()
        assert row[0] == 0, "estrategia no debería existir tras rollback"

        # Tampoco trades
        async with conn.execute(
            "SELECT COUNT(*) FROM generator_trades WHERE run_id = 'gen_fail_001';"
        ) as cur:
            row = await cur.fetchone()
        assert row[0] == 0
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_cascade_delete():
    """Eliminar una estrategia elimina sus trades por FK ON DELETE CASCADE."""
    conn = await _open_memory_db()
    try:
        storage = await _make_storage(conn)

        trades = [_make_trade(1)]
        r = _make_fitness_result("strat_cascade", trades=trades)
        gen_result = _make_generator_result("gen_cascade_001", all_results=[r])
        await storage.save_run(gen_result)

        # Verificar que trades existen
        async with conn.execute(
            "SELECT COUNT(*) FROM generator_trades WHERE run_id = 'gen_cascade_001';"
        ) as cur:
            row = await cur.fetchone()
        assert row[0] == 1

        # Borrar la estrategia
        await conn.execute(
            "DELETE FROM generator_strategies WHERE run_id = 'gen_cascade_001';"
        )
        await conn.commit()

        # Los trades se eliminan por FK CASCADE
        async with conn.execute(
            "SELECT COUNT(*) FROM generator_trades WHERE run_id = 'gen_cascade_001';"
        ) as cur:
            row = await cur.fetchone()
        assert row[0] == 0
    finally:
        await conn.close()
