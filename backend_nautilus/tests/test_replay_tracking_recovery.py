"""Synthetic replay tracking evidence; no engine or market data is used."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException, Response

from backend_nautilus.api import backtest_routes as routes
from backend_nautilus.api import replay_tracking as tracking


CONTEXT = {
    "strategy_id": 42, "generator_run_id": "gen-1", "yaml_fingerprint": "a" * 64,
    "date_from": "2026-01-01", "date_to": "2026-01-02", "capital": 500.0,
    "leverage": 5, "slippage_pct": 0.01, "fees_pct": 0.055,
    "execution_mode": "nautilus_trade_fill", "cache_mode": "none",
}


def create(root):
    output = root / "output"
    output.mkdir()
    (output / "metrics.json").write_text(json.dumps({"result_class": "VALIDATED"}))
    (output / "equity.json").write_text("[]")
    (output / "trades.json").write_text("[]")
    (output / "example.yaml").write_text("name: example\n")
    context = {**CONTEXT, "yaml_fingerprint": routes.yaml_identity_fingerprint("name: example\n")}
    tracking.create(root / "tracking", "naut_fixture", context, output, "example")
    return context, output


def test_restart_never_invents_completion_and_never_relaunches(tmp_path, monkeypatch):
    context, output = create(tmp_path)
    monkeypatch.setattr(routes, "_REPLAY_TRACKING_DIR", tmp_path / "tracking")
    monkeypatch.setattr(routes, "_RUNS", {})
    status = asyncio.run(routes.get_run_status("naut_fixture", Response()))
    assert status["status"] == "interrupted"
    assert status["run_id"] == "naut_fixture"
    assert routes.get_run_validation_state("naut_fixture") is None
    assert routes.get_run_replay_evidence("naut_fixture") is None
    assert tracking.load(tmp_path / "tracking", "naut_fixture")["context"] == context
    assert (output / "metrics.json").is_file()


def test_terminal_receipt_recovers_and_tamper_fails_closed(tmp_path, monkeypatch):
    _, output = create(tmp_path)
    tracking.finish(tmp_path / "tracking", "naut_fixture", "done")
    monkeypatch.setattr(routes, "_REPLAY_TRACKING_DIR", tmp_path / "tracking")
    monkeypatch.setattr(routes, "_RUNS", {})
    status = asyncio.run(routes.get_run_status("naut_fixture", Response()))
    assert status["status"] == "done"
    assert routes.get_run_validation_state("naut_fixture")["result_class"] == "VALIDATED"
    assert routes.get_run_validation_state("naut_fixture")["recovered"] is True
    assert routes.get_run_replay_evidence("naut_fixture")["equity_curve"] == []
    (output / "metrics.json").write_text('{"result_class":"VALIDATED","tampered":true}')
    with pytest.raises(HTTPException) as error:
        asyncio.run(routes.get_run_status("naut_fixture", Response()))
    assert error.value.status_code == 409
    assert routes.get_run_validation_state("naut_fixture") is None
    assert routes.get_run_replay_evidence("naut_fixture") is None


def test_association_checks_current_generator_row(tmp_path, monkeypatch):
    context, _ = create(tmp_path)
    monkeypatch.setattr(routes, "_REPLAY_TRACKING_DIR", tmp_path / "tracking")
    class Storage:
        async def get_strategy_by_id(self, strategy_id):
            return {"run_id": "gen-1", "yaml_content": "name: example\n"}
        async def get_run_config_dict(self, run_id):
            return {"date_from": context["date_from"], "date_to": context["date_to"], "initial_capital": 500, "leverage": 5}
    monkeypatch.setattr(routes, "_get_generator_storage", lambda: Storage())
    result = asyncio.run(routes.get_replay_association("naut_fixture", 42, "gen-1"))
    assert result["run_id"] == "naut_fixture"
    with pytest.raises(HTTPException) as error:
        asyncio.run(routes.get_replay_association("naut_fixture", 43, "gen-1"))
    assert error.value.status_code == 409
    assert error.value.detail == "generator association mismatch"


def test_concurrent_associated_launch_deduplicates_until_terminal(tmp_path, monkeypatch):
    import pyarrow as pa
    import pyarrow.parquet as pq
    oi = tmp_path / 'data' / 'btcusdt' / 'oi_history'
    oi.mkdir(parents=True)
    for day, stamp in [('2026-01-01', 1767225600000), ('2026-01-02', 1767312000000)]:
        pq.write_table(pa.table({'timestamp': [stamp], 'sum_open_interest': [1.0]}), oi / f'{day}.parquet')
    class Storage:
        async def get_strategy_by_id(self, strategy_id):
            return {"run_id": "gen-1", "yaml_content": "name: example\n"}
        async def get_run_config_dict(self, run_id):
            return {"date_from": "2026-01-01", "date_to": "2026-01-02", "initial_capital": 500, "leverage": 5}
    monkeypatch.setattr(routes, "_get_generator_storage", lambda: Storage())
    monkeypatch.setattr(routes, "_RESULTS_DIR", tmp_path)
    monkeypatch.setattr(routes, "_REPLAY_TRACKING_DIR", tmp_path / "tracking")
    monkeypatch.setattr(routes, "_DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(routes, "_LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(routes, "_RUNS", {})
    monkeypatch.setattr(routes, "_validate_yaml_content_static", lambda _: {"valid": True, "strategy_name": "example"})
    monkeypatch.setattr(routes, "_check_data_available", lambda *_: ["2026-01-01"])
    spawned = []
    class Proc:
        pid = 123
    def spawn(*args, **kwargs):
        spawned.append(1)
        return Proc()
    monkeypatch.setattr(routes.subprocess, "Popen", spawn)
    watchers = []
    monkeypatch.setattr(routes, "_start_process_watcher", lambda proc, callback, **kwargs: watchers.append(callback))
    body = routes.RunBody(yaml_content="name: example\n", date_from="2026-01-01", date_to="2026-01-02", generator_association={"strategy_id": 42, "generator_run_id": "gen-1"})
    def launch():
        return asyncio.run(routes.run_backtest(body, Response()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: launch(), range(2)))
    assert len(spawned) == 1
    assert first["run_id"] == second["run_id"]
    assert first.get("deduplicated") or second.get("deduplicated")
    routes._RUNS[first["run_id"]].status = "error"
    tracking.finish(tmp_path / "tracking", first["run_id"], "error")
    third = launch()
    assert third["run_id"] != first["run_id"]
    assert len(spawned) == 2
    body.generator_association = None
    fourth = launch()
    assert fourth["run_id"] != third["run_id"]
    assert len(spawned) == 3
    run = routes._RUNS[third['run_id']]
    (run.out_dir / 'metrics.json').write_text('{"result_class":"VALIDATED"}')
    (run.out_dir / 'equity.json').write_text('[]')
    (run.out_dir / 'trades.json').write_text('[]')
    watchers[1](0)
    routes._RUNS.clear()
    recovered = asyncio.run(routes.get_run_status(third['run_id'], Response()))
    assert recovered['status'] == 'done'
    assert recovered['input_availability']['oi']['status'] == 'verified'
    result = asyncio.run(routes.get_run_result(third['run_id'], Response()))
    assert result['input_availability'] == recovered['input_availability']
    assert routes.get_run_replay_evidence(third['run_id'])['equity_curve'] == []
    (run.out_dir / 'metrics.json').write_text('{}')
    with pytest.raises(HTTPException) as error:
        asyncio.run(routes.get_run_status(third['run_id'], Response()))
    assert error.value.status_code == 409
    assert routes.get_run_replay_evidence(third['run_id']) is None


@pytest.fixture
def launch_harness(tmp_path, monkeypatch):
    class Storage:
        async def get_strategy_by_id(self, strategy_id):
            return {"run_id": "gen-1", "yaml_content": "name: example\n"}
        async def get_run_config_dict(self, run_id):
            return {"date_from": "2026-01-01", "date_to": "2026-01-02", "initial_capital": 500, "leverage": 5}
    monkeypatch.setattr(routes, "_get_generator_storage", lambda: Storage())
    monkeypatch.setattr(routes, "_RESULTS_DIR", tmp_path)
    monkeypatch.setattr(routes, "_REPLAY_TRACKING_DIR", tmp_path / "tracking")
    monkeypatch.setattr(routes, "_DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(routes, "_LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(routes, "_RUNS", {})
    monkeypatch.setattr(routes, "_validate_yaml_content_static", lambda _: {"valid": True, "strategy_name": "example"})
    monkeypatch.setattr(routes, "_check_data_available", lambda *_: ["2026-01-01"])
    spawned, watchers = [], []
    class Proc:
        pid = 123
    def spawn(*args, **kwargs):
        spawned.append(1)
        return Proc()
    monkeypatch.setattr(routes.subprocess, "Popen", spawn)
    monkeypatch.setattr(routes, "_start_process_watcher", lambda proc, callback, **kwargs: watchers.append(callback))
    def launch(strategy_id=42, associated=True, supersede=False):
        body = routes.RunBody(yaml_content="name: example\n", date_from="2026-01-01", date_to="2026-01-02", supersede_interrupted=supersede, generator_association={"strategy_id": strategy_id, "generator_run_id": "gen-1"} if associated else None)
        return asyncio.run(routes.run_backtest(body, Response()))
    return launch, spawned, watchers


def test_dedup_skips_unrelated_corruption_but_names_matching_corruption(launch_harness, tmp_path, caplog):
    launch, spawned, _ = launch_harness
    first = launch()
    routes._RUNS.clear()
    path = tmp_path / "tracking" / first["run_id"] / "launch.json"
    record = json.loads(path.read_text())
    record["output"] = "missing"
    path.write_text(json.dumps(record))
    before = path.read_bytes()
    broken = tmp_path / "tracking" / "naut_broken"
    broken.mkdir()
    (broken / "launch.json").write_text("{")
    second = launch(strategy_id=43)
    assert second["run_id"] != first["run_id"]
    assert first["run_id"] in caplog.text
    assert "naut_broken" in caplog.text
    assert path.read_bytes() == before
    before_runs = set(routes._RUNS)
    with pytest.raises(HTTPException) as exc:
        launch()
    assert exc.value.status_code == 409
    assert first["run_id"] in exc.value.detail
    assert path.read_bytes() == before
    assert set(routes._RUNS) == before_runs
    assert len(spawned) == 2


def test_failed_spawn_and_interrupted_records_allow_new_explicit_launch(launch_harness, tmp_path, monkeypatch):
    launch, spawned, _ = launch_harness
    spawn = routes.subprocess.Popen
    def fail(*args, **kwargs):
        raise OSError("spawn failed")
    monkeypatch.setattr(routes.subprocess, "Popen", fail)
    with pytest.raises(HTTPException) as exc:
        launch()
    assert exc.value.status_code == 500
    assert exc.value.detail == "spawn failed"
    failed_id = next(iter(routes._RUNS))
    routes._RUNS.clear()
    assert asyncio.run(routes.get_run_status(failed_id, Response()))["status"] == "error"
    monkeypatch.setattr(routes.subprocess, "Popen", spawn)
    first = launch()
    assert launch()["run_id"] == first["run_id"]
    routes._RUNS.clear()
    before = (tmp_path / "tracking" / first["run_id"] / "launch.json").read_bytes()
    with pytest.raises(HTTPException) as blocked:
        launch()
    assert blocked.value.status_code == 409
    assert blocked.value.detail["code"] == "interrupted_replay_exists"
    assert blocked.value.detail["run_id"] == first["run_id"]
    assert blocked.value.detail["started_at"] > 0
    assert (tmp_path / "tracking" / first["run_id"] / "launch.json").read_bytes() == before
    assert len(spawned) == 1
    second = launch(supersede=True)
    assert second["run_id"] != first["run_id"]
    assert second["supersedes"] == first["run_id"]
    new_record = json.loads((tmp_path / "tracking" / second["run_id"] / "launch.json").read_text())
    assert new_record["supersedes"] == first["run_id"]
    assert asyncio.run(routes.get_run_status(first["run_id"], Response()))["status"] == "interrupted"
    assert launch(associated=False)["run_id"] != second["run_id"]
    assert len(spawned) == 3


def test_watcher_retries_receipt_failure(launch_harness, tmp_path, monkeypatch, caplog):
    launch, _, watchers = launch_harness
    first = launch()
    finish = tracking.finish
    attempts = []
    def flaky(*args):
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("temporary receipt error")
        finish(*args)
    monkeypatch.setattr(tracking, "finish", flaky)
    watchers[0](1)
    assert len(attempts) == 2
    assert first["run_id"] in caplog.text
    routes._RUNS.clear()
    assert asyncio.run(routes.get_run_status(first["run_id"], Response()))["status"] == "error"


def test_context_mismatch_and_missing_fail_closed(tmp_path):
    context, _ = create(tmp_path)
    root = tmp_path / "tracking"
    with pytest.raises(tracking.TrackingError, match="context mismatch"):
        tracking.load(root, "naut_fixture", expected={**context, "strategy_id": 43})
    assert tracking.load(root, "naut_missing") is None
    with pytest.raises(tracking.TrackingError, match="invalid run id"):
        tracking.load(root, "../escape")
