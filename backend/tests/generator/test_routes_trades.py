"""
Tests de endpoints REST de trades (Fase 2) — generator_routes.py

Cubre:
  - GET /api/generator/strategies/{id}/trades  (básico, paginación, sort, filtros)
  - GET /api/generator/strategies/{id}/trades/stats
  - GET /api/generator/runs/{run_id}/trades   (cross-strategy)
  - Errores 404/400/503
  - Performance: 5000 trades < 200ms
"""
from __future__ import annotations

import time
from typing import Any

import pytest
import aiosqlite
from fastapi.testclient import TestClient
from fastapi import FastAPI

from backend.api.generator_routes import router, set_generator_components
from backend.generator.storage import GeneratorStorage


# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_trade(
    trade_id: int = 1,
    strategy_name: str = "test_strat",
    direction: str = "LONG",
    entry_time: float = 1_700_000_000_000.0,
    exit_time: float | None = 1_700_000_300_000.0,
    pnl_net: float = 12.5,
    exit_reason: str = "take_profit_1",
    market_mode: str = "TRENDING_BULLISH",
    is_partial: bool = False,
) -> dict:
    return {
        "id": trade_id,
        "strategy_name": strategy_name,
        "direction": direction,
        "entry_time": entry_time,
        "entry_price": 50_000.0,
        "exit_time": exit_time,
        "exit_price": 50_200.0 if exit_time else None,
        "exit_reason": exit_reason if exit_time else None,
        "pnl_gross": pnl_net + 0.5,
        "pnl_net": pnl_net,
        "pnl_pct": round(pnl_net / 500.0, 6),
        "duration_seconds": 300.0 if exit_time else None,
        "max_favorable": 15.0,
        "max_adverse": -3.0,
        "convergence_score": 4,
        "market_mode": market_mode,
        "position_size_usdt": 500.0,
        "leverage": 5,
        "entry_fee": 0.275,
        "exit_fee": 0.276,
        "is_partial": is_partial,
    }


class _FakeDB:
    def __init__(self, conn: Any) -> None:
        self._conn = conn


async def _make_storage(conn: Any) -> GeneratorStorage:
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


async def _insert_run(conn: Any, run_id: str) -> None:
    await conn.execute(
        """
        INSERT INTO generator_runs (run_id, status, mode, config_json, created_at)
        VALUES (?, 'completed', 'auto', '{}', '2026-01-01T00:00:00+00:00')
        """,
        (run_id,),
    )
    await conn.commit()


async def _insert_strategy(conn: Any, run_id: str, name: str = "test_strat") -> int:
    cur = await conn.execute(
        """
        INSERT INTO generator_strategies (
            run_id, strategy_name, direction, yaml_content,
            passes_filters, created_at
        ) VALUES (?, ?, 'LONG', 'name: test\n', 1, '2026-01-01T00:00:00+00:00')
        """,
        (run_id, name),
    )
    await conn.commit()
    return int(cur.lastrowid or 0)


async def _setup_basic_storage(count: int = 50):
    """Crea storage en memoria con 1 run, 1 estrategia y N trades (mix win/loss)."""
    conn = await _open_memory_db()
    storage = await _make_storage(conn)
    await _insert_run(conn, "run_test_001")
    strat_id = await _insert_strategy(conn, "run_test_001", "strat_test")

    base = [10.0, -5.0, 20.0, 0.0, -3.0]
    reasons = ["take_profit_1", "stop_loss", "take_profit_2", "breakeven", "stop_loss"]
    trades = [
        _make_trade(
            i,
            pnl_net=base[(i - 1) % len(base)],
            exit_reason=reasons[(i - 1) % len(reasons)],
            entry_time=1_700_000_000_000.0 + i * 60_000,
            exit_time=1_700_000_300_000.0 + i * 60_000,
        )
        for i in range(1, count + 1)
    ]
    await storage._bulk_insert_trades(conn, strategy_id=strat_id, run_id="run_test_001", trades=trades)
    await conn.commit()

    return storage, conn, strat_id


def _make_app(storage: Any) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    set_generator_components(engine=None, storage=storage, ws_manager=None)
    return app


def _make_validation_app() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    return app


def _cleanup():
    set_generator_components(engine=None, storage=None, ws_manager=None)


# ── Tests básicos ─────────────────────────────────────────────────────────────


def test_validate_yaml_rejects_unknown_catalog_indicator():
    """La validación manual debe fallar antes del run si el catálogo no conoce el indicador."""
    yaml_content = """
name: "bad_manual_strategy"
direction: "LONG"
required_conditions:
  - module: "general"
    indicator: "price_high_daily_breakout"
    operator: "=="
    value: true
    description: "Breakout diario"
optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "aggressive_burst_direction"
      operator: "=="
      value: "BUY"
      description: "Indicador runtime no catalogado"
exit_config:
  stop_loss:
    type: "fixed_pct"
    value: 0.5
"""

    with TestClient(_make_validation_app()) as client:
        r = client.post("/api/generator/validate-yaml", json={"yaml_content": yaml_content})

    assert r.status_code == 400
    assert "aggressive_burst_direction" in r.json()["detail"]


