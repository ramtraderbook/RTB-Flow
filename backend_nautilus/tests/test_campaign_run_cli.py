"""Public CLI checks: owned fixtures only; never launch productive Replay."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from backend_nautilus.approval import library_execution
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.campaign.gates.analysis_gates import SensitivityThresholds
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_library_execution import inputs
from scripts import run_campaign as cli

SCRIPT = Path(__file__).resolve().parents[2]/'scripts/run_campaign.py'
HELP = Path(__file__).parent/'fixtures/campaign_cli_help'


def invoke(cwd, *args):
    return subprocess.run([sys.executable, '-B', str(SCRIPT), *map(str, args)], cwd=cwd,
        env={**os.environ, 'COLUMNS':'80'}, capture_output=True, text=True, timeout=15)


def command(inputs):
    # Relative paths must bind to the operator cwd, not the replay script cwd.
    return ['run', '--db', 'campaign.db', '--config-id', inputs['config_id'],
        '--campaign-id', 'c', '--candidate-id', 'd', '--staging-root', 'stage',
        '--results-root', 'results', '--examples', 'examples.json',
        '--smoke-from', '2024-01-01', '--smoke-to', '2024-01-01',
        '--run-timeout-s', '2', '--cleanup-timeout-s', '1', '--max-steps', '1',
        '--actor', 'cli-test', '--ts-ms', '0']


def inventory(root):
    return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file() and not p.name.endswith('-shm')}


@pytest.mark.parametrize('outcome', ['AWAITING_APPROVAL', 'AWAITING_OWNER', 'AWAITING_EVIDENCE'])
def test_waiting_exit_is_five(inputs, tmp_path, monkeypatch, capsys, outcome):
    result = {'status': outcome, 'state': 'SEMANTIC_VERIFIED'}
    monkeypatch.setattr(cli, 'run_candidate', lambda args: result)
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), *command(inputs)])
    assert cli.main() == 5
    captured = capsys.readouterr()
    assert captured.out == json.dumps(result, sort_keys=True, separators=(',', ':')) + '\n'
    assert captured.err == ''


def test_preflight_forwards_smoke_dates(inputs, monkeypatch, capsys):
    from backend_nautilus.campaign import preflight
    seen = {}
    def run(*args, **kwargs):
        seen.update(kwargs)
        return {'ok': True, 'items': []}
    monkeypatch.setattr(preflight, 'run_preflight', run)
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), 'preflight', '--db', str(inputs['db_path']),
        '--campaign-id', 'c', '--candidate-id', 'd', '--smoke-from', '2024-01-01', '--smoke-to', '2024-01-02'])
    assert cli.main() == 0
    assert seen['smoke_from'] == '2024-01-01' and seen['smoke_to'] == '2024-01-02'
    assert json.loads(capsys.readouterr().out)['ok']


def test_status_staging_details_are_read_only(inputs, tmp_path):
    result = invoke(tmp_path, 'status', '--db', inputs['db_path'], '--config-id', inputs['config_id'], '--campaign-id', 'c', '--candidate-id', 'd', '--staging-root', 'stage')
    assert result.returncode == 0 and result.stderr == ''
    output = json.loads(result.stdout)
    from backend_nautilus.campaign.library_runner import staged_strategy_name
    name = staged_strategy_name(inputs['config_id'], 'c', 'd')
    assert output['staged_strategy_name'] == name
    assert output['staging_dir'] == str(tmp_path / 'stage')
    assert output['yaml_sha256'] is None
    assert output['paper_launch_hint'] == f'run_live_nautilus.py --strategy {name} --strategies-dir {tmp_path / "stage"} --campaign-id c --candidate-id d (paper; Campaign never launches it)'
    assert not (tmp_path / 'stage').exists()


def test_run_multistep_uses_fresh_clock_per_transition(inputs, tmp_path, monkeypatch, capsys):
    args = command(inputs)[:-2] + ['--max-steps', '2']
    clock = iter(range(1000, 1100))
    monkeypatch.setattr(cli.time, 'time', lambda: next(clock))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), *args])
    assert cli.main() == 0
    capsys.readouterr()
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        transitions = store.list_transitions('d')
        assert len(transitions) == 2
        assert transitions[0]['ts_ms'] < transitions[1]['ts_ms']


def test_run_rejects_fixed_timestamp_for_multiple_steps(inputs, tmp_path):
    before = inventory(tmp_path)
    result = invoke(tmp_path, *command(inputs), '--max-steps', '2')
    assert result.returncode == 2
    assert '--ts-ms' in result.stderr and '--max-steps' in result.stderr
    assert inventory(tmp_path) == before


def test_run_then_resume_real_service_without_replay(inputs, tmp_path):
    for state in ('GENERATED', 'STATIC_VALIDATED'):
        result = invoke(tmp_path, *command(inputs))
        assert (result.returncode, result.stdout, result.stderr) == (
            0, json.dumps(dict(state=state, status='STEP_LIMIT', steps=1, advisories=[]),
                          sort_keys=True, separators=(',', ':'))+'\n', '')
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        row = store.get_candidate_full('d')
        assert row['state'] == 'STATIC_VALIDATED'
        assert row['owner_approval_ts_ms'] is None and row['approved_params_sha256'] is None
        assert len(store.list_transitions('d')) == 2
        assert [(r['gate_id'],r['verdict']) for r in store.list_gate_results('d')] == [('static_validation','PASS')]
        assert store.get_oos_status('c') == (False, False)
    assert not inputs['results_root'].exists()


@pytest.mark.parametrize('status,dsr', [('AWAITING_APPROVAL',0.9),('BLOCKED',0.0),('BLOCKED',1.0),('AWAITING_APPROVAL',None)])
def test_run_forwards_explicit_inputs_and_preserves_outcome(inputs, tmp_path, monkeypatch, capsys, status, dsr):
    seen = {}
    result = dict(status=status, state='SEMANTIC_VERIFIED', steps=1, advisories=[
        {'id': 'funding_table', 'severity': 'advisory', 'message': 'Funding coverage is incomplete or unavailable.'}])
    async def service(**kwargs):
        seen.update(kwargs)
        return result
    monkeypatch.setattr(library_execution, 'execute_library', service)
    monkeypatch.chdir(tmp_path)
    args = command(inputs) + ['--results-root','job-output']
    if dsr is not None:
        args += ['--cribado-results-dir','c-input','--replay-results-dir','r-input',
            '--oos-results-dir','o-input','--wfo-json-path','wfo.json','--robustness-json-path','robust.json',
            '--sensitivity-n-trials','12','--dsr-min',str(dsr),'--scenarios-results-root','results',
            '--latency-results-root','results/latency_stress']
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), *args])
    assert cli.main() == (5 if status == 'AWAITING_APPROVAL' else 0)
    output = capsys.readouterr()
    assert (output.out, output.err) == (json.dumps(result,sort_keys=True,separators=(',',':'))+'\n','')
    assert seen.pop('now_ms')() == 0
    stage = seen.pop('stage_inputs')
    expected_stage = StageInputs(results_root=str(tmp_path/'job-output'), latency_results_root=str(tmp_path/'job-output'))
    if dsr is not None:
        expected_stage = StageInputs(cribado_results_dir=str(tmp_path/'c-input'),
            replay_results_dir=str(tmp_path/'r-input'), oos_results_dir=str(tmp_path/'o-input'),
            wfo_json_path=str(tmp_path/'wfo.json'), robustness_json_path=str(tmp_path/'robust.json'),
            sensitivity_n_trials=12, sensitivity_thresholds=SensitivityThresholds(dsr_min=dsr),
            results_root=str(tmp_path/'results'), latency_results_root=str(tmp_path/'results/latency_stress'))
    assert stage == expected_stage
    assert seen == dict(db_path=str(inputs['db_path']), config_id=inputs['config_id'], campaign_id='c',
        candidate_id='d', staging_root=str(inputs['staging_root']), results_root=str(tmp_path/'job-output'),
        examples_path=str(inputs['examples_path']), smoke_from='2024-01-01', smoke_to='2024-01-01',
        run_timeout_s=2.0, cleanup_timeout_s=1.0, max_steps=1, actor='cli-test',
        allow_real_approval_evidence=False)


@pytest.mark.parametrize('option,value,error', [
    ('--max-steps','0','max_steps must be a positive integer'),
    ('--run-timeout-s','nan','run_timeout_s must be finite and positive'),
    ('--ts-ms','-1','clock must return nonnegative integer milliseconds'),
])
def test_run_rejects_before_effects(inputs, tmp_path, option, value, error):
    before = inventory(tmp_path)
    result = invoke(tmp_path, *command(inputs), option, value)
    assert (result.returncode,result.stdout,result.stderr) == (2,'',error+'\n')
    assert inventory(tmp_path) == before
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        assert store.get_candidate('d')['state'] == 'IDEA'
        assert store.list_gate_results('d') == store.list_transitions('d') == []


@pytest.mark.parametrize('option,value,message', [
    ('--dsr-min','nan','must be a finite probability between 0 and 1'),
    ('--dsr-min','inf','must be a finite probability between 0 and 1'),
    ('--dsr-min','-0.1','must be a finite probability between 0 and 1'),
    ('--dsr-min','1.1','must be a finite probability between 0 and 1'),
    ('--sensitivity-n-trials','0','must be a positive integer'),
])
def test_run_rejects_invalid_stage_configuration(inputs, tmp_path, option, value, message):
    before = inventory(tmp_path)
    help_result = invoke(tmp_path, 'run', '--help')
    assert (help_result.returncode,help_result.stderr) == (0,'')
    usage = help_result.stdout.split('\n\n',1)[0]+'\n'
    result = invoke(tmp_path, *command(inputs), option, value)
    assert (result.returncode,result.stdout,result.stderr) == (
        2,'',usage+f'run_campaign.py run: error: argument {option}: {message}\n')
    assert inventory(tmp_path) == before


@pytest.mark.parametrize('name', ['import-yaml','create','status','approve-parameters'])
def test_existing_command_help_is_unchanged(tmp_path, name):
    result = invoke(tmp_path, name, '--help')
    assert (result.returncode,result.stdout,result.stderr) == (0,(HELP/(name+'.txt')).read_text(encoding='utf-8'),'')
    assert list(tmp_path.iterdir()) == []
