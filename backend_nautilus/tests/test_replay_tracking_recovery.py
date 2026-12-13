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
    "leverage": 5, "slippage_pct": 0.01, "fees_pct": 0.055, "maker_fees_pct": 0.02,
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


def test_completed_tracking_returns_verified_artifact_buffers_once(tmp_path, monkeypatch):
    from pathlib import Path

    _, output = create(tmp_path)
    tracking.finish(tmp_path / 'tracking', 'naut_fixture', 'done')
    original = Path.read_bytes
    reads = {}

    def observed(path):
        data = original(path)
        if path.parent == output:
            reads[path.name] = reads.get(path.name, 0) + 1
        return data

    monkeypatch.setattr(Path, 'read_bytes', observed)
    record = tracking.load(tmp_path / 'tracking', 'naut_fixture', materialize=True)
    assert reads == {name: 1 for name in ('metrics.json', 'equity.json', 'trades.json', 'example.yaml')}
    assert json.loads(record['artifact_bytes']['metrics.json']) == {'result_class': 'VALIDATED'}
    assert json.loads(record['artifact_bytes']['equity.json']) == []
    assert json.loads(record['artifact_bytes']['trades.json']) == []
    assert record['artifact_bytes']['example.yaml'].replace(b'\r\n', b'\n') == b'name: example\n'
    assert tracking.load(tmp_path / 'tracking', 'naut_fixture')['artifact_bytes'] == {}


def test_replay_evidence_uses_only_verified_buffers(tmp_path, monkeypatch):
    from pathlib import Path

    context, output = create(tmp_path)
    tracking.finish(tmp_path / 'tracking', 'naut_fixture', 'done')
    monkeypatch.setattr(routes, '_REPLAY_TRACKING_DIR', tmp_path / 'tracking')
    monkeypatch.setattr(routes, '_RUNS', {})
    original = Path.read_bytes
    reads = {}

    def observed(path):
        data = original(path)
        if path.parent == output:
            reads[path.name] = reads.get(path.name, 0) + 1
        return data

    monkeypatch.setattr(Path, 'read_bytes', observed)
    evidence = routes.get_run_replay_evidence('naut_fixture')
    assert evidence == {'run_id': 'naut_fixture', 'strategy': 'example', 'artifact_key': 'example',
                        'status': 'done', 'context': context, 'result_class': 'VALIDATED',
                        'metrics': {'result_class': 'VALIDATED'}, 'equity_curve': [], 'trades': []}
    assert reads == {name: 1 for name in ('metrics.json', 'equity.json', 'trades.json', 'example.yaml')}