def test_validate_yaml_accepts_cataloged_manual_strategy():
    """La UI usa este endpoint para validar con las mismas reglas de /run-manual."""
    yaml_content = """
name: "valid_manual_strategy"
direction: "LONG"
required_conditions:
  - module: "general"
    indicator: "price_high_daily_breakout"
    operator: "=="
    value: true
    description: "Breakout diario"
optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "aggressive_burst_detected"
      operator: "=="
      value: true
      description: "Burst agresivo catalogado"
exit_config:
  stop_loss:
    type: "fixed_pct"
    value: 0.5
"""

    with TestClient(_make_validation_app()) as client:
        r = client.post("/api/generator/validate-yaml", json={"yaml_content": yaml_content})

    assert r.status_code == 200
    assert r.json()["valid"] is True
    assert r.json()["strategy_name"] == "valid_manual_strategy"


@pytest.mark.asyncio
async def test_list_strategy_trades_basic():
    """Endpoint retorna 10 trades y total=50 con campos correctos."""
    storage, conn, strat_id = await _setup_basic_storage()
    try:
        with TestClient(_make_app(storage)) as client:
            r = client.get(f"/api/generator/strategies/{strat_id}/trades?limit=10&offset=0")
        assert r.status_code == 200
        data = r.json()
        assert data["strategy_id"] == strat_id
        assert data["total"] == 50
        assert len(data["trades"]) == 10
        assert data["offset"] == 0
        assert data["limit"] == 10
        item = data["trades"][0]
        assert "pnl_net" in item
        assert "direction" in item
        assert "entry_time" in item
    finally:
        _cleanup()
        await conn.close()


@pytest.mark.asyncio
async def test_list_strategy_trades_pagination():
    """Paginación offset/limit funciona correctamente."""
    storage, conn, strat_id = await _setup_basic_storage()
    try:
        with TestClient(_make_app(storage)) as client:
            r = client.get(f"/api/generator/strategies/{strat_id}/trades?offset=40&limit=10")
        assert r.status_code == 200
        data = r.json()
        assert data["total"] == 50
        assert len(data["trades"]) == 10
        assert data["offset"] == 40
        assert data["limit"] == 10
        assert data["trades"][0]["trade_idx"] == 40
        assert data["trades"][-1]["trade_idx"] == 49
    finally:
        _cleanup()
        await conn.close()


@pytest.mark.asyncio
async def test_list_strategy_trades_sort_pnl_desc():
    """sort=pnl_net&order=desc retorna trades de mayor a menor PnL."""
    storage, conn, strat_id = await _setup_basic_storage()
    try:
        with TestClient(_make_app(storage)) as client:
            r = client.get(f"/api/generator/strategies/{strat_id}/trades?sort=pnl_net&order=desc")
        assert r.status_code == 200
        items = r.json()["trades"]
        pnls = [i["pnl_net"] for i in items]
        assert pnls == sorted(pnls, reverse=True)
    finally:
        _cleanup()
        await conn.close()


@pytest.mark.asyncio
async def test_list_strategy_trades_filter_wins():
    """pnl_filter=win retorna solo trades con pnl_net > 0."""
    storage, conn, strat_id = await _setup_basic_storage()
    try:
        with TestClient(_make_app(storage)) as client:
            r = client.get(f"/api/generator/strategies/{strat_id}/trades?pnl_filter=win")
        assert r.status_code == 200
        data = r.json()
        assert data["total"] == 20
        for item in data["trades"]:
            assert item["pnl_net"] > 0
    finally:
        _cleanup()
        await conn.close()


@pytest.mark.asyncio
async def test_list_strategy_trades_filter_exit_reason():
    """exit_reason=stop_loss retorna solo esos trades."""
    storage, conn, strat_id = await _setup_basic_storage()
    try:
        with TestClient(_make_app(storage)) as client:
            r = client.get(f"/api/generator/strategies/{strat_id}/trades?exit_reason=stop_loss")
        assert r.status_code == 200
        data = r.json()
        assert data["total"] == 20
        for item in data["trades"]:
            assert item["exit_reason"] == "stop_loss"
    finally:
        _cleanup()
        await conn.close()


@pytest.mark.asyncio
async def test_list_strategy_trades_limit_max():
    """limit=501 retorna 422 (FastAPI valida le=500)."""
    storage, conn, strat_id = await _setup_basic_storage()
    try:
        with TestClient(_make_app(storage)) as client:
            r = client.get(f"/api/generator/strategies/{strat_id}/trades?limit=501")
        assert r.status_code == 422
    finally:
        _cleanup()
        await conn.close()


@pytest.mark.asyncio
async def test_list_strategy_trades_sql_injection_attempt():
    """sort con SQL injection retorna 400 (whitelist validation)."""
    storage, conn, strat_id = await _setup_basic_storage()
    try:
        with TestClient(_make_app(storage)) as client:
            r = client.get(
                f"/api/generator/strategies/{strat_id}/trades"
                "?sort=pnl_net%3B+DROP+TABLE+generator_trades"
            )
        assert r.status_code == 400
    finally:
        _cleanup()
        await conn.close()


