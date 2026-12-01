"""Parallel WFO scheduling tests; no replay subprocesses are launched."""
import json
import threading
import time

import pytest

from backend_nautilus.analysis.wfo import fold_runner as runner
from backend_nautilus.analysis.wfo.contracts import SegmentMetrics, WfoError
from backend_nautilus.analysis.wfo.purged_folds import generate_folds
from scripts import run_wfo_nautilus as cli

@pytest.fixture(autouse=True)
def memory_headroom(monkeypatch):
    from scripts import run_replays_parallel
    monkeypatch.setattr(run_replays_parallel, "available_memory_gib", lambda: ("test", 100.0))


ARGS = ["--strategy", "x", "--from", "2026-02-13", "--to", "2026-05-31", "--k-folds", "3"]
KW = dict(strategy="x", capital=500, leverage=5, slippage_pct=.01, fees_pct=.055,
          symbol="btcusdt", data_dir="data", strategies_dir="strategies", out_root="out")


def folds():
    return generate_folds("2026-02-13", "2026-05-31", k_folds=3, is_days=10,
                          oos_days=5, purge_days=1, embargo_days=1)


def metric(kwargs):
    return SegmentMetrics(total_pnl_pct=1, total_pnl=5, total_trades=5, win_rate=.5,
                          sharpe_ratio=.3, execution_mode="nautilus_trade_fill",
                          validation_status="VALIDATED", source_dir=kwargs["output_dir"])


def test_no_late_popen_after_failure_during_argv_preparation(monkeypatch, tmp_path):
    paused = threading.Event()
    release = threading.Event()
    original_build = runner._build_replay_argv
    original_wait = runner.wait
    launches = []

    def build(*args, **kwargs):
        if kwargs['output_dir'].endswith('_is'):
            paused.set()
            assert release.wait(5)
            return original_build(*args, **kwargs)
        assert paused.wait(5)
        raise WfoError('controlled failure')

    def wait(*args, **kwargs):
        result = original_wait(*args, **kwargs)
        if any(f.done() and f.exception() is not None for f in result[0]):
            release.set()
        return result

    monkeypatch.setattr(runner, '_build_replay_argv', build)
    monkeypatch.setattr(runner, 'wait', wait)
    monkeypatch.setattr(runner.subprocess, 'Popen', lambda *a, **kw: launches.append(a) or pytest.fail('late launch'))
    kwargs = dict(KW, out_root=str(tmp_path))
    with pytest.raises(WfoError, match='controlled failure'):
        runner.run_folds(folds(), workers=2, **kwargs)
    assert launches == []


def test_no_late_popen_after_interrupt_during_argv_preparation(monkeypatch, tmp_path):
    paused = threading.Event()
    release = threading.Event()
    original_build = runner._build_replay_argv
    original_shutdown = runner.ThreadPoolExecutor.shutdown
    launches = []

    def build(*args, **kwargs):
        paused.set()
        assert release.wait(5)
        return original_build(*args, **kwargs)

    def interrupt(*args, **kwargs):
        assert paused.wait(5)
        raise KeyboardInterrupt

    def shutdown(pool, *args, **kwargs):
        release.set()
        return original_shutdown(pool, *args, **kwargs)

    monkeypatch.setattr(runner, '_build_replay_argv', build)
    monkeypatch.setattr(runner, 'wait', interrupt)
    monkeypatch.setattr(runner.ThreadPoolExecutor, 'shutdown', shutdown)
    monkeypatch.setattr(runner.subprocess, 'Popen', lambda *a, **kw: launches.append(a) or pytest.fail('late launch'))
    with pytest.raises(KeyboardInterrupt):
        runner.run_folds(folds(), workers=2, **dict(KW, out_root=str(tmp_path)))
    assert launches == []


def test_parallel_interrupt_terminates_and_kills_running_children(monkeypatch, tmp_path):
    started = threading.Event()
    released = threading.Event()
    children = []
    class Child:
        def __init__(self, *args, **kwargs):
            self.terminated = False
            self.killed = False
            children.append(self)
            started.set()
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def communicate(self, timeout=None):
            released.wait(2)
            return '', ''
        def poll(self):
            return -9 if self.killed else None
        def terminate(self):
            self.terminated = True
        def wait(self, timeout=None):
            if not self.killed:
                raise runner.subprocess.TimeoutExpired('fake', timeout)
            return -9
        def kill(self):
            self.killed = True
            released.set()
    def interrupt(*args, **kwargs):
        assert started.wait(5)
        raise KeyboardInterrupt
    monkeypatch.setattr(runner.subprocess, 'Popen', Child)
    monkeypatch.setattr(runner, 'wait', interrupt)
    with pytest.raises(KeyboardInterrupt):
        runner.run_folds(folds(), workers=2, **dict(KW, out_root=str(tmp_path)))
    assert children and all(child.terminated and child.killed for child in children)


def test_parallel_interrupt_stops_admission(monkeypatch):
    started = []
    release = threading.Event()
    def segment(**kw):
        started.append((kw['fold_id'], kw['segment_label']))
        release.wait(timeout=2)
        return metric(kw)
    def interrupt(*args, **kwargs):
        release.set()
        raise KeyboardInterrupt
    monkeypatch.setattr(runner, 'run_segment', segment)
    monkeypatch.setattr(runner, 'wait', interrupt, raising=False)
    with pytest.raises(KeyboardInterrupt):
        runner.run_folds(folds(), workers=2, **KW)
    assert len(started) <= 2