@pytest.mark.parametrize('complete_preroll', [False, True])
def test_milestone_launch_records_input_observation(tmp_path, monkeypatch, complete_preroll):
    from datetime import date, timedelta
    from backend.generator import milestone_runtime
    from backend_nautilus.api.fresh_run_artifacts import canonical_fresh_economics
    import pyarrow as pa
    import pyarrow.parquet as pq
    oi = tmp_path / 'data' / 'btcusdt' / 'oi_history'
    oi.mkdir(parents=True)
    for offset in range(15 if complete_preroll else 1):
        day = date(2026, 1, 1) - timedelta(days=offset)
        stamp = 1767225600000 - offset * 86400000
        pq.write_table(pa.table({'timestamp': [stamp], 'sum_open_interest': [1.0]}), oi / f'{day}.parquet')
    monkeypatch.setattr(routes, '_DATA_DIR', tmp_path / 'data')
    monkeypatch.setattr(routes, '_RESULTS_DIR', tmp_path)
    monkeypatch.setattr(routes, '_REPLAY_TRACKING_DIR', tmp_path / 'tracking')
    monkeypatch.setattr(routes, '_LOGS_DIR', tmp_path / 'logs')
    monkeypatch.setattr(routes, '_RUNS', {})
    monkeypatch.setattr(routes, '_check_data_available', lambda *_: ['2026-01-01'])
    monkeypatch.setattr(routes, '_validate_yaml_content_static', lambda _: {'valid': True, 'strategy_name': 'example'})
    monkeypatch.setattr(routes.subprocess, 'Popen', lambda *a, **kw: type('Proc', (), {'pid': 123})())
    monkeypatch.setattr(routes, '_start_process_watcher', lambda *a, **kw: None)
    binding = {'date_from': '2026-01-01', 'date_to': '2026-01-02', 'window_semantics': 'exclusive_end',
        'economics': canonical_fresh_economics(capital=500, leverage=5, slippage_pct=0.01, fees_pct=0.055, maker_fees_pct=0.02),
        'execution_mode': 'nautilus_trade_fill', 'cache_mode': 'none', 'planner_mode': 'strict',
        'dispatch_id': 'dispatch_' + 'a' * 32}
    launched = asyncio.run(milestone_runtime.launch_fresh(binding, 'name: example\n'))
    run_id = launched['nautilus_run_id']
    status = asyncio.run(routes.get_run_status(run_id, Response()))
    expected_oi = 'verified' if complete_preroll else 'partial'
    assert status['input_availability']['oi']['status'] == expected_oi
    assert status['input_availability']['date_to'] == '2026-01-01'
    routes._RUNS.clear()
    status = asyncio.run(routes.get_run_status(run_id, Response()))
    assert status['input_availability']['oi']['status'] == expected_oi
    assert routes.get_run_validation_state(run_id) is None
    output = tmp_path / json.loads((tmp_path / 'tracking' / run_id / 'launch.json').read_text())['output']
    for filename, data in [('metrics.json', '{"result_class":"VALIDATED"}'), ('equity.json', '[]'), ('trades.json', '[]')]:
        (output / filename).write_text(data)
    tracking.finish(tmp_path / 'tracking', run_id, 'done')
    assert asyncio.run(routes.get_run_status(run_id, Response()))['status'] == 'done'
    assert routes.get_run_validation_state(run_id) is None


def test_dedup_skips_loading_terminal_records(tmp_path, monkeypatch):
    # Records of other identities are never fully loaded; same-identity terminal
    # evidence is validated (fail closed) - see tests/test_verify_terminal_evidence.py.
    root = tmp_path / 'tracking'
    output = tmp_path / 'out'
    output.mkdir()
    for index in range(128):
        run_id = f'naut_done_{index}'
        tracking.create(root, run_id, {**CONTEXT, 'strategy_id': 5000 + index}, output, 'example')
        tracking.finish(root, run_id, 'error')
    monkeypatch.setattr(routes, '_REPLAY_TRACKING_DIR', root)
    monkeypatch.setattr(routes, '_RUNS', {})
    original = tracking.load
    calls = []
    def observed(*args, **kwargs):
        calls.append(args[1])
        return original(*args, **kwargs)
    monkeypatch.setattr(tracking, 'load', observed)
    assert routes._find_associated_replay(CONTEXT) is None
    assert calls == []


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
    assert routes._RUNS[fourth['run_id']].out_dir.name == f"nautilus_{fourth['run_id']}_example"
    assert (routes._RUNS[fourth['run_id']].out_dir / 'example.yaml').is_file()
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


