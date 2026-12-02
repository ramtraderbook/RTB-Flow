"""Campaign WFO worker limit is operational only, with no real subprocesses."""
import asyncio
import sys

import pytest

from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.tests.test_campaign_wfo_timeout_flags import _spawn


def test_recovered_wfo_with_workers_completes_and_releases_claim(tmp_path):
    from backend_nautilus.campaign.process_identity import ProcessIdentity
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.tests.test_campaign_driver import (
        _FakeJobManager, _make_driver, _make_store, _seed_campaign,
        _seed_candidate_at, _seed_dual_replay_proof, _write_wfo, _NOW_MS,
    )
    class Probe:
        dead = False
        def current_identity(self):
            return 10, ProcessIdentity(True, 1.0)
        def identity(self, pid):
            return ProcessIdentity(not self.dead, None if self.dead else 1.0)
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    _seed_dual_replay_proof(store, tmp_path)
    probe = Probe()
    runs = StageRunStore(db, lambda: 100, probe)
    output = tmp_path / 'wfo.json'
    _write_wfo(output)
    def produce(model):
        def output_wfo():
            path = tmp_path / (model + '.json')
            _write_wfo(path, folds=[{'is_window': ['2026-01-01', '2026-01-01'],
                                     'oos_window': ['2026-04-30', '2026-04-30'],
                                     'is_metrics': {'exit_model': model},
                                     'oos_metrics': {'exit_model': model}}])
            return str(path), 'done', None
        return output_wfo
    jobs = _FakeJobManager([produce('native_bracket'), produce('bar_close_heuristic')])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    driver._stage_runs = runs
    original = driver._evaluate_stage
    async def crash(gate_id, ctx, inputs, interval):
        runs.mark_spawned(driver._active_run['run_id'], driver._owner_id, 11, 1.0)
        runs.set_output(driver._active_run['run_id'], driver._owner_id, str(output))
        raise asyncio.CancelledError()
    driver._evaluate_stage = crash
    inputs = StageInputs(wfo_workers=2)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=inputs))
    probe.dead = True
    driver._evaluate_stage = original
    result = asyncio.run(driver.resume(now_ms=_NOW_MS, stage_inputs=inputs))
    assert result.verdict.value == 'PASS'
    # This is pre-dual output: its original claim cannot prove both models.
    wfo_runs = [run for run in runs.list_runs() if run['stage'] == 'wfo']
    assert [run['status'] for run in wfo_runs] == ['ABANDONED', 'COMPLETE']
    assert driver._active_run is None
    assert len(jobs.spawn_calls) == 2
    assert all(call['cmd_args'][-2:] == ['--workers', '2'] or
               call['cmd_args'][-3:-1] == ['--workers', '2'] for call in jobs.spawn_calls)
    assert '--legacy-bar-exits' not in jobs.spawn_calls[0]['cmd_args']
    assert '--legacy-bar-exits' in jobs.spawn_calls[1]['cmd_args']


def test_default_argv_and_identity_are_unchanged(tmp_path):
    assert _spawn(tmp_path) == ['--strategy', 'momentum_long', '--strategies-dir',
                                str(tmp_path / 'strategies'), '--from', '2026-01-01',
                                '--to', '2026-01-31']
    from backend_nautilus.campaign.driver import _STAGE_INPUT_FIELDS
    assert 'wfo_workers' not in _STAGE_INPUT_FIELDS['wfo']
    assert StageInputs().wfo_workers is None


def test_direct_stage_inputs_refuse_worker_limit_with_existing_evidence():
    with pytest.raises(ValueError, match='wfo_json_path cannot be combined with wfo_workers'):
        StageInputs(wfo_json_path='existing.json', wfo_workers=2)
    assert StageInputs(wfo_json_path='existing.json').wfo_workers is None


def test_previous_positional_constructor_binds_evidence_fields():
    from dataclasses import fields
    names = [f.name for f in fields(StageInputs) if f.name != 'wfo_workers']
    values = [None] * len(names)
    values[names.index('accept_scenarios_caution')] = True
    values[names.index('candidate_evidence_path')] = 'candidate.json'
    values[names.index('paper_replay_results_dir')] = 'replay'
    result = StageInputs(*values)
    assert result.accept_scenarios_caution is True
    assert result.candidate_evidence_path == 'candidate.json'
    assert result.paper_replay_results_dir == 'replay'
    assert result.wfo_workers is None


def test_existing_wfo_evidence_with_workers_refused(monkeypatch, capsys):
    from scripts import run_campaign
    monkeypatch.setattr(run_campaign, 'run_candidate', lambda args: pytest.fail('execution reached'))
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'run', '--db', 'x', '--config-id', 'x',
        '--campaign-id', 'x', '--candidate-id', 'x', '--staging-root', 'x', '--examples', 'x',
        '--smoke-from', 'x', '--smoke-to', 'x', '--actor', 'x', '--run-timeout-s', '1',
        '--cleanup-timeout-s', '1', '--max-steps', '1', '--wfo-json-path', 'wfo.json', '--wfo-workers', '1'])
    with pytest.raises(SystemExit) as exc:
        run_campaign.main()
    assert exc.value.code == 2
    assert '--wfo-json-path' in capsys.readouterr().err


