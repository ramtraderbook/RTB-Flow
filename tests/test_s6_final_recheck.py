"""Final S6 recheck: identity-index invalidation and bounded Fresh join only."""
import asyncio
import json
import threading
import pytest
from fastapi import HTTPException, Response
from test_jd_recovery_contract import launches, hashes
from backend_nautilus.api import backtest_routes as r, replay_input_evidence as e


def test_same_identity_corruption_still_named_after_index_warmup(launches, tmp_path):
    # S6(b): changing an existing launch record does not change root-dir mtime.
    launch, spawn = launches
    old = launch(sid=2)["run_id"]
    r._RUNS.clear()
    root = tmp_path / "tracking"
    path = root / old / "launch.json"
    record = json.loads(path.read_text())
    target = {**record["context"], "strategy_id": 1}
    assert r._find_associated_replay(target) is None
    stamp = root.stat().st_mtime_ns
    path.write_text(json.dumps({**record, "context": target, "started_at": "malformed"}))
    assert root.stat().st_mtime_ns == stamp
    before = hashes(tmp_path)
    try:
        outcome = launch(sid=1)
    except HTTPException as exc:
        outcome = exc
    print("WARM_IDENTITY_EDIT", repr(outcome), "SPAWNS", spawn.call_count,
          "BYTES_UNCHANGED", hashes(tmp_path) == before)
    assert isinstance(outcome, HTTPException), "cached identity hid matching corrupt evidence"
    assert outcome.status_code == 409
    assert outcome.detail == f"Replay deduplication unavailable: record {old}: invalid started_at"
    assert hashes(tmp_path) == before
    assert spawn.call_count == 1


@pytest.mark.asyncio
async def test_join_timeout_is_named_409_without_second_spawn(launches, monkeypatch):
    # S6(a)(b): exercise the ~60-second retry branch without wall-clock waiting.
    from backend.generator.screening_priority import canonical_yaml_sha256
    from backend_nautilus.api.fresh_run_artifacts import canonical_fresh_economics
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    def inspect(*args):
        entered.set()
        assert release.wait(5)
        return {}
    monkeypatch.setattr(e, "inspect_inputs", inspect)
    binding = dict(date_from="2026-01-01", date_to="2026-01-02",
        economics=canonical_fresh_economics(capital=500, leverage=5, slippage_pct=.01, fees_pct=.055, maker_fees_pct=.02),
        execution_mode="nautilus_trade_fill", cache_mode="none", planner_mode="strict",
        dispatch_id="dispatch_" + "c" * 32, yaml_sha256=canonical_yaml_sha256("name: probe"))
    body = r.RunBody(yaml_content="name: probe", date_from="2026-01-01", date_to="2026-01-02",
                     expected_binding=binding, planner_mode="strict")
    original_sleep, waits = asyncio.sleep, []
    async def fast_sleep(delay):
        waits.append(delay)
        await original_sleep(0)
    first = asyncio.create_task(r.run_backtest(body, Response()))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        monkeypatch.setattr(r.asyncio, "sleep", fast_sleep)
        with pytest.raises(HTTPException) as error:
            await r.run_backtest(body, Response())
        assert error.value.status_code == 409
        assert error.value.detail == "Fresh dispatch still preparing; retry"
        assert waits == [.05] * 1200
        assert spawn.call_count == 0
    finally:
        release.set()
        result = await first
    assert result["fresh_artifact_dir"]
    assert spawn.call_count == 1