@pytest.mark.asyncio
async def test_inspection_does_not_block_other_requests(tmp_path, monkeypatch):
    import threading
    from backend_nautilus.api import replay_input_evidence
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    class Storage:
        async def get_strategy_by_id(self, _):
            return {'run_id': 'gen-1', 'yaml_content': 'name: example\n'}
        async def get_run_config_dict(self, _):
            return {'date_from': '2026-01-01', 'date_to': '2026-01-02'}
    monkeypatch.setattr(routes, '_get_generator_storage', lambda: Storage())
    monkeypatch.setattr(routes, '_RESULTS_DIR', tmp_path)
    monkeypatch.setattr(routes, '_REPLAY_TRACKING_DIR', tmp_path / 'tracking')
    monkeypatch.setattr(routes, '_DATA_DIR', tmp_path / 'data')
    monkeypatch.setattr(routes, '_LOGS_DIR', tmp_path / 'logs')
    monkeypatch.setattr(routes, '_RUNS', {})
    monkeypatch.setattr(routes, '_validate_yaml_content_static', lambda _: {'valid': True, 'strategy_name': 'example'})
    monkeypatch.setattr(routes, '_check_data_available', lambda *_: ['2026-01-01'])
    monkeypatch.setattr(routes.subprocess, 'Popen', lambda *a, **kw: type('Proc', (), {'pid': 1})())
    monkeypatch.setattr(routes, '_start_process_watcher', lambda *a, **kw: None)
    entered, release = threading.Event(), threading.Event()
    def inspect(*_):
        entered.set()
        release.wait(2)
        return {'oi': {'status': 'unknown'}}
    monkeypatch.setattr(replay_input_evidence, 'inspect_inputs', inspect)
    app = FastAPI()
    app.include_router(routes.router)
    body = {'yaml_content': 'name: example\n', 'date_from': '2026-01-01', 'date_to': '2026-01-02',
            'generator_association': {'strategy_id': 42, 'generator_run_id': 'gen-1'}}
    timer = threading.Timer(1, release.set)
    timer.start()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            task = asyncio.create_task(client.post('/api/nautilus/backtest/run', json=body))
            await asyncio.to_thread(entered.wait, 2)
            response = await client.get('/api/nautilus/backtest/runs')
            assert response.status_code == 200
            assert not release.is_set()
            release.set()
            assert (await task).status_code == 200
    finally:
        release.set()
        timer.cancel()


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


def test_associated_nondefault_economics_survive_restart(launch_harness, tmp_path, monkeypatch):
    _, spawned, _ = launch_harness
    class Storage:
        async def get_strategy_by_id(self, _):
            return {'run_id': 'gen-1', 'yaml_content': 'name: example\n'}
        async def get_run_config_dict(self, _):
            return {'date_from': '2026-01-01', 'date_to': '2026-01-02', 'taker_fee': 0.001, 'maker_fee': 0.0004, 'slippage_pct': 0.03}
    monkeypatch.setattr(routes, '_get_generator_storage', lambda: Storage())
    body = routes.RunBody(yaml_content='name: example\n', date_from='2026-01-01', date_to='2026-01-02', fees_pct=0.1, maker_fees_pct=0.04, slippage_pct=0.03, generator_association={'strategy_id': 42, 'generator_run_id': 'gen-1'})
    result = asyncio.run(routes.run_backtest(body, Response()))
    assert len(spawned) == 1
    routes._RUNS.clear()
    association = asyncio.run(routes.get_replay_association(result['run_id'], 42, 'gen-1'))
    assert {key: association['context'][key] for key in ('fees_pct', 'maker_fees_pct', 'slippage_pct')} == {'fees_pct': 0.1, 'maker_fees_pct': 0.04, 'slippage_pct': 0.03}
    assert association['status'] == 'interrupted'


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


def test_receipt_replace_failure_retry_and_recovery(tmp_path, monkeypatch):
    import os
    create(tmp_path)
    root = tmp_path / 'tracking'
    directory = root / 'naut_fixture'
    replace = os.replace
    def fail(source, target):
        assert source.is_file()
        raise OSError('simulated replace failure')
    monkeypatch.setattr(tracking.os, 'replace', fail)
    with pytest.raises(OSError, match='simulated replace failure'):
        tracking.finish(root, 'naut_fixture', 'done')
    assert not (directory / 'terminal.json').exists()
    assert list(directory.glob('.terminal.*.tmp'))
    monkeypatch.setattr(routes, '_REPLAY_TRACKING_DIR', root)
    monkeypatch.setattr(routes, '_RUNS', {})
    assert asyncio.run(routes.get_run_status('naut_fixture', Response()))['status'] == 'interrupted'
    monkeypatch.setattr(tracking.os, 'replace', replace)
    tracking.finish(root, 'naut_fixture', 'done')
    before = (directory / 'terminal.json').read_bytes()
    tracking.finish(root, 'naut_fixture', 'done')
    assert (directory / 'terminal.json').read_bytes() == before
    with pytest.raises(tracking.TrackingError, match='conflicting terminal receipt'):
        tracking.finish(root, 'naut_fixture', 'error')
    assert (directory / 'terminal.json').read_bytes() == before
    assert asyncio.run(routes.get_run_status('naut_fixture', Response()))['status'] == 'done'