@pytest.mark.parametrize('which', ['wfo', 'campaign'])
def test_malformed_usage_matches_help_usage(monkeypatch, capsys, which):
    """Error usage stays consistent with --help (existing project CLI contract)."""
    from scripts import run_campaign, run_wfo_nautilus
    def invoke(extra):
        with pytest.raises(SystemExit) as exc:
            if which == 'wfo':
                run_wfo_nautilus._parse_args(extra)
            else:
                monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'run', *extra])
                run_campaign.main()
        return exc.value.code, capsys.readouterr()
    code, help_out = invoke(['--help'])
    assert code == 0
    usage = help_out.out.split('\n\n', 1)[0]
    code, err = invoke(['--strategy'] if which == 'wfo' else ['--db'])
    assert code == 2
    assert err.err.startswith(usage)
    assert ('--workers' if which == 'wfo' else '--wfo-workers') in usage


def test_workers_forwarded_to_wfo(tmp_path):
    argv = _spawn(tmp_path, workers=3)
    assert argv[-2:] == ['--workers', '3']


@pytest.mark.parametrize('value', [0, -1, 1.5, True, '2'])
def test_stage_inputs_reject_invalid_workers(value):
    with pytest.raises(ValueError, match='wfo_workers must be a positive integer'):
        StageInputs(wfo_workers=value)


def test_wfo_evaluation_forwards_stage_workers(monkeypatch, tmp_path):
    from backend_nautilus.campaign import driver as module
    class Store:
        def get_in_sample_window(self, campaign_id):
            return '2026-01-01', '2026-01-31'
    class Gate:
        def __init__(self, *args, **kwargs):
            pass
        def evaluate(self, ctx, *, wfo_json_path):
            from backend_nautilus.campaign.contracts import GateResult, Verdict
            return GateResult(gate_id='wfo', campaign_id='camp1', candidate_id='cand1',
                              verdict=Verdict.PASS, artifact_path=wfo_json_path,
                              artifact_sha256=None, details={}, produced_at_ms=0)
    instance = object.__new__(module.CampaignDriver)
    instance._store = Store()
    instance._campaign_id = 'camp1'
    received = {}
    from backend_nautilus.tests.test_campaign_driver import _write_wfo
    path = tmp_path / 'wfo.json'
    _write_wfo(path, folds=[{'is_metrics': {'exit_model': 'native_bracket'},
                             'oos_metrics': {'exit_model': 'native_bracket'}}])
    async def spawn(**kwargs):
        received.update(kwargs)
        return str(path), None
    instance._spawn_wfo = spawn
    instance._snapshot_artifact = lambda source: (source, path.read_bytes())
    monkeypatch.setattr(module, 'WfoGate', Gate)
    result = asyncio.run(instance._evaluate_wfo(None, StageInputs(wfo_workers=3), 0))
    assert result.artifact_path == str(path)
    assert received['workers'] == 3


@pytest.mark.parametrize('value', ['0', '-1', '1.5', 'abc'])
def test_cli_rejects_invalid_workers_before_execution(monkeypatch, capsys, value):
    from scripts import run_campaign
    monkeypatch.setattr(run_campaign, 'run_candidate', lambda args: pytest.fail('execution reached'))
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'run', '--db', 'x', '--config-id', 'x',
        '--campaign-id', 'x', '--candidate-id', 'x', '--staging-root', 'x', '--examples', 'x',
        '--smoke-from', 'x', '--smoke-to', 'x', '--actor', 'x', '--run-timeout-s', '1',
        '--cleanup-timeout-s', '1', '--max-steps', '1', '--wfo-workers', value])
    with pytest.raises(SystemExit) as exc:
        run_campaign.main()
    assert exc.value.code == 2
    assert 'error:' in capsys.readouterr().err


def test_cli_forwards_workers_to_stage_inputs(monkeypatch):
    from scripts import run_campaign
    from backend_nautilus.approval import library_execution
    captured = {}
    async def fake_execute(**kwargs):
        captured.update(kwargs)
        return {'status': 'done'}
    monkeypatch.setattr(library_execution, 'execute_library', fake_execute)
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'run', '--db', 'x', '--config-id', 'x',
        '--campaign-id', 'x', '--candidate-id', 'x', '--staging-root', 'x', '--examples', 'x',
        '--smoke-from', 'x', '--smoke-to', 'x', '--actor', 'x', '--run-timeout-s', '1',
        '--cleanup-timeout-s', '1', '--max-steps', '1', '--wfo-workers', '3'])
    assert run_campaign.main() == 0
    assert captured['stage_inputs'].wfo_workers == 3