@pytest.mark.parametrize('available', [None, 7.9])
def test_parallel_insufficient_memory_refused(monkeypatch, available):
    from scripts import run_replays_parallel
    monkeypatch.setattr(run_replays_parallel, 'available_memory_gib', lambda: ('test', available))
    monkeypatch.setattr(runner, 'run_segment', lambda **kw: pytest.fail('replay started'))
    with pytest.raises(WfoError, match='memory'):
        runner.run_folds(folds(), workers=2, **KW)


def test_sequential_ignores_parallel_guards(monkeypatch):
    from scripts import run_replays_parallel
    monkeypatch.setattr(run_replays_parallel, 'available_memory_gib', lambda: ('test', None))
    monkeypatch.setenv('RTB_FRESH_GENERATION_ID', 'foreign')
    monkeypatch.setattr(runner, 'run_segment', lambda **kw: metric(kw))
    assert len(runner.run_folds(folds(), workers=1, **KW)) == 3


def test_parallel_foreign_fresh_refused(monkeypatch):
    monkeypatch.setenv('RTB_FRESH_GENERATION_ID', 'foreign')
    monkeypatch.setattr(runner, 'run_segment', lambda **kw: pytest.fail('replay started'))
    with pytest.raises(WfoError, match='RTB_FRESH_'):
        runner.run_folds(folds(), workers=2, **KW)


def test_default_workers_sequential_order(monkeypatch):
    seen = []
    monkeypatch.setattr(runner, "run_segment", lambda **kw: (seen.append((kw["fold_id"], kw["segment_label"])), metric(kw))[1])
    assert cli._parse_args(ARGS).workers == 1
    runner.run_folds(folds(), workers=1, **KW)
    assert seen == [(i, label) for i in range(3) for label in ("is", "oos")]


def test_parallel_order_and_bounded_concurrency(monkeypatch):
    lock = threading.Lock()
    active = peak = 0
    finished = []
    release_first = threading.Event()
    parallel = False
    def segment(**kw):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        first = kw["fold_id"] == 0 and kw["segment_label"] == "is"
        if parallel and first:
            assert release_first.wait(5)
        with lock:
            active -= 1
            finished.append((kw["fold_id"], kw["segment_label"]))
            if parallel and not first:
                release_first.set()
        return metric(kw)
    monkeypatch.setattr(runner, "run_segment", segment)
    expected = runner.run_folds(folds(), workers=1, **KW)
    finished.clear()
    peak = 0
    parallel = True
    actual = runner.run_folds(folds(), workers=3, **KW)
    assert actual == expected
    assert 1 < peak <= 3
    assert finished[0] != (0, "is")


def test_failure_order_and_no_new_starts(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)
    started = []
    barrier = threading.Barrier(3)
    def segment(**kw):
        key = (kw["fold_id"], kw["segment_label"])
        started.append(key)
        if len(started) <= 3:
            barrier.wait(timeout=3)
        if key == (0, "is"):
            time.sleep(.04)
            raise WfoError("first failure")
        if key == (0, "oos"):
            raise WfoError("later failure")
        time.sleep(.1)
        return metric(kw)
    monkeypatch.setattr(runner, "run_segment", segment)
    rc = cli.main(ARGS + ["--yes", "--workers", "3"])
    err = capsys.readouterr().err
    assert rc == 5 and err == "ERROR: first failure\n"
    assert len(started) == 3
    monkeypatch.setattr(runner, "run_segment", lambda **kw: (_ for _ in ()).throw(WfoError("first failure")))
    assert cli.main(ARGS + ["--yes"]) == rc
    assert capsys.readouterr().err == err


def test_optimize_parallel_refused_before_replay(monkeypatch, capsys):
    monkeypatch.setattr(runner, "run_segment", lambda **kw: pytest.fail("replay started"))
    rc = cli.main(ARGS + ["--optimize", "--workers", "3", "--yes"])
    assert rc in (2, 5)
    assert "--optimize" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["0", "-1"])
def test_nonpositive_workers_rejected_by_parser(value, capsys):
    with pytest.raises(SystemExit) as exc:
        cli._parse_args(ARGS + ["--workers", value])
    assert exc.value.code == 2
    assert "must be >= 1" in capsys.readouterr().err


def test_workers_preserve_identity_and_run_id(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)
    monkeypatch.setattr(runner, "run_segment", lambda **kw: metric(kw))
    identities = []
    roots = []
    original = cli._run_id
    def run_id(*args, **kwargs):
        value = original(*args, **kwargs)
        roots.append(value)
        return value
    monkeypatch.setattr(cli, "_run_id", run_id)
    for workers in (1, 3):
        output = tmp_path / f"report{workers}.json"
        cli.main(ARGS + ["--yes", "--workers", str(workers), "--output", str(output)])
        identities.append(json.loads(output.read_text())["run"])
    assert roots[0] == roots[1]
    assert identities[0] == identities[1]


def test_run_fold_remains_is_then_oos(monkeypatch):
    seen = []
    monkeypatch.setattr(runner, "run_segment", lambda **kw: (seen.append(kw["segment_label"]), metric(kw))[1])
    runner.run_fold(folds()[0], **KW)
    assert seen == ["is", "oos"]


def test_help_and_dry_run_show_workers(capsys):
    with pytest.raises(SystemExit):
        cli._parse_args(["--help"])
    assert "--workers" in capsys.readouterr().out
    assert cli.main(ARGS + ["--workers", "3", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "est. wall time" in out and "3" in out and "concurrent" in out