@pytest.mark.parametrize('name', ['a/b', 'a\\b', '..', 'a:b', 'a*b', 'a?b', 'a"b', 'a<b', 'a>b', 'a|b', 'name.', 'name ', 'Señal.v2'])
def test_associated_punctuation_launch_and_restart(tmp_path, monkeypatch, name):
    import yaml
    quoted_name = json.dumps(name, ensure_ascii=False)
    yaml_text = f'''name: {quoted_name}
direction: LONG
required_conditions:
  - module: general
    indicator: vwap_position_5m
    operator: "=="
    value: "above"
    description: Price above VWAP
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
position_size:
  sizing_mode: fixed_usd
  fixed_usd_amount: 100
'''
    class Storage:
        async def get_strategy_by_id(self, _):
            return {'run_id': 'gen-1', 'yaml_content': yaml_text}
        async def get_run_config_dict(self, _):
            return {'date_from': '2026-01-01', 'date_to': '2026-01-02'}
    monkeypatch.setattr(routes, '_get_generator_storage', lambda: Storage())
    monkeypatch.setattr(routes, '_RESULTS_DIR', tmp_path)
    monkeypatch.setattr(routes, '_REPLAY_TRACKING_DIR', tmp_path / 'tracking')
    monkeypatch.setattr(routes, '_DATA_DIR', tmp_path / 'data')
    monkeypatch.setattr(routes, '_LOGS_DIR', tmp_path / 'logs')
    monkeypatch.setattr(routes, '_RUNS', {})
    monkeypatch.setattr(routes, '_check_data_available', lambda *_: ['2026-01-01'])
    spawned = []
    monkeypatch.setattr(routes.subprocess, 'Popen', lambda *a, **kw: spawned.append(1) or type('Proc', (), {'pid': 123})())
    monkeypatch.setattr(routes, '_start_process_watcher', lambda *a, **kw: None)
    body = routes.RunBody(yaml_content=yaml_text, date_from='2026-01-01', date_to='2026-01-02',
        generator_association={'strategy_id': 42, 'generator_run_id': 'gen-1'})
    def launch():
        return asyncio.run(routes.run_backtest(body, Response()))
    first = launch()
    record = tracking.load(tmp_path / 'tracking', first['run_id'])
    assert record['strategy'] == name
    assert record['strategy_key'] == tracking._strategy_key(name)
    output = record['output_path']
    assert output.resolve().is_relative_to(tmp_path.resolve())
    assert (tmp_path / 'tracking' / first['run_id']).resolve().is_relative_to((tmp_path / 'tracking').resolve())
    assert (output / (record['strategy_key'] + '.yaml')).is_file()
    assert (output / (record['strategy_key'] + '.yaml')).resolve().is_relative_to(tmp_path.resolve())
    from backend_nautilus.signals.strategy_loader import load_strategies
    loaded = load_strategies(str(output), strategy_name=record['strategy_key'], strict=True)
    assert name in loaded
    assert launch()['run_id'] == first['run_id']
    assert len(spawned) == 1
    assert asyncio.run(routes.get_run_status(first['run_id'], Response()))['strategy'] == name
    routes._RUNS.clear()
    assert asyncio.run(routes.get_run_status(first['run_id'], Response()))['status'] == 'interrupted'
    with pytest.raises(HTTPException) as blocked:
        launch()
    assert blocked.value.detail['run_id'] == first['run_id']
    assert len(spawned) == 1
    for filename, content in [('metrics.json', '{}'), ('equity.json', '[]'), ('trades.json', '[]')]:
        (output / filename).write_text(content)
    tracking.finish(tmp_path / 'tracking', first['run_id'], 'done')
    result = asyncio.run(routes.get_run_result(first['run_id'], Response()))
    assert result['strategy'] == name
    assert tracking._strategy_key('valid_name-1') == 'valid_name-1'


