import hashlib
import json
from types import SimpleNamespace

from scripts.run_campaign_sensitivity import execute


def test_wrapper_resume_and_dsr(tmp_path):
    source = tmp_path / 'candidate.yaml'
    source.write_bytes(b'name: sample\ncooldown_seconds: 10\n')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    output = tmp_path / 'out'
    args = SimpleNamespace(candidate_yaml=str(source), oat_json=json.dumps({'parameters': {'cooldown_seconds': {'step': 1, 'n_steps': 1}}}), is_from='2026-02-01', is_to='2026-02-28', capital=1000, leverage=5, dsr_min=0.5, oat_min_robust_fraction=0.5, out_dir=str(output), robustness_args=['--input', str(tmp_path), '--n-trials', '2'])
    (tmp_path / 'metrics.json').write_text(json.dumps({'date_from': args.is_from, 'date_to': args.is_to}), encoding='utf-8')
    calls = []
    dsr = [0.3]
    def run(argv, **kwargs):
        calls.append(argv)
        if argv[1].endswith('run_robustness.py'):
            p = output / 'robustness.json'
            p.write_text(json.dumps({'strategy_yaml_sha256': digest, 'run': {'strategy': 'sample', 'date_from': args.is_from, 'date_to': args.is_to, 'execution_mode': 'nautilus_trade_fill', 'validation_status': 'VALIDATED'}, 'overfit_stats': {'dsr': dsr[0], 'n_trials': 2}}), encoding='utf-8')
        else:
            assert '--use-nautilus-cache' not in argv
            assert argv[argv.index('--from') + 1] == args.is_from
            assert argv[argv.index('--to') + 1] == args.is_to
            directory = argv[argv.index('--output') + 1]
            strategy = argv[argv.index('--strategy') + 1]
            from pathlib import Path
            data = (Path(argv[argv.index('--strategies-dir') + 1]) / (strategy + '.yaml')).read_bytes()
            p = Path(directory) / 'metrics.json'
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill', 'strategy_yaml_sha256': hashlib.sha256(data).hexdigest(), 'total_trades': 10, 'total_pnl_haircut': 100, 'date_from': args.is_from, 'date_to': args.is_to, 'initial_capital': 1000, 'leverage': 5, 'fees_pct': .05, 'maker_fees_pct': .02, 'slippage_pct': .01}), encoding='utf-8')
        return SimpleNamespace(returncode=0)
    assert execute(args, run) == 0
    assert json.loads((output / 'oat.json').read_text())['status'] == 'skipped_dsr_failed'
    assert len(calls) == 1
    dsr[0] = 0.8
    assert execute(args, run) == 0
    artifact = json.loads((output / 'oat.json').read_text())
    assert artifact['candidate_yaml_sha256'] == digest
    assert artifact['verdict'] == 'PASS'
    assert len(artifact['points']) == 3
    assert artifact['plan_sha256'] and artifact['evaluation'] and artifact['threshold'] == 0.5
    assert len(calls) == 5
    assert execute(args, run) == 0
    assert len(calls) == 6
    from pathlib import Path
    (Path(artifact['points'][1]['result_dir']) / 'metrics.json').write_text('{}', encoding='utf-8')
    assert execute(args, run) == 0
    assert len(calls) == 8


def _args(tmp_path, **extra):
    source = tmp_path / 'candidate.yaml'
    source.write_bytes(b'name: sample\ncooldown_seconds: 10\n')
    base = dict(candidate_yaml=str(source), oat_json=json.dumps({'parameters': {'cooldown_seconds': {'step': 1, 'n_steps': 1}}}),
                is_from='2026-02-01', is_to='2026-02-28', capital=None, leverage=None, dsr_min=0.5,
                oat_min_robust_fraction=0.5, out_dir=str(tmp_path / 'out'),
                robustness_args=['--input', str(tmp_path / 'replay'), '--n-trials', '2'])
    base.update(extra)
    return SimpleNamespace(**base)


def test_wrapper_refuses_input_results_outside_the_frozen_is(tmp_path):
    (tmp_path / 'replay').mkdir()
    (tmp_path / 'replay' / 'metrics.json').write_text(json.dumps({'date_from': '2026-02-01', 'date_to': '2026-03-15'}), encoding='utf-8')
    calls = []
    assert execute(_args(tmp_path), lambda argv, **k: calls.append(argv)) == 2
    assert calls == []


def test_wrapper_accepts_an_is_subwindow():
    from scripts.run_campaign_sensitivity import ISWindow
    window = ISWindow('2026-02-01', '2026-02-28')
    window.assert_window_is_in_sample(campaign_id='c', window_from='2026-02-05', window_to='2026-02-20')
    import pytest
    with pytest.raises(ValueError):
        window.assert_window_is_in_sample(campaign_id='c', window_from='2026-02-05', window_to='2026-03-01')


def test_job_output_receives_the_robustness_artifact():
    from scripts.run_campaign_sensitivity import _split_output
    rest, output = _split_output(['--input', 'x', '--n-trials', '2', '--output', 'job.json', '--yes'])
    assert rest == ['--input', 'x', '--n-trials', '2'] and output == 'job.json'


def test_child_binding_kills_children_when_the_wrapper_handle_closes():
    import os, subprocess, sys
    import pytest
    if os.name != 'nt':
        pytest.skip('Job Object binding is Windows-only')
    from scripts.run_campaign_sensitivity import _assign_to_job, _create_kill_on_close_job
    import ctypes
    job = _create_kill_on_close_job()
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    try:
        _assign_to_job(job, child)
        ctypes.WinDLL('kernel32').CloseHandle(ctypes.c_void_p(job))
        assert child.wait(timeout=20) is not None
    finally:
        if child.poll() is None:
            child.kill()
