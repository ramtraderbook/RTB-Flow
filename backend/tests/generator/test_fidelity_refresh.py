"""On-demand gate evidence: isolated output, single flight, fail closed."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.generator import fidelity_refresh as fr


@pytest.fixture
def target(tmp_path, monkeypatch):
    path = tmp_path / 'fidelity.json'
    monkeypatch.setenv('RTB_FIDELITY_GATES_SUMMARY', str(path))
    return path


def checker(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {'gate_status': 'untested'}


def test_current_evidence_never_runs_tests(target):
    target.write_text('{"gate_status":"passed"}')
    with patch.object(fr, 'check_evidence', checker), patch.object(fr, 'run_suite') as run:
        assert fr.refresh()['status'] == 'ready'
        run.assert_not_called()


def test_missing_evidence_refreshes_then_publishes(target):
    def run(candidate):
        assert candidate != target and not target.exists()
        candidate.write_text('{"gate_status":"passed"}')
        return 0
    with patch.object(fr, 'check_evidence', checker), patch.object(fr, 'run_suite', run):
        assert fr.refresh()['status'] == 'ready'
        assert checker(target)['gate_status'] == 'passed'
        assert fr.status()['status'] == 'ready'


@pytest.mark.parametrize('code,evidence', [(1, 'passed'), (0, 'failed'), (0, 'untested')])
def test_failed_refresh_never_overwrites_previous_evidence(target, code, evidence):
    original = b'{"gate_status":"untested","old":true}'
    target.write_bytes(original)
    def run(candidate):
        candidate.write_text(json.dumps({'gate_status': evidence}))
        return code
    with patch.object(fr, 'check_evidence', checker), patch.object(fr, 'run_suite', run):
        assert fr.refresh()['status'] == 'failed'
        assert target.read_bytes() == original
        assert fr.status()['status'] == 'failed'


def test_concurrent_refresh_joins_without_running_again(target):
    with patch.object(fr, 'check_evidence', checker), patch.object(fr, 'run_suite') as run:
        with fr.reclaim_lock(str(fr.paths()[1] / 'refresh.lock')) as held:
            assert held
            assert fr.refresh()['status'] == 'running'
            assert fr.status()['status'] == 'running'
        run.assert_not_called()


def test_interrupted_worker_does_not_blindly_restart(target):
    with patch.object(fr, 'check_evidence', checker), patch.object(fr, 'run_suite') as run:
        fr.write_state({'status': 'running'})
        assert fr.status()['status'] == 'interrupted'
        assert fr.refresh()['status'] == 'interrupted'
        run.assert_not_called()


def test_delayed_duplicate_cannot_retry_a_finished_failure(target):
    with patch.object(fr, 'check_evidence', checker), patch.object(fr, 'run_suite', return_value=1) as run:
        generation = fr.status()['generation']
        assert fr.refresh(generation)['status'] == 'failed'
        assert fr.refresh(generation)['status'] == 'failed'
        assert run.call_count == 1


@pytest.mark.parametrize('age,expected', [(0, 'ready'), (9, 'needed')])
def test_cli_checks_native_freshness_in_selected_python(target, age, expected):
    target.write_text(json.dumps({'gate_status': 'passed', 'nautilus_trader_available': True,
        'python_executable': sys.executable, 'generated_at_utc': (datetime.now(timezone.utc) - timedelta(days=age)).isoformat()}))
    result = subprocess.run([sys.executable, '-m', 'backend.generator.fidelity_refresh', '--status'],
        capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['status'] == expected
    assert result.stderr == ''


def test_two_processes_run_one_suite(target):
    code = '''
import json, time
from backend.generator import fidelity_refresh as f
f.check_evidence = lambda p: json.loads(p.read_text()) if p.exists() else {'gate_status':'untested'}
def suite(candidate):
    with (candidate.parent/'count').open('a') as out: out.write('run\\n')
    time.sleep(0.2)
    candidate.write_text('{"gate_status":"passed"}')
    return 0
f.run_suite = suite
print(json.dumps(f.refresh('initial')))
'''
    children = [subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    for child in children:
        out, err = child.communicate(timeout=10)
        assert child.returncode == 0, err
        assert json.loads(out)['status'] in {'ready', 'running'}
    assert (fr.paths()[1] / 'count').read_text() == 'run\n'


def test_suite_uses_same_isolated_summary_in_flag_and_environment(target):
    candidate = target.with_name('candidate.json')
    with patch.object(fr.subprocess, 'run') as run:
        run.return_value.returncode = 0
        fr.run_suite(candidate)
        args, kwargs = run.call_args
        assert args[0][-2:] == ['--summary', str(candidate)]
        assert kwargs['env']['RTB_FIDELITY_GATES_SUMMARY'] == str(candidate)
        assert '--include-testnet-smoke' not in args[0]
        assert args[0][0] == fr.sys.executable
