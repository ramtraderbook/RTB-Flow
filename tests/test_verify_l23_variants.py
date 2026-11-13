"""S2/S6(a,b,i): scoped receipt and sealed-binding regression variants."""
import asyncio
import os
import threading
import time
import pytest
from fastapi import HTTPException, Response
from test_jd_recovery_contract import launches, hashes
from backend_nautilus.api import backtest_routes as r, replay_tracking as t, replay_input_evidence as e
from backend_nautilus.api.fresh_run_artifacts import canonical_fresh_economics
from backend.generator.screening_priority import canonical_yaml_sha256


@pytest.mark.parametrize("raw", ["null", "true", "0", "{}", '{"status":"cancelled"}'])
def test_retention_invalid_receipt_is_immutable(launches, tmp_path, monkeypatch, raw):
    launch, spawn = launches
    rid = launch()["run_id"]
    r._RUNS.clear()
    receipt = tmp_path / "tracking" / rid / "terminal.json"
    receipt.write_text(raw)
    stamp = time.time() - 31 * 86400
    os.utime(receipt, (stamp, stamp))
    monkeypatch.setattr(r, "_last_tracking_prune", 0.0)
    before = hashes(tmp_path)
    assert r._prune_tracking_records() == 0
    assert hashes(tmp_path) == before
    assert spawn.call_count == 1


def test_retention_unreadable_receipt_is_immutable(launches, tmp_path, monkeypatch):
    launch, spawn = launches
    rid = launch()["run_id"]
    root = tmp_path / "tracking"
    t.finish(root, rid, "error")
    stamp = time.time() - 31 * 86400
    os.utime(root / rid / "terminal.json", (stamp, stamp))
    original = t.load
    def denied(*args, **kwargs):
        raise PermissionError("receipt read denied")
    monkeypatch.setattr(t, "load", denied)
    monkeypatch.setattr(r, "_last_tracking_prune", 0.0)
    before = hashes(tmp_path)
    assert r._prune_tracking_records() == 0
    assert hashes(tmp_path) == before
    monkeypatch.setattr(t, "load", original)
    assert t.load(root, rid)["status"] == "error"
    assert spawn.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("leverage", 6), ("slippage_pct", .02),
    ("fees_pct", .06), ("maker_fees_pct", .03), ("date_to", "2026-01-03"),
    ("yaml_content", "name: other")])
async def test_preparing_join_requires_all_binding_fields(launches, tmp_path, monkeypatch, field, value):
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    def inspect(*args):
        entered.set()
        assert release.wait(5)
        return {}
    monkeypatch.setattr(e, "inspect_inputs", inspect)
    def body(**changes):
        values = dict(yaml_content="name: probe", date_from="2026-01-01",
            date_to="2026-01-02", capital=500, leverage=5, slippage_pct=.01,
            fees_pct=.055, maker_fees_pct=.02, planner_mode="strict") | changes
        binding = {key: values[key] for key in ("date_from", "date_to", "planner_mode")}
        binding.update(economics=canonical_fresh_economics(**{key: values[key]
            for key in ("capital", "leverage", "slippage_pct", "fees_pct", "maker_fees_pct")}),
            execution_mode="nautilus_trade_fill", cache_mode="none",
            dispatch_id="dispatch_" + "e" * 32,
            yaml_sha256=canonical_yaml_sha256(values["yaml_content"]))
        return r.RunBody(**values, expected_binding=binding)
    first = asyncio.create_task(r.run_backtest(body(), Response()))
    timer = threading.Timer(2, release.set)
    timer.start()
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        before = hashes(tmp_path)
        with pytest.raises(HTTPException) as error:
            await r.run_backtest(body(**{field: value}), Response())
        assert error.value.status_code == 409
        assert error.value.detail == "Fresh dispatch identity conflict"
        assert hashes(tmp_path) == before
        assert spawn.call_count == 0
    finally:
        release.set()
        timer.cancel()
        result = await first
    assert result["fresh_artifact_dir"]
    assert spawn.call_count == 1
