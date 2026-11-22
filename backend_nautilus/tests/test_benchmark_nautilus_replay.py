"""Paired replay benchmark contract."""
import json
import shutil
from pathlib import Path

import pytest

from scripts import benchmark_nautilus_replay as bench

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / 'backend_nautilus/tests/fixtures/data'
DAY = '2026-03-10'
EXTRA = ['--planner-mode', 'warn', '--max-ticks', '10000', '--fees-pct', '0.055', '--data-dir', str(DATA)]
fixture_required = pytest.mark.skipif(not (DATA / 'btcusdt/aggTrades' / f'{DAY}.parquet').exists(), reason='aggTrades fixture absent')


def args(out, strategy='05152026_diagnostic_vwap_tap_fidelity'):
    return ['--baseline-tree', str(ROOT), '--strategy', strategy, '--from', DAY, '--to', DAY, '--pairs', '1', '--output', str(out)]


def test_order():
    assert bench.pair_order(0) == ('baseline', 'candidate')
    assert bench.pair_order(1) == ('candidate', 'baseline')


def test_compare(tmp_path):
    a, b = tmp_path / 'a', tmp_path / 'b'
    a.mkdir(); b.mkdir()
    for p in (a, b):
        (p / 'trades.json').write_text('[]')
        (p / 'equity.json').write_text('[]')
        (p / 'metrics.json').write_text('{"total_trades": 0, "elapsed": 1}')
    assert not bench.compare_artifacts(a, b)
    (b / 'trades.json').write_text('[ ]')
    (b / 'metrics.json').write_text('{"total_trades": 1, "elapsed": 2}')
    assert set(bench.compare_artifacts(a, b)) == {'trades.json', 'metrics.json'}


@pytest.mark.parametrize('left,right', [('1', 'true'), ('0.0', '-0.0')])
def test_compare_canonical_types_and_signed_zero(tmp_path, left, right):
    a, b = tmp_path / 'a', tmp_path / 'b'
    for path, value in ((a, left), (b, right)):
        path.mkdir()
        (path / 'trades.json').write_text('[]')
        (path / 'equity.json').write_text('[]')
        (path / 'metrics.json').write_text('{"metric":' + value + '}')
    assert bench.compare_artifacts(a, b) == ['metrics.json']


@pytest.mark.parametrize('change', ['missing', 'both', 'output', 'abbrev', 'cache', 'existing', 'empty_ref', 'empty_tree'])
def test_invalid(tmp_path, capsys, change):
    out = tmp_path / 'out'
    argv = args(out)
    if change == 'missing': argv = []
    if change == 'both': argv += ['--baseline-ref', 'HEAD']
    if change == 'empty_ref': argv[:2] = ['--baseline-ref', '  ']
    if change == 'empty_tree': argv[:2] = ['--baseline-tree', '']
    if change == 'output': argv += ['--', '--output=x']
    if change == 'abbrev': argv += ['--', '--strat=x']
    if change == 'cache': argv += ['--', '--use-nautilus-cache']
    if change == 'existing': out.mkdir()
    with pytest.raises(SystemExit) as exc:
        bench.main(argv)
    assert exc.value.code == 2
    assert 'error:' in capsys.readouterr().err
    assert not out.exists() if change != 'existing' else not list(out.iterdir())


def make_stub_tree(tree, helper_value, cvd):
    scripts = tree / 'scripts'
    registry = tree / 'backend_nautilus' / 'registry'
    scripts.mkdir(parents=True); registry.mkdir(parents=True)
    for path in (scripts / '__init__.py', registry / '__init__.py', registry.parent / '__init__.py'):
        path.write_text('')
    shutil.copy(ROOT / 'scripts/backtest_audit_baseline.py', scripts)
    shutil.copy(ROOT / 'backend_nautilus/registry/adapter.py', registry)
    (scripts / 'sibling_helper.py').write_text(f'VALUE = {helper_value!r}\n')
    (scripts / 'run_backtest_nautilus.py').write_text(
        "import json, pathlib, sys\nfrom types import SimpleNamespace\n"
        "from sibling_helper import VALUE\nfrom backend_nautilus.registry.adapter import RegistryAdapter\n"
        "r = RegistryAdapter(); r.set('same', 1)\n"
        f"s = SimpleNamespace(cvd={cvd}, cvd_percentile=0, cvd_change=0, cvd_direction='', "
        "cvd_divergence='', cvd_divergence_bars_ago=0, cvd_divergence_strength=0, "
        "cvd_divergence_hidden='', cvd_divergence_hidden_bars_ago=0, "
        "cvd_divergence_hidden_strength=0, cvd_history=[])\n"
        "r.set_snapshot('5m', s)\n"
        "p = pathlib.Path(sys.argv[sys.argv.index('--output') + 1])\n"
        "(p / 'trades.json').write_text('[]'); (p / 'equity.json').write_text('[]')\n"
        "(p / 'metrics.json').write_text(json.dumps({'helper': VALUE}))\n")


