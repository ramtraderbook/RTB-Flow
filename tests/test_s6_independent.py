"""S6 concurrency regressions; synthetic processes and scratch state only."""
import asyncio
import threading
from unittest.mock import MagicMock
import pytest
from fastapi import FastAPI, Response
from httpx import ASGITransport, AsyncClient
from test_jd_recovery_contract import launches
from backend_nautilus.api import backtest_routes as r, replay_input_evidence as e


def payload(**extra):
    return dict(yaml_content="name: probe", date_from="2026-01-01", date_to="2026-01-02", **extra)


@pytest.mark.asyncio
async def test_delete_pending_launch_prevents_later_spawn(launches, monkeypatch):
    # S6(b), S1/S2: DELETE now overlaps the threaded inspection.
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    def inspect(*args):
        entered.set()
        assert release.wait(3)
        return {}
    monkeypatch.setattr(e, "inspect_inputs", inspect)
    monkeypatch.setattr(r.subprocess, "run", MagicMock())
    app = FastAPI()
    app.include_router(r.router)
    timer = threading.Timer(1, release.set)
    timer.start()
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as c:
            task = asyncio.create_task(c.post("/api/nautilus/backtest/run", json=payload(generator_association={"strategy_id": 1, "generator_run_id": "gen"})))
            for _ in range(400):
                if task.done() or entered.is_set():
                    break
                await asyncio.sleep(.005)
            assert task.done() or entered.is_set()
            listed = await c.get("/api/nautilus/backtest/runs")
            assert listed.status_code == 200
            rid = listed.json()[0]["run_id"]
            before = spawn.call_count
            deleted = await c.delete(f"/api/nautilus/backtest/runs/{rid}")
            assert deleted.status_code == 200
            assert deleted.json() == {"deleted": rid}
            release.set()
            result = await task
            print("DELETE_RACE", before, spawn.call_count, result.status_code, rid in r._RUNS)
            assert spawn.call_count == before, "spawn after successful DELETE"
    finally:
        release.set()
        timer.cancel()


@pytest.mark.asyncio
async def test_concurrent_milestone_dispatch_stays_idempotent(launches, monkeypatch):
    # S6(a)(b), S1: observation must preserve Fresh dispatch single-flight.
    from backend.generator.screening_priority import canonical_yaml_sha256
    from backend_nautilus.api.fresh_run_artifacts import canonical_fresh_economics
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    calls = []
    def inspect(*args):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            assert release.wait(3)
        return {}
    monkeypatch.setattr(e, "inspect_inputs", inspect)
    binding = dict(date_from="2026-01-01", date_to="2026-01-02",
        economics=canonical_fresh_economics(capital=500, leverage=5, slippage_pct=.01, fees_pct=.055, maker_fees_pct=.02),
        execution_mode="nautilus_trade_fill", cache_mode="none", planner_mode="strict",
        dispatch_id="dispatch_" + "a" * 32, yaml_sha256=canonical_yaml_sha256("name: probe"))
    app = FastAPI()
    app.include_router(r.router)
    timer = threading.Timer(1, release.set)
    timer.start()
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as c:
            body = payload(expected_binding=binding, planner_mode="strict")
            task = asyncio.create_task(c.post("/api/nautilus/backtest/run", json=body))
            for _ in range(400):
                if task.done() or entered.is_set():
                    break
                await asyncio.sleep(.005)
            assert task.done() or entered.is_set()
            second = await c.post("/api/nautilus/backtest/run", json=body)
            release.set()
            first = await task
            print("FRESH_RACE", first.status_code, first.text, second.status_code, spawn.call_count)
            assert (first.status_code, second.status_code) == (200, 200)
            assert first.json()["run_id"] == second.json()["run_id"]
            assert spawn.call_count == 1
    finally:
        release.set()
        timer.cancel()


@pytest.mark.asyncio
async def test_scan_offloop_and_twelve_callers_join(launches, monkeypatch):
    # S6(b): block the scan, not just input inspection.
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    original = r._find_associated_replay
    ids = []
    def scan(context):
        ids.append(threading.get_ident())
        entered.set()
        assert release.wait(3)
        return original(context)
    monkeypatch.setattr(r, "_find_associated_replay", scan)
    monkeypatch.setattr(e, "inspect_inputs", lambda *a: {})
    timer = threading.Timer(2, release.set)
    timer.start()
    body = r.RunBody(**payload(generator_association={"strategy_id": 1, "generator_run_id": "gen"}))
    try:
        first = asyncio.create_task(r.run_backtest(body, Response()))
        assert await asyncio.to_thread(entered.wait, 1)
        assert not release.is_set()
        assert await r.list_runs() == []
        assert ids[0] != threading.get_ident()
        others = [asyncio.create_task(r.run_backtest(body, Response())) for _ in range(11)]
        release.set()
        results = await asyncio.gather(first, *others)
        assert len({x["run_id"] for x in results}) == 1
        assert spawn.call_count == 1
    finally:
        release.set()
        timer.cancel()
