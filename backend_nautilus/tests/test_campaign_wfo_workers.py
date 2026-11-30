"""Campaign WFO worker limit is operational only, with no real subprocesses."""
import asyncio
import sys

import pytest

from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.tests.test_campaign_wfo_timeout_flags import _spawn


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
def test_legacy_malformed_usage_exact(monkeypatch, capsys, which):
    import argparse
    from scripts import run_campaign, run_wfo_nautilus
    original = argparse.ArgumentParser.add_argument
    def invoke():
        with pytest.raises(SystemExit) as exc:
            if which == 'wfo':
                run_wfo_nautilus._parse_args(['--strategy'])
            else:
                monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'run', '--db'])
                run_campaign.main()
        assert exc.value.code == 2
        return capsys.readouterr().err
    def legacy(self, *args, **kwargs):
        if args and args[0] in ('--workers', '--wfo-workers'):
            return None
        return original(self, *args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(argparse.ArgumentParser, 'add_argument', legacy)
        baseline = invoke()
    assert invoke() == baseline


def test_workers_forwarded_to_wfo(tmp_path):
    argv = _spawn(tmp_path, workers=3)
    assert argv[-2:] == ['--workers', '3']


@pytest.mark.parametrize('value', [0, -1, 1.5, True, '2'])
def test_stage_inputs_reject_invalid_workers(value):
    with pytest.raises(ValueError, match='wfo_workers must be a positive integer'):
        StageInputs(wfo_workers=value)


def test_wfo_evaluation_forwards_stage_workers(monkeypatch):
    from backend_nautilus.campaign import driver as module
    class Store:
        def get_in_sample_window(self, campaign_id):
            return '2026-01-01', '2026-01-31'
    class Gate:
        def __init__(self, *args, **kwargs):
            pass
        def evaluate(self, ctx, *, wfo_json_path):
            return wfo_json_path
    instance = object.__new__(module.CampaignDriver)
    instance._store = Store()
    instance._campaign_id = 'camp1'
    received = {}
    async def spawn(**kwargs):
        received.update(kwargs)
        return 'wfo.json', None
    instance._spawn_wfo = spawn
    monkeypatch.setattr(module, 'WfoGate', Gate)
    assert asyncio.run(instance._evaluate_wfo(None, StageInputs(wfo_workers=3), 0)) == 'wfo.json'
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
