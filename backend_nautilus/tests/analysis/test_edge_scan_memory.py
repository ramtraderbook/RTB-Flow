"""Synthetic host-safety and retained-event memory regressions."""
from datetime import date, timedelta
import threading
import tracemalloc
from types import SimpleNamespace

import numpy as np
from backend_nautilus.analysis.edge_scan import cli_main, run_scan_from_columns
from backend_nautilus.analysis.edge_scan import cli, engine, report, safety
from backend_nautilus.analysis.edge_scan.models import ColumnarBars, Condition, ScanConfig


def _columns(days=2, keys=3):
    n = days * 288
    names = tuple((date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(days))
    close = 100.0 + np.arange(n) * 0.001
    values = np.ones((keys, n), dtype=np.float32)
    numeric = {f"x{i}": values[i] for i in range(keys)}
    return ColumnarBars(1767225900000 + np.arange(n) * 300000,
                        np.repeat(np.arange(days), 288), names, close, close + 1, close - 1,
                        numeric=numeric, key_kinds=dict.fromkeys(numeric, 'numeric'))


def _cli_run(tmp_path, monkeypatch, extra):
    columns = _columns()
    coverage = SimpleNamespace(covered_count=1, total_count=1)
    monkeypatch.setattr(cli, 'stream_compact_bars', lambda *a, **kw: (columns, coverage, coverage))
    return cli_main(['--design-from', '2026-01-01', '--design-to', '2026-01-01',
                     '--holdout-from', '2026-01-02', '--holdout-to', '2026-01-02',
                     '--out', str(tmp_path / 'out'), *extra],
                    context_resolver=lambda: SimpleNamespace(code_hash='synthetic'))


def test_rss_limit_exits_three(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(safety, 'available_ram_bytes', lambda: 40 * 1024**3)
    monkeypatch.setattr(safety, 'process_rss_bytes', lambda: 6 * 1024**3, raising=False)
    assert _cli_run(tmp_path, monkeypatch, ['--max-rss-gb', '5']) == 3
    assert 'RSS' in capsys.readouterr().err
    assert not (tmp_path / 'out').exists()


def test_monitor_latches_transient_drop_during_condition_loop(tmp_path, monkeypatch, capsys):
    original = engine.condition_mask
    in_condition = threading.Event()
    saw_drop = threading.Event()
    calls = []

    def available():
        if in_condition.is_set() and threading.current_thread() is not threading.main_thread():
            return 1024**3
        return 40 * 1024**3

    def mask(*args):
        calls.append(1)
        in_condition.set()
        assert saw_drop.wait(2), 'monitor did not sample while evaluation was busy'
        return original(*args)

    original_monitor = safety.MemoryGuard._monitor

    def monitor(guard):
        original_monitor(guard)
        saw_drop.set()

    monkeypatch.setattr(safety.MemoryGuard, '_monitor', monitor)
    monkeypatch.setattr(safety, 'available_ram_bytes', available)
    monkeypatch.setattr(engine, 'condition_mask', mask)
    monkeypatch.setattr(engine, 'build_conditions_from_columns',
                        lambda *a, **kw: [Condition('x0', 'numeric', '>=', 1)] * 100)
    assert _cli_run(tmp_path, monkeypatch, ['--regime', 'session']) == 3
    assert len(calls) == 1
    assert 'available system RAM' in capsys.readouterr().err
    assert not (tmp_path / 'out').exists()


def test_rss_abort_discards_partly_written_staging(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(safety, 'available_ram_bytes', lambda: 40 * 1024**3)
    rss = [1024**3]
    monkeypatch.setattr(safety, 'process_rss_bytes', lambda: rss[0])
    monkeypatch.setattr(engine, 'build_conditions_from_columns',
                        lambda *a, **kw: [Condition('x0', 'numeric', '>=', 1)])
    original = report._row_values

    def produce_row(*args, **kwargs):
        rss[0] = 6 * 1024**3
        return original(*args, **kwargs)

    monkeypatch.setattr(report, '_row_values', produce_row)
    assert _cli_run(tmp_path, monkeypatch, ['--horizons', '1', '--bootstrap-resamples', '8']) == 3
    assert 'RSS' in capsys.readouterr().err
    assert list((tmp_path / 'out').iterdir()) == []


def test_session_evaluation_allocation_budget():
    tracemalloc.start()
    try:
        columns = _columns(days=60, keys=2000)
        resident, _ = tracemalloc.get_traced_memory()
        conditions = [Condition(f'x{i}', 'numeric', '>=', 1) for i in range(24)]
        config = ScanConfig(columns.day_names[0], columns.day_names[9], columns.day_names[10],
                            columns.day_names[-1], horizons=(6,), regime='session',
                            min_n=10, bootstrap_resamples=8)
        result = run_scan_from_columns(columns, config, conditions)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result.family_size == 24 * 4 * 2
    assert peak < 145 * 1024**2
    assert peak - resident < 12 * 1024**2, f'evaluation used {(peak - resident) / 1024**2:.1f} MiB'
