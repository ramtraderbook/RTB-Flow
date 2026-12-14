"""Independent S1/S2/S6, JD4 fix-line probes; synthetic IO and mocked spawn only."""
import asyncio
import json
import os
import threading
from unittest.mock import AsyncMock, MagicMock
import pytest
from fastapi import HTTPException, Response
from test_jd_recovery_contract import launches, hashes
from test_jd4_replay import fresh_body
from backend_nautilus.api import backtest_routes as r, replay_tracking as t
from backend_nautilus.api import replay_input_evidence as e, fresh_run_artifacts as f
from backend.generator import run_recovery as recovery


def seed(body, status):
    rid = "naut_" + body.expected_binding["dispatch_id"]
    out = r._RESULTS_DIR / ("nautilus_" + rid + "_probe")
    out.mkdir()
    (out / "probe.yaml").write_text(body.yaml_content)
    for name, value in (("metrics.json", {}), ("equity.json", []), ("trades.json", [])):
        (out / name).write_text(json.dumps(value))
    t.create(r._tracking_root(), rid, {"synthetic": True}, out, "probe")
    if status != "interrupted":
        t.finish(r._tracking_root(), rid, status)
    return rid


@pytest.mark.parametrize("status", ["error", "cancelled", "interrupted"])
def test_stale_fresh_tracking_replaced_and_preserved(launches, monkeypatch, tmp_path, status):
    _, spawn = launches
    monkeypatch.setattr(e, "inspect_inputs", lambda *a: {})
    body = fresh_body("a")
    rid = seed(body, status)
    before = hashes(r._tracking_root() / rid)
    result = asyncio.run(r.run_backtest(body, Response()))
    assert result["run_id"] == rid
    assert spawn.call_count == 1
    archives = list(r._tracking_root().glob(".superseded-*"))
    assert len(archives) == 1
    assert hashes(archives[0]) == before


@pytest.mark.parametrize("status", ["done", "corrupt"])
def test_rejected_fresh_tracking_preserves_state(launches, monkeypatch, tmp_path, status):
    _, spawn = launches
    monkeypatch.setattr(e, "inspect_inputs", lambda *a: {})
    body = fresh_body("b")
    rid = seed(body, "done")
    if status == "corrupt":
        (r._tracking_root() / rid / "terminal.json").write_text("[]")
    before = hashes(tmp_path)
    with pytest.raises(HTTPException) as err:
        asyncio.run(r.run_backtest(body, Response()))
    assert err.value.status_code == 409
    print("REJECT", status, err.value.detail)
    assert hashes(tmp_path) == before
    spawn.assert_not_called()
    assert not list(r._tracking_root().glob(".superseded-*"))
    assert rid in err.value.detail


@pytest.mark.parametrize("completed", [False, True])
def test_restart_reuses_bound_fresh_artifacts(launches, monkeypatch, tmp_path, completed):
    _, spawn = launches
    body = fresh_body("c")
    rid = "naut_" + body.expected_binding["dispatch_id"]
    directory = f.prepare_fresh_artifacts(result_root=tmp_path / "fresh-artifacts", nautilus_run_id=rid,
        expected_binding=body.expected_binding, yaml_content=body.yaml_content,
        argv=["synthetic"], process_identity={"pid": 123, "started_at_ns": 1})
    if completed:
        f.finalize_fresh_artifacts(directory, status="done", metrics={}, fidelity_gate={},
            process_identity={"pid": 123, "started_at_ns": 1})
    original = f.recover_fresh_dispatch
    monkeypatch.setattr(f, "recover_fresh_dispatch", lambda root, rid, binding, **kw:
        original(root, rid, binding, pid_is_alive=lambda pid: not completed))
    before = hashes(tmp_path)
    result = asyncio.run(r.run_backtest(body, Response()))
    assert result == {"run_id": rid, "status": "running", "recovered": True,
                      "fresh_artifact_dir": str(directory)}
    assert hashes(tmp_path) == before
    spawn.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="Windows process API")
@pytest.mark.parametrize("outcome", ["denied", "invalid", "completion"])
def test_active_launcher_probes_manifest_child(launches, monkeypatch, tmp_path, outcome):
    _, spawn = launches
    body = fresh_body("9")
    rid = "naut_" + body.expected_binding["dispatch_id"]
    child_pid = 123456
    directory = f.prepare_fresh_artifacts(
        result_root=tmp_path / "fresh-artifacts", nautilus_run_id=rid,
        expected_binding=body.expected_binding, yaml_content=body.yaml_content,
        argv=["synthetic"], process_identity={"pid": child_pid, "started_at_ns": 1},
    )
    if outcome == "completion":
        f.finalize_fresh_artifacts(directory, status="done", metrics={}, fidelity_gate={},
                                   process_identity={"pid": child_pid, "started_at_ns": 1})
    active = MagicMock()
    active.proc.pid = child_pid + 1
    active.to_status_dict.return_value = {"run_id": rid, "status": "running"}
    r._RUNS[rid] = active
    opened = []
    def open_process(pid):
        opened.append(pid)
        return None, 87 if outcome == "invalid" else 5
    monkeypatch.setattr(f, "_open_windows_process", open_process)
    before = hashes(tmp_path)
    if outcome == "invalid":
        with pytest.raises(HTTPException) as error:
            asyncio.run(r.run_backtest(body, Response()))
        assert error.value.status_code == 409
        assert error.value.detail == "Fresh dispatch process is no longer active and has no completion artifact"
    else:
        assert asyncio.run(r.run_backtest(body, Response())) == {
            "run_id": rid, "status": "running", "fresh_artifact_dir": str(directory),
        }
    assert opened == ([] if outcome == "completion" else [child_pid])
    assert hashes(tmp_path) == before
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_cancelling_scan_does_not_block_loop(launches, monkeypatch):
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    def scan(_):
        entered.set()
        assert release.wait(3)
        return None
    monkeypatch.setattr(r, "_find_associated_replay", scan)
    body = r.RunBody(yaml_content="name: probe", date_from="2026-01-01", date_to="2026-01-02",
        generator_association={"strategy_id": 1, "generator_run_id": "gen"})
    task = asyncio.create_task(r.run_backtest(body, Response()))
    assert await asyncio.to_thread(entered.wait, 2)
    timer = threading.Timer(.4, release.set)
    timer.start()
    task.cancel()
    await asyncio.sleep(.04)
    responsive = not release.is_set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.to_thread(timer.join)
    await asyncio.sleep(.02)
    print("CANCEL_HEARTBEAT", responsive, "GHOSTS", len(r._RUNS))
    spawn.assert_not_called()
    assert responsive, "cancellation blocked the event loop on the scan lock"


