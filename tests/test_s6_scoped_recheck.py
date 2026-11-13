"""Recheck only DELETE, milestone single-flight and tracking retention blockers."""
import asyncio
import threading
from unittest.mock import MagicMock
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from test_jd_recovery_contract import launches, hashes
from backend_nautilus.api import backtest_routes as r, replay_input_evidence as e, replay_tracking as t


@pytest.mark.asyncio
async def test_cancelled_preparation_returns_named_409_without_later_writes(launches, tmp_path, monkeypatch):
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    def inspect(*args):
        entered.set()
        assert release.wait(3)
        return {}
    monkeypatch.setattr(e, "inspect_inputs", inspect)
    monkeypatch.setattr(r.subprocess, "run", MagicMock(side_effect=AssertionError("no process to kill")))
    app = FastAPI()
    app.include_router(r.router)
    timer = threading.Timer(2, release.set)
    timer.start()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            task = asyncio.create_task(c.post("/api/nautilus/backtest/run", json={
                "yaml_content": "name: probe", "date_from": "2026-01-01", "date_to": "2026-01-02",
                "generator_association": {"strategy_id": 1, "generator_run_id": "gen"}}))
            assert await asyncio.to_thread(entered.wait, 1)
            rid = next(iter(r._RUNS))
            deleted = await c.delete(f"/api/nautilus/backtest/runs/{rid}")
            assert deleted.status_code == 200
            assert deleted.json() == {"deleted": rid}
            before = hashes(tmp_path)
            release.set()
            response = await task
            assert response.status_code == 409
            assert response.json() == {"detail": "Replay launch cancelled before start"}
            assert hashes(tmp_path) == before
            assert r._RUNS == {}
            spawn.assert_not_called()
    finally:
        release.set()
        timer.cancel()


@pytest.mark.asyncio
async def test_milestone_join_preserves_launch_fresh_contract(launches, monkeypatch):
    from backend.generator import milestone_runtime
    from backend.generator.screening_priority import canonical_yaml_sha256
    from backend_nautilus.api.fresh_run_artifacts import canonical_fresh_economics
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    def inspect(*args):
        entered.set()
        assert release.wait(3)
        return {}
    monkeypatch.setattr(e, "inspect_inputs", inspect)
    binding = dict(date_from="2026-01-01", date_to="2026-01-02",
        economics=canonical_fresh_economics(capital=500, leverage=5, slippage_pct=.01, fees_pct=.055, maker_fees_pct=.02),
        execution_mode="nautilus_trade_fill", cache_mode="none", planner_mode="strict",
        dispatch_id="dispatch_" + "b" * 32, yaml_sha256=canonical_yaml_sha256("name: probe"))
    timer = threading.Timer(1, release.set)
    timer.start()
    try:
        first = asyncio.create_task(milestone_runtime.launch_fresh(binding, "name: probe"))
        for _ in range(400):
            if first.done() or entered.is_set():
                break
            await asyncio.sleep(.005)
        assert first.done() or entered.is_set()
        try:
            second = await milestone_runtime.launch_fresh(binding, "name: probe")
        except Exception as exc:
            second = exc
        release.set()
        initial = await first
        print("MILESTONE_JOIN", initial, repr(second), spawn.call_count)
        assert not isinstance(second, Exception), repr(second)
        assert second == initial
        assert spawn.call_count == 1
    finally:
        release.set()
        timer.cancel()


def test_retention_preserves_interrupted_tracking_scan_observation(launches, tmp_path, monkeypatch):
    # Retention must not delete interrupted evidence. Also expose scan work count.
    root, output = tmp_path / "tracking", tmp_path / "out"
    output.mkdir()
    for n in range(128):
        t.create(root, f"naut_interrupted_{n}", {"strategy_id": 99}, output, "probe")
    original, visited = t.launch_context, []
    def counted(root, rid):
        visited.append(rid)
        return original(root, rid)
    monkeypatch.setattr(t, "launch_context", counted)
    monkeypatch.setattr(r, "_last_tracking_prune", 0.0)
    before = hashes(tmp_path)
    assert r._find_associated_replay({"strategy_id": 1}) is None
    assert hashes(tmp_path) == before
    assert len(list(root.iterdir())) == 128
    print("INTERRUPTED_TRACKING_SCANNED", len(visited), "RETAINED", len(list(root.iterdir())))
