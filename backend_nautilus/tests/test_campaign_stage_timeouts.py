import json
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
