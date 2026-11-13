"""S1/S2/S4: independent synthetic JD contract probes; no real process launches."""
import asyncio
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException, Response
from httpx import ASGITransport, AsyncClient
from backend.api import generator_routes as gen
from backend.generator import worker
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.generator.run_recovery import create_lease
from backend.storage.database import Database
from backend_nautilus.api import backtest_routes as replay, replay_tracking as tracking


def hashes(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file() and not p.name.endswith(("-shm", ".lease"))}


@pytest_asyncio.fixture
async def classic(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "test.db"))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    await storage.save_llm_run(LLMRunConfig(run_id="llm_probe", source="web",
        strategy_brief="flow", indicator_filters={"modules": ["general"]},
        date_from="2026-01-01", date_to="2026-01-02", status="in_progress"))
    monkeypatch.setattr(gen, "_storage", storage)
    monkeypatch.setattr(gen, "_llm_start_lock", asyncio.Lock())
    for key in ("_current_run_id", "_current_process", "_current_task"):
        monkeypatch.setattr(gen, key, None)
    spawn = MagicMock(side_effect=AssertionError("no spawning"))
    monkeypatch.setattr(gen.subprocess, "Popen", spawn)
    app = FastAPI()
    app.include_router(gen.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/generator/") as client:
        yield client, storage, spawn
    await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("handshake", [False, True])
async def test_held_owner_duplicate_and_operator_requests_preserve_bytes(classic, tmp_path, handshake):
    client, storage, spawn = classic
    nonce = "a" * 32
    await storage.record_worker_launch("llm_probe", nonce)
    lease = create_lease(storage._db._path, nonce)
    try:
        if handshake:
            await storage.record_worker_handshake("llm_probe", nonce)
        before = hashes(tmp_path)
        duplicate, resolve, generic, llm = await asyncio.gather(
            worker._run("llm_probe", storage._db._path, str(tmp_path), nonce),
            client.post("llm/runs/llm_probe/resolve-interrupted"),
            client.delete("runs/llm_probe"), client.delete("llm/runs/llm_probe"))
        assert duplicate is None
        assert resolve.status_code == 409
        assert resolve.json() == {"detail": "Live worker lease held; no se puede resolver"}
        for response in (generic, llm):
            assert response.status_code == 409
            assert response.json() == {"detail": "No se puede eliminar el run 'llm_probe': worker activo o desconocido."}
        assert hashes(tmp_path) == before
        spawn.assert_not_called()
    finally:
        lease.close()


@pytest.mark.asyncio
async def test_unknown_resolution_and_terminal_noop(classic, tmp_path):
    client, storage, spawn = classic
    before = hashes(tmp_path)
    response = await client.get("llm/runs/active")
    assert response.status_code == 200
    assert response.json()["worker_liveness"] == "unknown"
    assert hashes(tmp_path) == before
    response = await client.post("llm/runs/llm_probe/resolve-interrupted")
    assert response.status_code == 200
    assert response.json() == {"run_id": "llm_probe", "status": "interrupted"}
    before = hashes(tmp_path)
    response = await client.post("llm/runs/llm_probe/resolve-interrupted")
    assert response.status_code == 200
    assert response.json() == {"run_id": "llm_probe", "status": "interrupted"}
    assert hashes(tmp_path) == before
    response = await client.post("llm/runs/missing/resolve-interrupted")
    assert response.status_code == 404
    assert response.json() == {"detail": "Run LLM 'missing' no encontrado"}
    assert hashes(tmp_path) == before
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_unowned_legacy_rejection_persists_error(classic, tmp_path):
    from backend.generator.engine_policy import LEGACY_ENGINE_RETIRED_MSG
    _, storage, spawn = classic
    await storage._db._conn.execute("UPDATE generator_runs SET config_json=? WHERE run_id=?",
        ('{"use_nautilus":false}', "llm_probe"))
    await storage._db._conn.commit()
    await worker._run("llm_probe", storage._db._path, str(tmp_path))
    row = await storage.get_run_detail("llm_probe")
    assert row["status"] == "error"
    assert row["error_message"] == LEGACY_ENGINE_RETIRED_MSG
    spawn.assert_not_called()


@pytest.fixture
def launches(tmp_path, monkeypatch):
    class Storage:
        async def get_strategy_by_id(self, sid):
            return {"run_id": "gen", "yaml_content": "name: probe"}
        async def get_run_config_dict(self, rid):
            return {"date_from": "2026-01-01", "date_to": "2026-01-02"}
    monkeypatch.setattr(replay, "_get_generator_storage", lambda: Storage())
    for key, value in {"_RESULTS_DIR": tmp_path, "_REPLAY_TRACKING_DIR": tmp_path / "tracking",
            "_DATA_DIR": tmp_path / "data", "_LOGS_DIR": tmp_path / "logs", "_RUNS": {}}.items():
        monkeypatch.setattr(replay, key, value)
    monkeypatch.setattr(replay, "_validate_yaml_content_static", lambda _: {"valid": True, "strategy_name": "probe"})
    monkeypatch.setattr(replay, "_check_data_available", lambda *_: ["2026-01-01"])
    spawn = MagicMock(return_value=MagicMock(pid=11))
    monkeypatch.setattr(replay.subprocess, "Popen", spawn)
    monkeypatch.setattr(replay, "_start_process_watcher", lambda *a, **k: None)
    def launch(supersede=False, sid=1, associated=True):
        payload = dict(yaml_content="name: probe", date_from="2026-01-01", date_to="2026-01-02")
        if associated:
            payload["generator_association"] = {"strategy_id": sid, "generator_run_id": "gen"}
        if supersede:
            payload["supersede_interrupted"] = True
        return asyncio.run(replay.run_backtest(replay.RunBody(**payload), Response()))
    return launch, spawn


def test_interrupted_rejections_then_concurrent_supersession(launches, tmp_path):
    launch, spawn = launches
    old = launch()["run_id"]
    replay._RUNS.clear()
    before = hashes(tmp_path)
    def reject(_):
        with pytest.raises(HTTPException) as error:
            launch()
        assert error.value.status_code == 409
        stamp = json.loads((tmp_path / "tracking" / old / "launch.json").read_text())["started_at"]
        assert error.value.detail == {"code": "interrupted_replay_exists", "run_id": old,
            "started_at": stamp,
            "message": f"Interrupted Replay {old} may still be running; explicit relaunch required"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(reject, range(8)))
    assert hashes(tmp_path) == before
    assert replay._RUNS == {}
    assert spawn.call_count == 1
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: launch(True), range(8)))
    assert len({r["run_id"] for r in results}) == 1
    assert spawn.call_count == 2
    fresh = results[0]["run_id"]
    assert fresh != old
    assert json.loads((tmp_path / "tracking" / fresh / "launch.json").read_text())["supersedes"] == old
    assert asyncio.run(replay.get_run_status(old, Response()))["status"] == "interrupted"


