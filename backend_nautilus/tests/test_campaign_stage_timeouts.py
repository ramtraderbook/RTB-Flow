import asyncio
import json
from types import SimpleNamespace
import subprocess
import sys
from pathlib import Path

import pytest

from backend_nautilus.approval.library_execution import compute_stage_budgets


def test_budgets_undeclared_and_declared():
    assert compute_stage_budgets(10, '{}') == (10, 10)
    params = {'oat': {'parameters': {'x': {'n_steps': 2}, 'y': {'n_steps': 1}}},
              'optimization': {'parameters': {'x': {'n_steps': 2}, 'y': {'n_steps': 1}}, 'shortlist_k': 3}}
    assert compute_stage_budgets(10, json.dumps(params)) == (70, 60)
    assert compute_stage_budgets(10, json.dumps(params), 12, 13) == (12, 13)
    assert compute_stage_budgets(10, '{}', 12, 13) == (10, 10)


@pytest.mark.parametrize('flag', ['--sensitivity-timeout-s', '--optimization-timeout-s'])
@pytest.mark.parametrize('value', ['0', '-1', 'nan', 'inf'])
def test_cli_rejects_nonpositive_or_nonfinite_timeout(flag, value):
    script = Path(__file__).resolve().parents[2] / 'scripts' / 'run_campaign.py'
    args = [sys.executable, '-B', str(script), 'run']
    for option in ('db', 'config-id', 'campaign-id', 'candidate-id', 'staging-root',
                   'examples', 'smoke-from', 'smoke-to', 'actor', 'run-timeout-s',
                   'cleanup-timeout-s', 'max-steps'):
        args += ['--' + option, '1']
    result = subprocess.run(args + [flag, value], capture_output=True, text=True)
    assert result.returncode == 2
    assert 'must be a finite number > 0' in result.stderr


