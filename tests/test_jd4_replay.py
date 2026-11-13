"""JD round 4 (96be46d..5cd1c26): Fresh retry after failed spawn, ghost reservations, aborted winners."""
import asyncio
import threading
from unittest.mock import MagicMock
import pytest
from fastapi import HTTPException, Response
from test_jd_recovery_contract import launches
from backend_nautilus.api import backtest_routes as r, replay_input_evidence as e
from backend_nautilus.api import fresh_run_artifacts as fra
from backend_nautilus.api.fresh_run_artifacts import canonical_fresh_economics
from backend.generator.screening_priority import canonical_yaml_sha256


def fresh_body(letter="a"):
    binding = dict(date_from="2026-01-01", date_to="2026-01-02",
        economics=canonical_fresh_economics(capital=500, leverage=5, slippage_pct=.01, fees_pct=.055, maker_fees_pct=.02),
        execution_mode="nautilus_trade_fill", cache_mode="none", planner_mode="strict",
        dispatch_id="dispatch_" + letter * 32, yaml_sha256=canonical_yaml_sha256("name: probe"))
    return r.RunBody(yaml_content="name: probe", date_from="2026-01-01", date_to="2026-01-02",
                     planner_mode="strict", expected_binding=binding)


def test_fresh_dispatch_retry_after_failed_spawn_launches(launches, monkeypatch):
    # JD-A-001 / JD-B-001 (CRITICAL)
    _, spawn = launches
    monkeypatch.setattr(e, "inspect_inputs", lambda *a: {})
    spawn.side_effect = [OSError("transient spawn failure"), MagicMock(pid=22)]
    with pytest.raises(HTTPException) as first:
        asyncio.run(r.run_backtest(fresh_body("1"), Response()))
    assert first.value.status_code == 500
    r._RUNS.clear()  # restart/eviction of the failed in-memory run
    second = asyncio.run(r.run_backtest(fresh_body("1"), Response()))
    assert second["run_id"] == "naut_dispatch_" + "1" * 32
    assert second.get("fresh_artifact_dir")
    assert spawn.call_count == 2


def test_fresh_dispatch_retry_without_restart_launches(launches, monkeypatch):
    # JD-A-001: retry in the same process (failed run still listed as error)
    _, spawn = launches
    monkeypatch.setattr(e, "inspect_inputs", lambda *a: {})
    spawn.side_effect = [OSError("transient spawn failure"), MagicMock(pid=23)]
    with pytest.raises(HTTPException):
        asyncio.run(r.run_backtest(fresh_body("2"), Response()))
    second = asyncio.run(r.run_backtest(fresh_body("2"), Response()))
    assert second.get("fresh_artifact_dir")
    assert spawn.call_count == 2


@pytest.mark.asyncio
async def test_cancelled_reservation_leaves_no_ghost(launches, monkeypatch):
    # JD-A-002
    launch, spawn = launches
    entered, release = threading.Event(), threading.Event()
    original = r._find_associated_replay
    def scan(context):
        entered.set()
        assert release.wait(5)
        return original(context)
    monkeypatch.setattr(r, "_find_associated_replay", scan)
    monkeypatch.setattr(e, "inspect_inputs", lambda *a: {})
    body = r.RunBody(yaml_content="name: probe", date_from="2026-01-01", date_to="2026-01-02",
                     generator_association={"strategy_id": 1, "generator_run_id": "gen"})
    task = asyncio.create_task(r.run_backtest(body, Response()))
    assert await asyncio.to_thread(entered.wait, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    await asyncio.sleep(0.2)
    assert r._RUNS == {}
    monkeypatch.setattr(r, "_find_associated_replay", original)
    result = await r.run_backtest(body, Response())
    assert not result.get("deduplicated")
    assert spawn.call_count == 1


@pytest.mark.asyncio
async def test_aborted_winner_does_not_block_retry(launches, monkeypatch):
    # JD-B-002: winner raises after reservation and before spawn
    _, spawn = launches
    monkeypatch.setattr(e, "inspect_inputs", lambda *a: {})
    original = fra.prepare_fresh_artifacts
    calls = []
    def prepare(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("prepare failed")
        return original(*a, **k)
    monkeypatch.setattr(fra, "prepare_fresh_artifacts", prepare)
    with pytest.raises(OSError):
        await r.run_backtest(fresh_body("3"), Response())
    assert "naut_dispatch_" + "3" * 32 not in r._RUNS
    waits = []
    original_sleep = asyncio.sleep
    async def fast_sleep(delay):
        waits.append(delay)
        await original_sleep(0)
    monkeypatch.setattr(r.asyncio, "sleep", fast_sleep)
    second = await r.run_backtest(fresh_body("3"), Response())
    assert second.get("fresh_artifact_dir")
    assert waits == []
    assert spawn.call_count == 1


@pytest.mark.asyncio
async def test_delete_during_preparation_releases_joiners(launches, monkeypatch):
    # JD-B-002: DELETE pops the run; a joiner must not wait for it
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    def inspect(*a):
        entered.set()
        assert release.wait(5)
        return {}
    monkeypatch.setattr(e, "inspect_inputs", inspect)
    winner = asyncio.create_task(r.run_backtest(fresh_body("4"), Response()))
    assert await asyncio.to_thread(entered.wait, 2)
    rid = "naut_dispatch_" + "4" * 32
    assert (await r.delete_run(rid)) == {"deleted": rid}
    waits = []
    original_sleep = asyncio.sleep
    async def fast_sleep(delay):
        waits.append(delay)
        await original_sleep(0)
    monkeypatch.setattr(r.asyncio, "sleep", fast_sleep)
    joined = asyncio.create_task(r.run_backtest(fresh_body("4"), Response()))
    await original_sleep(0.05)
    release.set()
    with pytest.raises(HTTPException) as cancelled:
        await winner
    assert cancelled.value.status_code == 409
    result = await joined
    assert result.get("fresh_artifact_dir")
    assert len(waits) < 1200
    assert spawn.call_count == 1