def test_spawn_error_is_terminal_after_restart_and_retryable(launches, tmp_path):
    launch, spawn = launches
    spawn.side_effect = OSError("probe denied spawn")
    with pytest.raises(HTTPException) as error:
        launch()
    assert error.value.status_code == 500
    assert error.value.detail == "probe denied spawn"
    old = next(iter(replay._RUNS))
    replay._RUNS.clear()
    assert tracking.load(tmp_path / "tracking", old)["status"] == "error"
    assert asyncio.run(replay.get_run_status(old, Response()))["status"] == "error"
    before = hashes(tmp_path)
    spawn.side_effect = None
    new = launch()["run_id"]
    assert new != old
    assert all(hashes(tmp_path)[p] == digest for p, digest in before.items())
    assert spawn.call_count == 2


def test_corruption_is_identity_scoped_and_named(launches, tmp_path):
    launch, spawn = launches
    old = launch()["run_id"]
    replay._RUNS.clear()
    path = tmp_path / "tracking" / old / "launch.json"
    record = json.loads(path.read_text())
    record["output"] = "deleted-output"
    path.write_text(json.dumps(record))
    broken = tmp_path / "tracking" / "naut_broken"
    broken.mkdir()
    (broken / "launch.json").write_text("{")
    launch(sid=2)
    before = hashes(tmp_path)
    with pytest.raises(HTTPException) as error:
        launch()
    assert error.value.status_code == 409
    assert error.value.detail == f"Replay deduplication unavailable: record {old}: invalid output directory"
    assert hashes(tmp_path) == before
    assert spawn.call_count == 2