def test_archived_tracking_payload_not_read_or_pruned(launches, monkeypatch):
    _, spawn = launches
    monkeypatch.setattr(e, "inspect_inputs", lambda *a: {})
    body = fresh_body("d")
    seed(body, "error")
    asyncio.run(r.run_backtest(body, Response()))
    r._RUNS.clear()
    archives = list(r._tracking_root().glob(".superseded-*"))
    before = hashes(archives[0])
    reads = []
    original = t._read
    def read(path):
        reads.append(path)
        return original(path)
    monkeypatch.setattr(t, "_read", read)
    assert r._find_associated_replay({"unrelated": True}) is None
    r._prune_tracking_records(now=10**12)
    assert hashes(archives[0]) == before
    assert not any(".superseded-" in str(path) for path in reads)



@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["completed", "stopped", "error", "failed", "interrupted", None, "in_progress"])
async def test_unknown_probe_terminal_reread(status, monkeypatch):
    row = {"run_id": "r", "status": "in_progress", "worker_nonce": "a" * 32, "worker_handshake": True}
    storage = MagicMock()
    storage._db._path = "synthetic.db"
    storage.get_recoverable_classic_runs = AsyncMock(return_value=[row])
    storage.get_run_detail = AsyncMock(return_value=None if status is None else {**row, "status": status})
    storage.mark_worker_interrupted = AsyncMock()
    storage.clear_terminal_worker_lease = AsyncMock()
    monkeypatch.setattr(recovery, "probe_worker", lambda *a: "unknown")
    result = await recovery.reconcile_classic(storage)
    assert result == ([("r", "unknown")] if status == "in_progress" else [])
    storage.mark_worker_interrupted.assert_not_called()
    storage.clear_terminal_worker_lease.assert_not_called()


@pytest.mark.asyncio
async def test_delete_releases_already_waiting_joiner(launches, monkeypatch, tmp_path):
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    joining = asyncio.Event()
    original_sleep = asyncio.sleep
    async def sleep(delay):
        joining.set()
        await original_sleep(0)
    def inspect(*a):
        entered.set()
        assert release.wait(3)
        return {}
    monkeypatch.setattr(e, "inspect_inputs", inspect)
    winner = asyncio.create_task(r.run_backtest(fresh_body("e"), Response()))
    assert await asyncio.to_thread(entered.wait, 2)
    monkeypatch.setattr(r.asyncio, "sleep", sleep)
    joined = asyncio.create_task(r.run_backtest(fresh_body("e"), Response()))
    await asyncio.wait_for(joining.wait(), 1)
    rid = "naut_dispatch_" + "e" * 32
    before = hashes(tmp_path)
    assert await r.delete_run(rid) == {"deleted": rid}
    try:
        with pytest.raises(HTTPException) as err:
            await asyncio.wait_for(joined, 1)
        assert err.value.status_code == 409
        assert err.value.detail == "Fresh dispatch still preparing; retry"
        assert not release.is_set()
    finally:
        release.set()
        with pytest.raises(HTTPException) as aborted:
            await winner
        assert aborted.value.status_code == 409
        assert aborted.value.detail == "Replay launch cancelled before start"
    assert hashes(tmp_path) == before
    spawn.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("associated", [False, True])
async def test_sixteen_identical_launches_spawn_once(launches, monkeypatch, associated):
    _, spawn = launches
    monkeypatch.setattr(e, "inspect_inputs", lambda *a: {})
    body = fresh_body("f")
    if associated:
        body = r.RunBody(yaml_content="name: probe", date_from="2026-01-01", date_to="2026-01-02",
            generator_association={"strategy_id": 1, "generator_run_id": "gen"})
    result = await asyncio.gather(*(r.run_backtest(body, Response()) for _ in range(16)))
    assert len({item["run_id"] for item in result}) == 1
    assert spawn.call_count == 1


@pytest.mark.asyncio
async def test_binding_conflict_during_inspection_is_read_only(launches, monkeypatch, tmp_path):
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    def inspect(*a):
        entered.set()
        assert release.wait(3)
        return {}
    monkeypatch.setattr(e, "inspect_inputs", inspect)
    body = fresh_body("0")
    task = asyncio.create_task(r.run_backtest(body, Response()))
    assert await asyncio.to_thread(entered.wait, 2)
    before = hashes(tmp_path)
    other = body.model_copy(deep=True)
    other.capital = 501
    other.expected_binding["economics"]["capital_e8"] = 50100000000
    try:
        with pytest.raises(HTTPException) as err:
            await r.run_backtest(other, Response())
        assert err.value.status_code == 409
        assert err.value.detail == "Fresh dispatch identity conflict"
        assert hashes(tmp_path) == before
        spawn.assert_not_called()
    finally:
        release.set()
        await task
    assert spawn.call_count == 1
