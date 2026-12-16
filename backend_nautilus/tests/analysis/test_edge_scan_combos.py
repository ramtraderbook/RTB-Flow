"""Public-interface coverage for combination selection and safe output."""
from dataclasses import replace
from datetime import datetime, timezone
import csv
import io

import pytest

from backend_nautilus.analysis.edge_scan import Bar, Condition, ScanConfig, render_csv, run_scan_from_bars, run_scan_from_columns, cli_main
from backend_nautilus.analysis.edge_scan.columns import columnar_from_bars
from backend_nautilus.analysis.edge_scan.report import write_outputs
from backend_nautilus.analysis.edge_scan.safety import InsufficientMemory


def fixture_bars(alter_holdout=False):
    start = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    bars = []
    for i in range(60):
        day = '2026-01-01' if i < 30 else '2026-01-02'
        close = 100 + i * .1
        v = i if not (alter_holdout and i >= 30) else 1000 - i
        bars.append(Bar(start + i * 300000, day, close, close + 1, close - 1,
                        {'x': float(v), 'y': float(v % 7), 'z': float(v % 3)}))
    return bars


def config(**kw):
    return ScanConfig('2026-01-01', '2026-01-01', '2026-01-02', '2026-01-02',
                      horizons=(2,), min_n=2, bootstrap_resamples=20, **kw)


def test_pairs_selection_design_only_and_bh_family():
    cfg = config(pairs_top_k=8, triples_top_k=12)
    conditions = [Condition(key, 'numeric', '>=', 0) for key in ('x', 'y', 'z')]
    a = run_scan_from_bars(fixture_bars(), [], cfg, conditions=conditions)
    b = run_scan_from_bars(fixture_bars(True), [], cfg, conditions=conditions)
    combos = lambda r: {(x.key, x.op, x.threshold, x.key2, x.op2, x.threshold2,
                          x.key3, x.op3, x.threshold3, x.side, x.horizon, x.regime)
                         for x in r.rows if x.arity > 1}
    assert combos(a) and combos(a) == combos(b)
    assert {x.arity for x in a.rows} == {1, 2, 3}
    assert a.family_size == len(a.rows)
    assert a.family_size > run_scan_from_bars(fixture_bars(), [], config(), conditions=conditions).family_size
    from backend_nautilus.analysis.edge_scan import benjamini_hochberg
    expected = benjamini_hochberg([x.design_p_value for x in a.rows])
    assert [x.design_q_value for x in a.rows] == pytest.approx(expected)
    assert all(x.key != x.key2 and (x.arity != 3 or len({x.key,x.key2,x.key3}) == 3)
               for x in a.rows if x.arity > 1)


def test_pair_selection_does_not_read_holdout_prices():
    start = int(datetime(2026, 1, 1, 22, 0, tzinfo=timezone.utc).timestamp() * 1000)
    def bars(multiplier):
        result = []
        for i in range(48):
            timestamp = start + i * 300000
            day = datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc).date().isoformat()
            close = (100 + i * .1) * (multiplier if day == '2026-01-02' else 1)
            result.append(Bar(timestamp, day, close, close + 1, close - 1,
                              {'x': float(i % 7), 'y': float(i % 5), 'z': float(i % 3)}))
        return result
    cfg = config(pairs_top_k=12)
    first = run_scan_from_bars(bars(1), [], cfg)
    second = run_scan_from_bars(bars(2), [], cfg)
    def identities(result):
        return {(r.key, r.op, r.threshold, r.key2, r.op2, r.threshold2, r.side, r.horizon)
                for r in result.rows if r.arity == 2}
    assert identities(first) and identities(first) == identities(second)


def test_pair_and_deoverlap_and_regimes():
    conditions = [Condition('x', 'numeric', '>=', 0), Condition('y', 'numeric', '>=', 3)]
    result = run_scan_from_bars(fixture_bars(), [], config(pairs_top_k=2, regime='session'), conditions=conditions)
    pair = next(r for r in result.rows if r.arity == 2 and r.side == 'LONG')
    # Signals must satisfy both predicates and are de-overlapped per pair, H=2.
    candidates = [i for i in range(30) if i % 7 >= 3]
    selected = []
    for i in candidates:
        if not selected or i >= selected[-1] + 2:
            selected.append(i)
    assert pair.design_n == len(selected)
    assert pair.regime == 'ASIA'


def test_pairs_with_trend_regime():
    conditions = [Condition(key, 'numeric', '>=', 0) for key in ('x', 'y')]
    result = run_scan_from_bars(fixture_bars(), [],
                                config(pairs_top_k=2, regime='trend', regime_lookback_days=1 / 288),
                                conditions=conditions)
    assert any(row.arity == 2 and row.regime in {'BULL', 'BEAR', 'RANGE'} for row in result.rows)