def test_malformed_matching_start_time_is_named_not_server_error(launches, tmp_path):
    launch, spawn = launches
    old = launch()["run_id"]
    replay._RUNS.clear()
    path = tmp_path / "tracking" / old / "launch.json"
    record = json.loads(path.read_text())
    record["started_at"] = "yesterday"
    path.write_text(json.dumps(record))
    other = "naut_other"
    directory = tmp_path / "tracking" / other
    directory.mkdir()
    (directory / "launch.json").write_text(json.dumps({**record, "run_id": other, "started_at": 1.0}))
    before = hashes(tmp_path)
    with pytest.raises(HTTPException) as error:
        launch()
    assert error.value.status_code == 409
    assert old in error.value.detail
    assert hashes(tmp_path) == before
    assert spawn.call_count == 1


@pytest.mark.asyncio
async def test_shared_consumers(classic, launches, tmp_path, monkeypatch):
    client, storage, _ = classic
    await storage._db._conn.execute("UPDATE generator_runs SET status='completed', run_type='combinator' WHERE run_id='llm_probe'")
    await storage._db._conn.commit()
    deleted = await client.delete("runs/llm_probe")
    missing = await client.delete("runs/missing")
    assert deleted.status_code == 200
    assert deleted.json() == {"run_id": "llm_probe", "status": "deleted"}
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Run 'missing' no encontrado"}
    monkeypatch.setattr(replay.time, "time", lambda: 1000.0)
    launch, _ = launches
    # Launch is synchronous; use a thread instead of nesting asyncio.run.
    result = await asyncio.to_thread(lambda: launch(associated=False))
    run = replay._RUNS[result["run_id"]]
    status = await replay.get_run_status(run.run_id, Response())
    for output in (result, status):
        output["run_id"] = "RUN"
        output["out_dir"] = "OUT"
    print("CONTRACT=" + json.dumps({"delete": deleted.json(), "missing": missing.json(),
        "launch": result, "status": status}, sort_keys=True))


@pytest.mark.asyncio
async def test_malformed_start_observation(launches, tmp_path):
    launch, spawn = launches
    old = (await asyncio.to_thread(launch))["run_id"]
    replay._RUNS.clear()
    path = tmp_path / "tracking" / old / "launch.json"
    record = json.loads(path.read_text())
    record["started_at"] = "yesterday"
    path.write_text(json.dumps(record))
    directory = tmp_path / "tracking" / "naut_other"
    directory.mkdir()
    (directory / "launch.json").write_text(json.dumps({**record, "run_id": "naut_other", "started_at": 1.0}))
    before = hashes(tmp_path)
    app = FastAPI()
    app.include_router(replay.router)
    payload = {"yaml_content": "name: probe", "date_from": "2026-01-01", "date_to": "2026-01-02",
               "generator_association": {"strategy_id": 1, "generator_run_id": "gen"}}
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
        response = await client.post("/api/nautilus/backtest/run", json=payload)
    print("MALFORMED=" + json.dumps({"status": response.status_code, "body": response.text}))
    assert hashes(tmp_path) == before
    assert spawn.call_count == 1