@pytest.mark.parametrize('helper_changed,cvd_changed', [(True, False), (False, True)])
def test_tree_helper_and_snapshot_parity(tmp_path, helper_changed, cvd_changed):
    baseline, candidate = tmp_path / 'base', tmp_path / 'candidate'
    make_stub_tree(baseline, 'base', 0)
    make_stub_tree(candidate, 'changed' if helper_changed else 'base', 1 if cvd_changed else 0)
    out = tmp_path / 'out'
    argv = args(out)
    argv[1] = str(baseline)
    assert bench.main(argv + ['--candidate-tree', str(candidate), '--hash-registry']) == 1
    summary = json.loads((out / 'summary.json').read_text())
    assert summary['status'] == 'PARITY_FAIL'
    assert ('metrics.json' if helper_changed else 'registry') in summary['runs'][1]['differences']
    assert summary['runs'][0]['registry']['count'] == 12


@pytest.mark.parametrize('option', ['--catalog-dir', '--cache-dir', '--l2-manifest-path',
                                    '--l2-authority-path', '--data-dir', '--strategies-dir', '--data-quality-report'])
@pytest.mark.parametrize('equals', [False, True])
def test_relative_replay_paths_resolve_from_caller(tmp_path, monkeypatch, option, equals):
    baseline, candidate = tmp_path / 'base', tmp_path / 'candidate'
    make_stub_tree(baseline, 'same', 0)
    make_stub_tree(candidate, 'same', 0)
    for tree in (baseline, candidate):
        runner = tree / 'scripts/run_backtest_nautilus.py'
        with runner.open('a') as f:
            f.write("\narg = next((a.split('=', 1)[1] for a in sys.argv if a.startswith(" + repr(option + '=') + ")), None)\n"
                    "if arg is None: arg = sys.argv[sys.argv.index(" + repr(option) + ") + 1]\n"
                    "(p / 'metrics.json').write_text(json.dumps({'path': arg}))\n")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / 'out'
    extra = [option + '=relative/path'] if equals else [option, 'relative/path']
    argv = args(out); argv[1] = str(baseline)
    assert bench.main(argv + ['--candidate-tree', str(candidate), '--', *extra]) == 0
    for side in ('baseline', 'candidate'):
        metrics = json.loads((out / f'pair_0_{side}' / 'metrics.json').read_text())
        assert metrics['path'] == str(tmp_path / 'relative/path')


def test_abbreviated_path_rejected(tmp_path, capsys):
    out = tmp_path / 'out'
    with pytest.raises(SystemExit) as exc:
        bench.main(args(out) + ['--', '--catalog-d', 'relative'])
    assert exc.value.code == 2
    assert 'error:' in capsys.readouterr().err and not out.exists()


@fixture_required
def test_same_tree(tmp_path):
    out = tmp_path / 'out'
    assert bench.main(args(out) + ['--hash-registry', '--', *EXTRA]) == 0
    summary = json.loads((out / 'summary.json').read_text())
    assert summary['status'] == 'PARITY_OK'
    assert [r['side'] for r in summary['runs']] == ['baseline', 'candidate']
    assert summary['runs'][0]['registry'] == summary['runs'][1]['registry']


@fixture_required
def test_failure(tmp_path):
    out = tmp_path / 'out'
    assert bench.main(args(out, 'no_such_strategy_xyz') + ['--', *EXTRA]) == 1
    summary = json.loads((out / 'summary.json').read_text())
    assert summary['status'] == 'RUN_FAILED'
    assert summary['runs'][0]['error_tail']
    # A failed run must not produce timing aggregates that read like a speedup.
    assert summary['medians'] == {} and summary['paired_deltas'] == []
    assert summary['median_paired_delta_pct'] is None
