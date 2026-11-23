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


def test_killing_the_wrapper_kills_its_replay_child(tmp_path):
    import os, subprocess, sys, time
    import pytest
    if os.name != 'nt':
        pytest.skip('Job Object binding is Windows-only')
    marker = tmp_path / 'child.pid'
    script = tmp_path / 'wrapper.py'
    root = str(__import__('pathlib').Path(__file__).resolve().parents[2])
    child_code = f"import os, time; open({str(marker)!r}, 'w').write(str(os.getpid())); time.sleep(120)"
    script.write_text('\n'.join([
        'import sys, subprocess',
        f'sys.path.insert(0, {root!r})',
        'from scripts.run_campaign_sensitivity import ChildBinding',
        'binding = ChildBinding()',
        f'child = subprocess.Popen([sys.executable, "-c", {child_code!r}])',
        'child.wait()',
    ]) + '\n', encoding='utf-8')
    wrapper = subprocess.Popen([sys.executable, str(script)])
    try:
        for _ in range(200):
            if marker.exists() and marker.read_text():
                break
            time.sleep(0.1)
        child_pid = int(marker.read_text())
        wrapper.kill()
        wrapper.wait(timeout=20)
        import ctypes
        kernel32 = ctypes.WinDLL('kernel32')
        for _ in range(100):
            handle = kernel32.OpenProcess(0x1000 | 0x00100000, False, child_pid)
            if not handle:
                break
            alive = kernel32.WaitForSingleObject(handle, 0) != 0
            kernel32.CloseHandle(handle)
            if not alive:
                break
            time.sleep(0.1)
        else:
            raise AssertionError('replay child survived the wrapper')
    finally:
        if wrapper.poll() is None:
            wrapper.kill()


def test_wrapper_refuses_duplicate_input_arguments(tmp_path):
    from scripts.run_campaign_sensitivity import ISWindow, _input_window_ok
    (tmp_path / 'is').mkdir()
    (tmp_path / 'is' / 'metrics.json').write_text(json.dumps({'date_from': '2026-02-01', 'date_to': '2026-02-28'}), encoding='utf-8')
    window = ISWindow('2026-02-01', '2026-02-28')
    assert _input_window_ok(['--input', str(tmp_path / 'is')], window)
    assert not _input_window_ok(['--input', str(tmp_path / 'is'), '--input', str(tmp_path / 'oos')], window)
    assert not _input_window_ok([f'--input={tmp_path / "is"}'], window)
    assert not _input_window_ok(['--input', str(tmp_path / 'is'), '--inp', str(tmp_path / 'oos')], window)
    assert _input_window_ok(['--input', str(tmp_path / 'is'), '--trial-definition', 'x y', '--n-trials', '2'], window)


def test_failed_rerun_never_leaves_a_previous_verdict(tmp_path):
    (tmp_path / 'replay').mkdir()
    (tmp_path / 'replay' / 'metrics.json').write_text(json.dumps({'date_from': '2026-02-01', 'date_to': '2026-02-28'}), encoding='utf-8')
    out = tmp_path / 'out'
    out.mkdir()
    (out / 'oat.json').write_text('{"status": "complete", "verdict": "PASS"}', encoding='utf-8')
    rc = execute(_args(tmp_path), lambda argv, **k: SimpleNamespace(returncode=1))
    assert rc == 1 and not (out / 'oat.json').exists()