@pytest.mark.asyncio
async def test_list_strategy_trades_not_found():
    """strategy_id inexistente retorna 404."""
    storage, conn, strat_id = await _setup_basic_storage()
    try:
        with TestClient(_make_app(storage)) as client:
            r = client.get("/api/generator/strategies/99999/trades")
        assert r.status_code == 404
    finally:
        _cleanup()
        await conn.close()


@pytest.mark.asyncio
async def test_list_run_trades_cross_strategy():
    """list_run_trades retorna trades de múltiples estrategias con strategy_name correcto."""
    conn = await _open_memory_db()
    storage = await _make_storage(conn)
    await _insert_run(conn, "run_cross_001")
    id_a = await _insert_strategy(conn, "run_cross_001", "strat_A")
    id_b = await _insert_strategy(conn, "run_cross_001", "strat_B")

    trades_a = [_make_trade(i, strategy_name="strat_A", pnl_net=5.0) for i in range(1, 21)]
    trades_b = [_make_trade(i, strategy_name="strat_B", pnl_net=-2.0) for i in range(21, 41)]

    await storage._bulk_insert_trades(conn, strategy_id=id_a, run_id="run_cross_001", trades=trades_a)
    await storage._bulk_insert_trades(conn, strategy_id=id_b, run_id="run_cross_001", trades=trades_b)
    await conn.commit()

    try:
        with TestClient(_make_app(storage)) as client:
            r = client.get("/api/generator/runs/run_cross_001/trades")
        assert r.status_code == 200
        data = r.json()
        assert data["run_id"] == "run_cross_001"
        assert data["total"] == 40
        names = {i["strategy_name"] for i in data["trades"]}
        assert "strat_A" in names
        assert "strat_B" in names
    finally:
        _cleanup()
        await conn.close()


@pytest.mark.asyncio
async def test_strategy_trades_stats_basic():
    """Stats endpoint retorna métricas correctas para 5 trades."""
    storage, conn, strat_id = await _setup_basic_storage()
    try:
        with TestClient(_make_app(storage)) as client:
            r = client.get(f"/api/generator/strategies/{strat_id}/trades/stats")
        assert r.status_code == 200
        data = r.json()
        assert data["total_trades"] == 50
        assert data["wins"] == 20
        assert data["losses"] == 20
        assert data["breakevens"] == 10
        assert data["win_rate"] == pytest.approx(40.0)
        assert data["total_pnl_net"] == pytest.approx(220.0)  # 10x patrón de 5 trades
        assert "exit_reasons" in data
        assert data["exit_reasons"]["stop_loss"] == 20
    finally:
        _cleanup()
        await conn.close()


@pytest.mark.asyncio
async def test_strategy_trades_stats_empty():
    """Stats con estrategia sin trades retorna total=0 y win_rate=0."""
    conn = await _open_memory_db()
    storage = await _make_storage(conn)
    await _insert_run(conn, "run_empty_001")
    strat_id = await _insert_strategy(conn, "run_empty_001", "strat_empty")

    try:
        with TestClient(_make_app(storage)) as client:
            r = client.get(f"/api/generator/strategies/{strat_id}/trades/stats")
        assert r.status_code == 200
        data = r.json()
        assert data["total_trades"] == 0
        assert data["wins"] == 0
        assert data["losses"] == 0
        assert data["win_rate"] == 0.0
        assert data["total_pnl_net"] == 0.0
        assert data["avg_pnl_net"] is None
    finally:
        _cleanup()
        await conn.close()


@pytest.mark.asyncio
async def test_strategy_trades_stats_performance():
    """5000 trades: el endpoint stats debe responder en < 200ms."""
    conn = await _open_memory_db()
    storage = await _make_storage(conn)
    await _insert_run(conn, "run_perf_001")
    strat_id = await _insert_strategy(conn, "run_perf_001", "strat_perf")

    batch = [
        _make_trade(
            trade_id=i,
            pnl_net=(i % 3 - 1) * 5.0,
            exit_reason="stop_loss" if i % 2 == 0 else "take_profit_1",
            market_mode="TRENDING_BULLISH" if i % 2 == 0 else "RANGE",
        )
        for i in range(1, 5001)
    ]
    await storage._bulk_insert_trades(conn, strategy_id=strat_id, run_id="run_perf_001", trades=batch)
    await conn.commit()

    try:
        with TestClient(_make_app(storage)) as client:
            t0 = time.perf_counter()
            r = client.get(f"/api/generator/strategies/{strat_id}/trades/stats")
            elapsed_ms = (time.perf_counter() - t0) * 1000

        assert r.status_code == 200
        data = r.json()
        assert data["total_trades"] == 5000

        print(f"\n[PERF] stats 5000 trades: {elapsed_ms:.1f}ms")
        assert elapsed_ms < 200, f"Demasiado lento: {elapsed_ms:.1f}ms (límite 200ms)"
    finally:
        _cleanup()
        await conn.close()