def test_combo_csv_columns_and_unchanged_default():
    baseline = run_scan_from_bars(fixture_bars(), [], config())
    requested = run_scan_from_bars(fixture_bars(), [], config(pairs_top_k=12))
    old_header = next(csv.reader(io.StringIO(render_csv(baseline.rows))))
    assert 'arity' not in old_header
    header = next(csv.reader(io.StringIO(render_csv(requested.rows))))
    assert {'arity', 'key2', 'op2', 'threshold2', 'key3', 'op3', 'threshold3'} <= set(header)


def test_pair_cap_fails_before_pair_evaluation():
    with pytest.raises(ValueError, match='max-pairs'):
        run_scan_from_bars(fixture_bars(), [], config(pairs_top_k=8, max_pairs=1))


def test_cli_cap_exits_two_without_output(tmp_path, capsys, monkeypatch):
    from types import SimpleNamespace
    import backend_nautilus.analysis.edge_scan.cli as cli
    import backend_nautilus.analysis.edge_scan.safety as safety
    monkeypatch.setattr(safety, 'available_ram_bytes', lambda: 40 * 1024**3)
    columns = columnar_from_bars(fixture_bars(), design_from='2026-01-01', design_to='2026-01-01')
    coverage = SimpleNamespace(covered_count=1, total_count=1)
    monkeypatch.setattr(cli, 'stream_compact_bars', lambda *args, **kw: (columns, coverage, coverage))
    output = tmp_path / 'out'
    rc = cli_main(['--design-from', '2026-01-01', '--design-to', '2026-01-01',
                   '--holdout-from', '2026-01-02', '--holdout-to', '2026-01-02',
                   '--horizons', '2', '--min-n', '2', '--bootstrap-resamples', '20',
                   '--pairs-top-k', '12', '--max-pairs', '1', '--out', str(output)],
                  context_resolver=lambda: SimpleNamespace(code_hash='test'))
    captured = capsys.readouterr()
    assert rc == 2 and '--max-pairs exceeded' in captured.err
    assert not output.exists()


def test_ram_abort_during_pair_evaluation(monkeypatch):
    import backend_nautilus.analysis.edge_scan.safety as safety
    columns = columnar_from_bars(fixture_bars(), design_from='2026-01-01', design_to='2026-01-01')
    calls = 0
    baseline_calls = 0
    def count():
        nonlocal baseline_calls
        baseline_calls += 1
    run_scan_from_columns(columns, config(), safety_check=count)
    def available():
        nonlocal calls
        calls += 1
        return (40 if calls <= baseline_calls else 1) * 1024**3
    monkeypatch.setattr(safety, 'available_ram_bytes', available)
    with pytest.raises(InsufficientMemory, match='below'):
        run_scan_from_columns(columns, config(pairs_top_k=12), safety_check=lambda: safety.check_free_ram(15))


def test_low_ram_stops_inside_pair_loop(monkeypatch):
    import backend_nautilus.analysis.edge_scan.combinations as combos
    import backend_nautilus.analysis.edge_scan.safety as safety
    columns = columnar_from_bars(fixture_bars(), design_from='2026-01-01', design_to='2026-01-01')
    original = combos.condition_mask
    state = {'low': False}
    def mask(*args):
        value = original(*args)
        state['low'] = True
        return value
    monkeypatch.setattr(combos, 'condition_mask', mask)
    monkeypatch.setattr(safety, 'available_ram_bytes', lambda: (1 if state['low'] else 40) * 1024**3)
    with pytest.raises(InsufficientMemory):
        run_scan_from_columns(columns, config(pairs_top_k=12),
                              safety_check=lambda: safety.check_free_ram(15))
    assert state['low']


def test_atomic_write_aborts_before_publish(tmp_path, monkeypatch):
    import backend_nautilus.analysis.edge_scan.safety as safety
    result = run_scan_from_bars(fixture_bars(), [], config())
    csv_path, md_path = tmp_path / 'conditions.csv', tmp_path / 'SUMMARY.md'
    csv_path.write_text('old csv', encoding='utf-8')
    md_path.write_text('old summary', encoding='utf-8')
    checks = 0
    def available():
        nonlocal checks
        checks += 1
        return (20 if checks < 2 else 1) * 1024**3
    monkeypatch.setattr(safety, 'available_ram_bytes', available)
    with pytest.raises(InsufficientMemory):
        write_outputs(result, tmp_path, {}, safety_check=lambda: safety.check_free_ram(15))
    assert csv_path.read_text(encoding='utf-8') == 'old csv'
    assert md_path.read_text(encoding='utf-8') == 'old summary'
    assert sorted(p.name for p in tmp_path.iterdir()) == ['SUMMARY.md', 'conditions.csv']