def test_atomic_receipt_retry_and_partial_temporary(tmp_path, monkeypatch):
    import os
    create(tmp_path)
    root = tmp_path / 'tracking'
    directory = root / 'naut_fixture'
    (directory / '.terminal.partial.tmp').write_text('{')
    assert tracking.load(root, 'naut_fixture')['status'] == 'interrupted'
    replace = os.replace
    seen = []
    def checked(src, dst):
        assert not (directory / 'terminal.json').exists()
        seen.append((src, dst))
        replace(src, dst)
    monkeypatch.setattr(tracking.os, 'replace', checked)
    tracking.finish(root, 'naut_fixture', 'done')
    assert len(seen) == 1
    before = (directory / 'terminal.json').read_bytes()
    tracking.finish(root, 'naut_fixture', 'done')
    assert (directory / 'terminal.json').read_bytes() == before
    assert len(seen) == 1
    with pytest.raises(tracking.TrackingError):
        tracking.finish(root, 'naut_fixture', 'error')
    assert (directory / 'terminal.json').read_bytes() == before


def test_punctuation_strategy_tracking_roundtrip(tmp_path):
    root = tmp_path / 'tracking'
    output = tmp_path / 'out'
    output.mkdir()
    name = 'Señal.v2'
    (output / f'{name}.yaml').write_text('name: Señal.v2\n', encoding='utf-8')
    for file in ('metrics.json', 'equity.json', 'trades.json'):
        (output / file).write_text('{}', encoding='utf-8')
    tracking.create(root, 'naut_punct', CONTEXT, output, name)
    tracking.finish(root, 'naut_punct', 'done')
    record = tracking.load(root, 'naut_punct')
    assert record['strategy'] == name
    assert record['strategy_key'] != name
    assert record['status'] == 'done'


def test_context_mismatch_and_missing_fail_closed(tmp_path):
    context, _ = create(tmp_path)
    root = tmp_path / "tracking"
    with pytest.raises(tracking.TrackingError, match="context mismatch"):
        tracking.load(root, "naut_fixture", expected={**context, "strategy_id": 43})
    assert tracking.load(root, "naut_missing") is None
    with pytest.raises(tracking.TrackingError, match="invalid run id"):
        tracking.load(root, "../escape")


def test_tracking_retention_prunes_only_expired_error_and_cancelled(tmp_path, monkeypatch):
    import os
    import time as _time
    root = tmp_path / 'tracking'
    output = tmp_path / 'out'
    output.mkdir()
    for name in ('metrics.json', 'equity.json', 'trades.json', 'example.yaml'):
        (output / name).write_text('{}')
    now = _time.time()
    old = now - 31 * 86400
    recent = now - 1 * 86400
    plan = {'naut_old_error': ('error', old), 'naut_old_cancelled': ('cancelled', old),
            'naut_old_done': ('done', old), 'naut_recent_error': ('error', recent),
            'naut_interrupted': (None, old)}
    for run_id, (status, mtime) in plan.items():
        tracking.create(root, run_id, CONTEXT, output, 'example')
        if status:
            tracking.finish(root, run_id, status)
            receipt = root / run_id / 'terminal.json'
            os.utime(receipt, (mtime, mtime))
    monkeypatch.setattr(routes, '_REPLAY_TRACKING_DIR', root)
    monkeypatch.setattr(routes, '_last_tracking_prune', 0.0)
    assert routes._prune_tracking_records(now) == 2
    assert sorted(p.name for p in root.iterdir()) == ['naut_interrupted', 'naut_old_done', 'naut_recent_error']
    # Throttled: an immediate second call is a no-op.
    assert routes._prune_tracking_records(now + 1) == 0