@pytest.mark.parametrize('declared,overrides,expected', [
    (True, {}, (50, 60)),
    (False, {}, (10, 10)),
    (True, {'sensitivity_timeout_s': 17, 'optimization_timeout_s': 23}, (17, 23)),
])
def test_execute_library_wires_stage_budgets(monkeypatch, tmp_path, declared, overrides, expected):
    from backend_nautilus.approval import library_execution as execution
    from backend_nautilus.campaign.states import CampaignState
    from backend_nautilus.campaign.contracts import Verdict

    params = {'oat': {'parameters': {'x': {'n_steps': 2}}},
              'optimization': {'parameters': {'x': {'n_steps': 2}}, 'shortlist_k': 4}} if declared else {}
    row = {'campaign_id': 'campaign', 'yaml_sha256': None, 'state': 'IDEA',
           'params_json': json.dumps(params)}
    seen = {'runners': [], 'claims': [], 'stages': []}
    db = tmp_path / 'db'
    db.touch()

    class Store:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get_candidate_full(self, _): return row.copy()
        def get_candidate(self, _): return row.copy()
        def get_strategy_version(self, _): return {'strategy_id': 'strategy', 'yaml_bytes': b'yaml'}
        def assert_window_is_in_sample(self, **kwargs): pass

    class Factory:
        def __init__(self, *, run_timeout_s, cleanup_timeout_s):
            self.run_timeout_s = run_timeout_s

    class Runner:
        def __init__(self, *, run_timeout_s, cleanup_timeout_s): self.budget = run_timeout_s
        def __call__(self, *args, **kwargs): seen['runners'].append(self.budget)

    class Jobs:
        def __init__(self, **kwargs):
            self.process_factory = kwargs['process_factory']
            self.jobs = {}

    class Runs:
        def __init__(self, *args): pass
        def claim(self, *args, **kwargs):
            seen['claims'].append((args[2], args[7], kwargs['expected_state']))
            return SimpleNamespace(acquired=True, run={'run_id': 'run'})
        def complete(self, *args): pass
        def fail(self, *args): pass

    class Driver:
        def __init__(self, store, **kwargs): self.options = kwargs
        async def resume(self, **kwargs):
            state = row['state']
            seen['stages'].append((state, self.options['job_manager'].process_factory.run_timeout_s,
                                   self.options['stage_deadline_ms']))
            next_state = {'WFO_PASSED': 'SENSITIVITY_PASSED',
                          'SENSITIVITY_PASSED': 'LATENCY_PASSED',
                          'LATENCY_PASSED': 'OOS_PASSED'}
            row['state'] = next_state[state]
            return SimpleNamespace(verdict=Verdict.PASS)

    def checkpoint(**kwargs):
        kwargs['runner'](['fake'])
        _, release = kwargs['claim_run']('digest')
        release(True)
        return None

    def advance(*args, **kwargs):
        row['state'] = 'WFO_PASSED'
        return {'status': 'ADVANCED'}

    for name, value in {
        'CampaignStore': Store, 'BoundedJobProcessFactory': Factory,
        'BoundedSubprocessRunner': Runner, 'JobManager': Jobs,
        'StageRunStore': Runs, 'CampaignDriver': Driver,
        'get_config_candidate_link': lambda *a: {'campaign_id': 'campaign'},
        'get_strategy_config': lambda *a: {'version_id': 'version'},
        'validate_strategy_version': lambda *a: None,
        'load_semantic_inputs': lambda *a, **k: SimpleNamespace(examples_file='examples'),
        'validate_staging_input': lambda *a: None,
        'staged_strategy_name': lambda *a: 'staged',
        'stage_validated_yaml': lambda *a: 'staged',
        'read_verified_staged_yaml': lambda *a: None,
        'run_preflight': lambda *a, **k: {'ok': True},
        'advance_library_step': advance,
    }.items():
        monkeypatch.setattr(execution, name, value)
    monkeypatch.setattr(execution.optimization_checkpoint, 'run_checkpoint', checkpoint)
    result = asyncio.run(execution.execute_library(
        db_path=db, config_id='config', campaign_id='campaign', candidate_id='candidate',
        staging_root=tmp_path, results_root=tmp_path, examples_path=tmp_path / 'examples',
        smoke_from='2026-01-01', smoke_to='2026-01-02', run_timeout_s=10,
        cleanup_timeout_s=2, max_steps=4, now_ms=lambda: 1000, actor='tester',
        clock=lambda: 1000, **overrides))
    sensitivity, optimization = expected
    assert seen['runners'] == [optimization]
    assert seen['claims'] == [('optimization', 1000 + (optimization + 2) * 1000, 'IDEA')]
    assert seen['stages'] == [
        ('WFO_PASSED', sensitivity, 1000 + (sensitivity + 2) * 1000),
        ('SENSITIVITY_PASSED', 10, 13000), ('LATENCY_PASSED', 10, 13000)]
    assert result['status'] == 'STEP_LIMIT'


def test_cli_forwards_timeout_overrides(monkeypatch, tmp_path, capsys):
    from scripts import run_campaign
    from backend_nautilus.approval import library_execution
    received = {}

    async def execute(**kwargs):
        received.update(kwargs)
        return {'status': 'STEP_LIMIT'}

    monkeypatch.setattr(library_execution, 'execute_library', execute)
    args = ['run']
    for option, value in {'db': 'db', 'config-id': 'config', 'campaign-id': 'campaign',
                          'candidate-id': 'candidate', 'staging-root': str(tmp_path),
                          'examples': 'examples', 'smoke-from': '2026-01-01',
                          'smoke-to': '2026-01-02', 'actor': 'tester',
                          'run-timeout-s': '10', 'cleanup-timeout-s': '2',
                          'max-steps': '1', 'sensitivity-timeout-s': '17',
                          'optimization-timeout-s': '23'}.items():
        args += ['--' + option, value]
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', *args])
    run_campaign.main()
    assert received['sensitivity_timeout_s'] == 17
    assert received['optimization_timeout_s'] == 23
