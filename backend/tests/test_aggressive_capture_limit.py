"""Captura SQLite acotada sin pausar el flujo live ni descartar pendientes."""
from __future__ import annotations

import logging
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from backend.engine.aggressive_orders import AggressiveOrderTracker


def trade(ts: int, quantity: float = 0.02) -> dict:
    return {"timestamp": ts, "price": 65000.0 + ts, "quantity": quantity,
            "is_buyer_maker": False}


def test_default_pending_capture_is_bounded_without_changing_live_summary():
    tracker = AggressiveOrderTracker()
    for ts in range(10005):
        assert tracker.add(trade(ts)) is not None
    assert len(tracker.snapshot_pending()) == 10000
    assert tracker.get_summary()["large_buy_count"] == 10005
    assert tracker.get_recent(limit=1)[0]["timestamp"] == 10004
    assert tracker.get_capture_status()["skipped_total"] == 5


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_pending_limit_requires_positive_integer(limit):
    with pytest.raises(ValueError, match="pending_limit debe ser un entero positivo"):
        AggressiveOrderTracker(pending_limit=limit)


@pytest.mark.asyncio
async def test_failed_flush_retains_exact_batch_then_commit_resumes_capture(tmp_path, caplog):
    from backend.main import flush_aggressive_orders_once
    from backend.storage.database import Database

    tracker = AggressiveOrderTracker(pending_limit=2)
    accepted = [tracker.add(trade(1)), tracker.add(trade(2))]

    class FailedDatabase:
        async def insert_aggressive_orders(self, rows):
            assert all(a is b for a, b in zip(rows, accepted))
            raise sqlite3.OperationalError("synthetic disk full")

    with caplog.at_level(logging.WARNING, logger="backend.engine.aggressive_orders"):
        for ts in range(3, 6):
            with pytest.raises(sqlite3.OperationalError, match="^synthetic disk full$"):
                await flush_aggressive_orders_once(FailedDatabase(), tracker)
            tracker.add(trade(ts))
            assert all(a is b for a, b in zip(tracker.snapshot_pending(), accepted))
            assert len(tracker.snapshot_pending()) == 2
        tracker.add(trade(6, quantity=0.001))  # No era elegible para SQLite.
        status = tracker.get_capture_status()
        assert status == {
            "pending": 2, "pending_limit": 2, "paused": True,
            "skipped_total": 3, "gap_count": 1,
            "last_gap_start_timestamp": 3, "last_skipped_timestamp": 5,
        }
        tracker.ack_flushed([])
        assert tracker.get_capture_status() == status
        database = Database(str(tmp_path / "recovered.db"))
        await database.connect()
        try:
            assert await flush_aggressive_orders_once(database, tracker) == 2
            assert tracker.snapshot_pending() == []
            assert tracker.get_capture_status()["paused"] is False
            tracker.add(trade(7))
            assert await flush_aggressive_orders_once(database, tracker) == 1
        finally:
            await database.close()
    with sqlite3.connect(tmp_path / "recovered.db") as connection:
        assert connection.execute("SELECT timestamp FROM aggressive_orders ORDER BY timestamp").fetchall() == [(1,), (2,), (7,)]
    assert [r.getMessage() for r in caplog.records if r.name == "backend.engine.aggressive_orders"] == [
        "Captura SQLite de órdenes agresivas pausada: límite=2; pendientes conservados, hueco de captura iniciado en 3",
        "Captura SQLite de órdenes agresivas reanudada tras persistir pendientes; registros no capturados acumulados=3",
    ]
    assert tracker.get_summary()["large_buy_count"] == 6
    assert tracker.get_capture_status()["skipped_total"] == 3


@pytest.mark.asyncio
async def test_capture_pause_keeps_market_processing_and_reports_http_gap(monkeypatch):
    from backend.main import AppState
    from backend.api import routes

    state = AppState()
    state.aggressive_tracker = AggressiveOrderTracker(pending_limit=2)
    state.aggregator = SimpleNamespace(process_trade=AsyncMock())
    scheduled, freshness = [], []
    state.indicator_scheduler = SimpleNamespace(push_trades=lambda batch: scheduled.extend(batch))
    state.signal_engine = SimpleNamespace(touch_source=lambda name, ts: freshness.append((name, ts)))
    monkeypatch.setattr(routes, "_app_state", state)
    app = FastAPI()
    app.include_router(routes.router)
    for ts in range(1, 11):
        await state._handle_critical_event({"type": "trade", "data": trade(ts)})
    assert state.aggregator.process_trade.await_count == 10
    assert scheduled == [trade(ts) for ts in range(1, 11)]
    assert freshness == [("aggTrade", ts) for ts in range(1, 11)]
    assert state.last_price == trade(10)["price"]
    assert [row["timestamp"] for row in state.aggressive_tracker.snapshot_pending()] == [1, 2]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/aggressive-orders")
    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 10
    assert payload["summary"]["large_buy_count"] == 10
    assert payload["orders"][0]["timestamp"] == 10
    assert payload["capture"] == {
        "pending": 2, "pending_limit": 2, "paused": True,
        "skipped_total": 8, "gap_count": 1,
        "last_gap_start_timestamp": 3, "last_skipped_timestamp": 10,
    }
