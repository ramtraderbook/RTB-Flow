"""Parallel runner: independent processes give results identical to serial runs."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from scripts import run_replays_parallel as rp

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "backend_nautilus" / "tests" / "fixtures" / "data"
DAY = "2026-03-10"
EXTRA = ["--planner-mode", "warn", "--max-ticks", "10000", "--fees-pct", "0.055", "--data-dir", str(DATA)]
STRATEGIES = ["05152026_diagnostic_vwap_tap_fidelity", "vpoc_4h_breakout_long"]

fixture_required = pytest.mark.skipif(not (DATA / "btcusdt" / "aggTrades" / f"{DAY}.parquet").exists(),
                                      reason="aggTrades fixture absent")


def _serial(strategy: str, out: Path) -> None:
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    for key in ("RTB_FRESH_ARTIFACT_DIR", "RTB_FRESH_STARTED_AT_NS", "RTB_FRESH_GENERATION_ID"):
        env.pop(key, None)
    subprocess.run([sys.executable, "scripts/run_backtest_nautilus.py", "--strategy", strategy, "--from", DAY,
                    "--to", DAY, "--output", str(out), *EXTRA], cwd=ROOT, env=env, check=True,
                   capture_output=True, timeout=300)


@fixture_required
def test_parallel_outputs_equal_serial_outputs(tmp_path):
    code = rp.main(["--strategies", *STRATEGIES, "--from", DAY, "--to", DAY, "--workers", "2",
                    "--output", str(tmp_path / "par"), "--", *EXTRA])
    assert code == 0
    summary = json.loads((tmp_path / "par" / "summary.json").read_text())
    assert [r["strategy"] for r in summary["runs"]] == sorted(STRATEGIES)
    assert all(r["exit_code"] == 0 for r in summary["runs"])
    for strategy in STRATEGIES:
        _serial(strategy, tmp_path / "ser" / strategy)
        for name in ("trades.json", "equity.json"):
            assert (tmp_path / "par" / strategy / name).read_bytes() == (tmp_path / "ser" / strategy / name).read_bytes()


def test_rejects_duplicates_and_forbidden_passthrough(tmp_path):
    with pytest.raises(SystemExit) as exc:
        rp.main(["--strategies", "a", "a", "--from", DAY, "--to", DAY, "--output", str(tmp_path)])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        rp.main(["--strategies", "a", "--from", DAY, "--to", DAY, "--output", str(tmp_path), "--", "--output", "x"])
    assert exc.value.code == 2


def test_failed_run_is_reported_and_exit_code_is_1(tmp_path):
    root = tmp_path / "batch"
    code = rp.main(["--strategies", "no_such_strategy_xyz", "--from", DAY, "--to", DAY, "--workers", "1",
                    "--output", str(root), "--", *EXTRA])
    summary = json.loads((root / "summary.json").read_text())
    assert code == 1
    assert summary["runs"][0]["exit_code"] != 0 and summary["runs"][0]["error_tail"]


@pytest.mark.parametrize("strategies, options", [
    (["../other"], []), (["Foo", "foo"], []), (["summary.json"], []),
    (["valid"], ["--workers", "0"]),
    (["valid"], ["--", "--output=elsewhere"]),
    (["valid"], ["--", "--out", "elsewhere"]),
    (["valid"], ["--", "--use-nautilus-cache"]),
])
def test_invalid_batch_does_not_create_output(tmp_path, capsys, monkeypatch, strategies, options):
    monkeypatch.setattr(rp, "run_one", lambda *a: pytest.fail("unexpected launch"))
    root = tmp_path / "new"
    with pytest.raises(SystemExit) as exc:
        rp.main(["--strategies", *strategies, "--from", DAY, "--to", DAY, "--output", str(root), *options])
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert not output.out and "error:" in output.err
    assert not root.exists()


def test_existing_batch_is_not_overwritten(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rp, "run_one", lambda *a: pytest.fail("unexpected launch"))
    old = tmp_path / "summary.json"
    old.write_bytes(b"old run")
    with pytest.raises(SystemExit) as exc:
        rp.main(["--strategies", "valid", "--from", DAY, "--to", DAY, "--output", str(tmp_path)])
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert not output.out and "error:" in output.err
    assert list(tmp_path.iterdir()) == [old] and old.read_bytes() == b"old run"


def test_batch_does_not_bind_to_inherited_fresh_request(tmp_path, monkeypatch):
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    manifest = foreign / "run-manifest.json"
    original = (b'{"argv_sha256":"foreign","process_identity":'
                b'{"pid":0,"started_at_ns":123,"argv_sha256":"foreign"}}')
    manifest.write_bytes(original)
    monkeypatch.setenv("RTB_FRESH_ARTIFACT_DIR", str(foreign))
    monkeypatch.setenv("RTB_FRESH_STARTED_AT_NS", "123")
    monkeypatch.setenv("RTB_FRESH_GENERATION_ID", "foreign-generation")
    out = tmp_path / "batch"
    strategies = ("no_such_strategy_aa", "no_such_strategy_bb")
    assert rp.main(["--strategies", *strategies, "--from", DAY, "--to", DAY,
                    "--workers", "1", "--output", str(out), "--", *EXTRA]) == 1
    assert tuple(foreign.iterdir()) == (manifest,)
    assert manifest.read_bytes() == original
    for strategy in strategies:
        log = (out / strategy / "run.log").read_text(encoding="utf-8")
        assert "conflicting Fresh child process identity" not in log
        assert strategy in log


def test_summary_blocked_and_partial_keep_child_code(tmp_path):
    (tmp_path / 'trades.json').write_text('[]')
    (tmp_path / 'equity.json').write_text('[]')
    for classification, missing, expected in [('BLOCKED', [], 'BLOCKED'), ('VALIDATED', ['2026-03-10'], 'PARTIAL')]:
        (tmp_path / 'metrics.json').write_text(json.dumps({'result_class': classification, 'days_requested': 2, 'days_covered': 1, 'days_missing': missing}))
        result = rp._summarize('a', tmp_path, 0, 1, '')
        assert result['exit_code'] == 0
        assert result['status'] == expected
        assert result['days_missing'] == missing


def test_serial_strips_fresh_environment(monkeypatch, tmp_path):
    monkeypatch.setenv('RTB_FRESH_ARTIFACT_DIR', 'foreign')
    monkeypatch.setenv('RTB_FRESH_STARTED_AT_NS', '123')
    monkeypatch.setenv('RTB_FRESH_GENERATION_ID', 'foreign')
    def fake_run(*args, **kwargs):
        assert not any(k.startswith('RTB_FRESH_') for k in kwargs['env'])
    monkeypatch.setattr(subprocess, 'run', fake_run)
    _serial('a', tmp_path)


def test_child_inherits_caller_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = tmp_path / 'runner.py'
    runner.write_text('import os,sys; print(os.getcwd()); sys.exit(1)')
    monkeypatch.setattr(rp, 'RUNNER', runner)
    root = tmp_path / 'out'
    root.mkdir()
    rp.run_one('a', DAY, DAY, root, [])
    assert str(tmp_path) in (root / 'a' / 'run.log').read_text()


@pytest.mark.parametrize('classification,missing,status', [('BLOCKED', [], 'BLOCKED'), ('VALIDATED', ['2026-03-10'], 'PARTIAL')])
def test_batch_nonzero_for_unusable_result(tmp_path, monkeypatch, capsys, classification, missing, status):
    runner = tmp_path / 'runner.py'
    runner.write_text("import json, pathlib, sys\np = pathlib.Path(sys.argv[sys.argv.index('--output') + 1])\n"
                      "(p / 'trades.json').write_text('[]')\n(p / 'equity.json').write_text('[]')\n"
                      f"(p / 'metrics.json').write_text(json.dumps({{'result_class': {classification!r}, 'days_requested': 2, 'days_covered': 1, 'days_missing': {missing!r}}}))\n")
    monkeypatch.setattr(rp, 'RUNNER', runner)
    root = tmp_path / 'batch'
    assert rp.main(['--strategies', 'a', '--from', DAY, '--to', DAY, '--output', str(root)]) == 1
    run = json.loads((root / 'summary.json').read_text())['runs'][0]
    assert run['exit_code'] == 0 and run['status'] == status and run['days_missing'] == missing
    assert status in capsys.readouterr().out


def test_sigint_does_not_launch_remaining_replays(tmp_path):
    runner = tmp_path / 'runner.py'
    runner.write_text("import sys, time\ns = sys.argv[sys.argv.index('--strategy') + 1]\n"
                      "time.sleep(4 if s == 'a' else 1)\n")
    harness = tmp_path / 'harness.py'
    harness.write_text("import signal, threading\nfrom pathlib import Path\n"
                       "from scripts import run_replays_parallel as rp\n"
                       f"rp.RUNNER = Path({str(runner)!r})\n"
                       "threading.Timer(0.4, lambda: signal.raise_signal(signal.SIGINT)).start()\n"
                       f"raise SystemExit(rp.main(['--strategies', 'a', 'b', 'c', 'd', '--from', 'x', '--to', 'x', '--workers', '2', '--output', {str(tmp_path / 'batch')!r}]))\n")
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    proc = subprocess.run([sys.executable, str(harness)], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=12)
    assert proc.returncode == 130, (proc.stdout, proc.stderr)
    root = tmp_path / 'batch'
    assert not (root / 'c').exists() and not (root / 'd').exists()
    runs = json.loads((root / 'summary.json').read_text())['runs']
    assert [r['status'] for r in runs[2:]] == ['CANCELLED', 'CANCELLED']


def test_interrupt_cancels_queued_and_writes_summary(tmp_path, monkeypatch):
    events = []
    class Manager:
        def cancel(self):
            events.append('terminate')
    class Future:
        def __init__(self, first):
            self.first = first
            self.cancelled_flag = False
            self.calls = 0
        def result(self):
            self.calls += 1
            return {'strategy': 'a', 'exit_code': -1, 'status': 'ERROR', 'elapsed_s': 0, 'output_dir': 'a'}
        def cancel(self):
            self.cancelled_flag = not self.first
            events.append('cancel')
        def cancelled(self):
            return self.cancelled_flag
    class Pool:
        def __init__(self, **kwargs):
            self.futures = []
        def submit(self, *args):
            f = Future(not self.futures)
            self.futures.append(f)
            return f
        def shutdown(self, **kwargs):
            assert events[0] == 'terminate'
            assert kwargs == {'wait': True, 'cancel_futures': True}
    monkeypatch.setattr(rp, 'ChildManager', Manager)
    monkeypatch.setattr(rp, 'ThreadPoolExecutor', Pool)
    def interrupt_wait(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(rp, 'wait', interrupt_wait)
    root = tmp_path / 'batch'
    assert rp.main(['--strategies', 'a', 'b', '--from', DAY, '--to', DAY, '--workers', '1', '--output', str(root)]) == 130
    runs = json.loads((root / 'summary.json').read_text())['runs']
    assert [r['status'] for r in runs] == ['ERROR', 'CANCELLED']


def test_cancel_kills_unresponsive_child_and_blocks_new_launch(monkeypatch):
    events = []
    class Child:
        def terminate(self): events.append('terminate')
        def wait(self, timeout):
            events.append('wait')
            raise subprocess.TimeoutExpired('child', timeout)
        def kill(self): events.append('kill')
    manager = rp.ChildManager()
    manager.active.add(Child())
    manager.cancel()
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: pytest.fail('launched after cancellation'))
    assert manager.start(['never']) is None
    assert events == ['terminate', 'wait', 'kill']


@pytest.mark.parametrize('available,disabled,expected_peak,throttled', [
    (0, False, 1, True), (6, False, 1, True), (100, False, 3, False),
    (None, False, 1, True), (None, True, 3, False), (0, True, 3, False),
])
def test_memory_admission(tmp_path, monkeypatch, capsys, available, disabled, expected_peak, throttled):
    lock = threading.Lock()
    active = peak = 0
    def stub(strategy, date_from, date_to, root, extra, manager):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.3)
        with lock:
            active -= 1
        return {'strategy': strategy, 'exit_code': 0, 'status': 'OK', 'elapsed_s': 0.3, 'output_dir': str(root / strategy)}
    monkeypatch.setattr(rp, 'run_one', stub)
    def probe():
        if disabled:
            pytest.fail('disabled guard probed memory')
        return ('linux', available) if available is not None else ('unavailable', None)
    monkeypatch.setattr(rp, 'available_memory_gib', probe)
    root = tmp_path / 'batch'
    args = ['--strategies', 'a', 'b', 'c', '--from', DAY, '--to', DAY, '--workers', '3', '--output', str(root)]
    assert rp.main(args + (['--no-memory-guard'] if disabled else [])) == 0
    summary = json.loads((root / 'summary.json').read_text())
    guard = summary['memory_guard']
    assert peak == expected_peak and guard['throttled'] is throttled
    assert guard['enabled'] is not disabled
    assert guard['required_gib'] == pytest.approx(5.9)
    assert guard['probe'] == ('not_probed' if disabled else 'unavailable' if available is None else 'linux')
    assert (guard['wait_s'] > 0) is throttled
    assert all(r['status'] == 'OK' and 'memory_wait_s' in r for r in summary['runs'])
    output = capsys.readouterr().out
    assert ('MEMORY_THROTTLED' in output) is throttled
    assert ('MEMORY_PROBE_UNAVAILABLE' in output) is (available is None and not disabled)


@pytest.mark.parametrize('option,value', [('--worker-ram-gib', '0'), ('--worker-ram-gib', 'nan'),
    ('--reserve-ram-gib', '-1'), ('--reserve-ram-gib', 'inf'), ('--memory-settle-s', 'nan')])
def test_invalid_memory_options(tmp_path, capsys, option, value):
    root = tmp_path / 'batch'
    with pytest.raises(SystemExit) as exc:
        rp.main(['--strategies', 'a', '--from', DAY, '--to', DAY, '--output', str(root), option, value])
    assert exc.value.code == 2 and not root.exists()
    output = capsys.readouterr()
    assert not output.out and 'error:' in output.err


def test_burst_reserves_young_workers_until_settled(tmp_path, monkeypatch):
    clock = [0.0]
    submitted = []
    probes = []
    class Future:
        def __init__(self, strategy): self.strategy = strategy
        def cancelled(self): return False
        def result(self):
            return {'strategy': self.strategy, 'exit_code': 0, 'status': 'OK',
                    'elapsed_s': 0, 'output_dir': self.strategy}
    class Pool:
        def __init__(self, **kwargs): pass
        def submit(self, fn, strategy, *args):
            future = Future(strategy); submitted.append(future); return future
        def shutdown(self, **kwargs): pass
    def fake_wait(pending, **kwargs):
        assert len(submitted) == int(clock[0] / 120) + 1
        if len(submitted) < 4:
            clock[0] += 120
            return set(), pending
        return pending, set()
    def probe():
        probes.append(clock[0])
        return 'linux', 6
    monkeypatch.setattr(rp, 'ThreadPoolExecutor', Pool)
    monkeypatch.setattr(rp, 'wait', fake_wait)
    monkeypatch.setattr(rp.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(rp, 'available_memory_gib', probe)
    root = tmp_path / 'batch'
    assert rp.main(['--strategies', 'a', 'b', 'c', 'd', '--from', DAY, '--to', DAY,
                    '--workers', '4', '--output', str(root)]) == 0
    assert probes == [0, 0, 0, 120, 120, 240, 240, 360]
    assert json.loads((root / 'summary.json').read_text())['memory_guard']['throttled']


def test_default_workers_is_conservative(monkeypatch):
    monkeypatch.setattr(rp.os, "cpu_count", lambda: 20)
    assert rp.default_workers(50) == 2
    assert rp.default_workers(1) == 1
