"""Behavioral checks for the isolated timing harness."""
import importlib.util
import json
import math
import subprocess
from datetime import datetime, timezone

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('measure_engine_ab', Path(__file__).with_name('measure_engine_ab.py'))
harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)


@pytest.fixture
def committed_repo(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    def git(*args):
        return subprocess.run(['git', '-C', str(repo), *args], check=True,
                              capture_output=True).stdout
    git('init', '-q')
    git('config', 'user.name', 'Test')
    git('config', 'user.email', 'test@example.invalid')
    (repo / 'source.txt').write_bytes(b'committed\x00data')
    (repo / 'other.txt').write_bytes(b'other')
    git('add', 'source.txt', 'other.txt')
    git('commit', '-qm', 'fixture')
    commit = git('rev-parse', 'HEAD').decode().strip()
    (repo / 'source.txt').write_bytes(b'working copy')
    return repo, commit


def test_read_committed_blob_ignores_working_copy(committed_repo):
    repo, commit = committed_repo
    assert harness.read_committed_blob(repo, commit, 'source.txt', {'source.txt'}) == b'committed\x00data'
    assert (repo / 'source.txt').read_bytes() == b'working copy'


@pytest.mark.parametrize('path', ['../source.txt', './source.txt', 'x/../source.txt',
                                  '/source.txt', 'C:/source.txt', 'x\\source.txt',
                                  'x//source.txt', '.env', 'x/.env.local', 'x/\x01'])
def test_read_committed_blob_rejects_unsafe_even_if_allowlisted(committed_repo, path):
    repo, commit = committed_repo
    with pytest.raises(ValueError):
        harness.read_committed_blob(repo, commit, path, {path})


def test_read_committed_blob_rejects_unlisted_and_invalid_commit(committed_repo):
    repo, commit = committed_repo
    with pytest.raises(ValueError):
        harness.read_committed_blob(repo, commit, 'other.txt', {'source.txt'})
    with pytest.raises(ValueError):
        harness.read_committed_blob(repo, 'HEAD', 'source.txt', {'source.txt'})


def test_read_committed_blob_rejects_non_files_and_literal_mismatch(committed_repo):
    repo, commit = committed_repo
    def git(*args):
        return subprocess.run(['git', '-C', str(repo), *args], check=True,
                              capture_output=True).stdout
    blob = git('hash-object', '-w', '--stdin')  # Empty blob for a synthetic symlink.
    git('update-index', '--add', '--cacheinfo', '120000', blob.decode().strip(), 'link')
    git('update-index', '--add', '--cacheinfo', '160000', commit, 'submodule')
    git('commit', '-qm', 'non-files')
    newer = git('rev-parse', 'HEAD').decode().strip()
    for path in ('link', 'submodule', 'source*', 'missing'):
        with pytest.raises(ValueError):
            harness.read_committed_blob(repo, newer, path, {path})
    with pytest.raises(ValueError):
        harness.read_committed_blob(repo, blob.decode().strip(), 'source.txt', {'source.txt'})


def invoke(*args):
    return subprocess.run([sys.executable, '-B', str(Path(__file__).with_name('measure_engine_ab.py')), *args],
                          capture_output=True, text=True)


def test_dry_run_plan_is_deterministic_and_side_effect_free():
    root = Path(__file__).resolve().parents[2]
    target = root / 'results/rust_engine/engine_ab_runs/dry-run-plan'
    assert not target.exists()
    before = set(target.parent.iterdir()) if target.parent.exists() else None
    a = invoke('--dry-run')
    b = invoke('--dry-run')
    assert a.returncode == b.returncode == 0
    assert a.stderr == b.stderr == ''
    assert a.stdout == b.stdout
    plan = json.loads(a.stdout)
    assert Path(plan['run_dir']) == target
    assert len(plan['runs']) == 8
    for workload in ('replay', 'cache'):
        runs = [r for r in plan['runs'] if r['workload'] == workload]
        assert [r['lane'] for r in runs] == ['OFF', 'ON', 'ON', 'OFF']
        for r in runs:
            assert r['env_unset'] == (['RTB_NATIVE_ENGINE'] if r['lane'] == 'OFF' else [])
            env = r['env_set']
            assert (len(env['RTB_NATIVE_ENGINE'].split(',')) == 27) if r['lane'] == 'ON' else env == {}
            command = r['command']
            assert Path(command[0]).is_absolute() and Path(command[1]).is_absolute()
            assert command[command.index('--from') + 1] == command[command.index('--to') + 1] == '2026-08-01'
            assert Path(command[command.index('--data-dir') + 1]) == root / 'results/rust_engine/pilot_input'
            key = '--output' if workload == 'replay' else '--cache-dir'
            assert Path(command[command.index(key) + 1]).parent == target
    assert len({r['command'][-1] for r in plan['runs']}) == 8
    assert not target.exists()
    assert (set(target.parent.iterdir()) if target.parent.exists() else None) == before


def test_dry_run_rejects_traversal_and_existing_target(tmp_path):
    # Copy only the CLI to an isolated repository-shaped tree.
    script = tmp_path / 'results/rust_engine/measure_engine_ab.py'
    script.parent.mkdir(parents=True)
    script.write_bytes(Path(__file__).with_name('measure_engine_ab.py').read_bytes())
    existing = script.parent / 'engine_ab_runs/existing'
    existing.mkdir(parents=True)
    for run_id in ('../escape', 'existing'):
        result = subprocess.run([sys.executable, '-B', str(script), '--dry-run', '--run-id', run_id], capture_output=True, text=True)
        assert result.returncode == 2
        assert result.stdout == ''
        assert result.stderr
    assert list(existing.iterdir()) == []
    assert not (script.parent / 'escape').exists()


def test_actual_execution_stays_fail_closed():
    result = invoke()
    assert result.returncode == 2
    assert result.stdout == ''
    assert 'Harness incomplete' in result.stderr


def test_execute_fails_closed_until_source_isolation_is_proven(tmp_path):
    script = tmp_path / 'results/rust_engine/measure_engine_ab.py'
    script.parent.mkdir(parents=True)
    script.write_bytes(Path(__file__).with_name('measure_engine_ab.py').read_bytes())
    result = subprocess.run([sys.executable, '-B', str(script), '--execute', '--run-id', 'isolated'],
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert result.stdout == ''
    assert 'source isolation' in result.stderr
    assert not (script.parent / 'engine_ab_runs').exists()


def cache_fixture(path, code_hash, *, mutate=None):
    day = '2026-08-01'
    start = int(datetime(2026, 8, 1, tzinfo=timezone.utc).timestamp() * 1000)
    key = CacheKey(day, 'BTCUSDT', code_hash, 'plan', 'compat_fixed_slippage', engine_order_hash='order')
    snapshots = [RegistrySnapshot(start + i * 300_000, {'price': 1.0, 'optional': None},
                                  {'day': day, 'boundary': '5m_bar_close', 'values_post_htf': {'nested': [1.0, None]}})
                 for i in range(288)]
    if mutate:
        mutate(snapshots)
    CacheStorage(path).save(DayCache(key, snapshots, total_ticks=100))
    return key


def test_cache_comparison_accepts_semantics_with_distinct_identity(tmp_path):
    off, on = tmp_path / 'off', tmp_path / 'on'
    off_key, on_key = cache_fixture(off, 'offhash'), cache_fixture(on, 'onhash')
    harness.compare_cache_day(off, off_key, on, on_key)


@pytest.mark.parametrize('mutate', [
    lambda s: s.pop(100),
    lambda s: setattr(s[100], 'timestamp_ms', s[100].timestamp_ms + 1),
    lambda s: s[100].values.update(price=math.nextafter(1.0, 2.0)),
    lambda s: s[100].values.update(optional=0),
    lambda s: s[100].values.update(price=1),
    lambda s: s[100].metadata.update(day='2026-08-02'),
    lambda s: s[100].values.pop('optional'),
    lambda s: s[100].metadata['values_post_htf']['nested'].__setitem__(0, -0.0),
    lambda s: s.clear(),
])
def test_cache_comparison_rejects_snapshot_drift(tmp_path, mutate):
    off, on = tmp_path / 'off', tmp_path / 'on'
    off_key, on_key = cache_fixture(off, 'offhash'), cache_fixture(on, 'onhash', mutate=mutate)
    with pytest.raises(ValueError):
        harness.compare_cache_day(off, off_key, on, on_key)


def test_cache_comparison_rejects_identically_truncated_days(tmp_path):
    off, on = tmp_path / 'off', tmp_path / 'on'
    mutate = lambda s: s.pop()
    off_key, on_key = cache_fixture(off, 'offhash', mutate=mutate), cache_fixture(on, 'onhash', mutate=mutate)
    with pytest.raises(ValueError):
        harness.compare_cache_day(off, off_key, on, on_key)


def test_cache_comparison_rejects_missing_invalid_and_wrong_day(tmp_path):
    off, on = tmp_path / 'off', tmp_path / 'on'
    off_key, on_key = cache_fixture(off, 'offhash'), cache_fixture(on, 'onhash')
    wrong_key = CacheKey('2026-08-02', 'BTCUSDT', 'onhash', 'plan', 'compat_fixed_slippage', engine_order_hash='order')
    with pytest.raises(ValueError):
        harness.compare_cache_day(off, off_key, on, wrong_key)
    (on / on_key.file_name()).write_bytes(b'truncated')
    with pytest.raises(ValueError):
        harness.compare_cache_day(off, off_key, on, on_key)
    with pytest.raises(ValueError):
        harness.compare_cache_day(off, off_key, tmp_path / 'missing', on_key)
    assert not (tmp_path / 'missing').exists()


def write_replay(path, metrics, trades, equity):
    path.mkdir()
    for name, value in [('metrics', metrics), ('trades', trades), ('equity', equity)]:
        (path / (name + '.json')).write_text(json.dumps(value), encoding='utf-8')


def test_replay_comparison_checks_trades_and_equity_even_when_metrics_match(tmp_path):
    off, on = tmp_path / 'off', tmp_path / 'on'
    write_replay(off, {'pnl': 1, 'indicator_engine': 'off'}, [{'price': 1}], [{'equity': 501}])
    write_replay(on, {'pnl': 1, 'indicator_engine': 'on'}, [{'price': 1}], [{'equity': 501}])
    harness.compare_replay(off, on)
    (on / 'trades.json').write_text('[{"price": 2}]', encoding='utf-8')
    with pytest.raises(ValueError, match='trades'):
        harness.compare_replay(off, on)
    (on / 'trades.json').write_text('[{"price": 1}]', encoding='utf-8')
    (on / 'equity.json').write_text('[{"equity": 502}]', encoding='utf-8')
    with pytest.raises(ValueError, match='equity'):
        harness.compare_replay(off, on)


def test_replay_comparison_rejects_metric_difference_and_missing_companion(tmp_path):
    off, on = tmp_path / 'off', tmp_path / 'on'
    write_replay(off, {'pnl': 1}, [], [])
    write_replay(on, {'pnl': 2}, [], [])
    with pytest.raises(ValueError, match='metrics'):
        harness.compare_replay(off, on)
    (on / 'metrics.json').write_text('{"pnl": 1}', encoding='utf-8')
    (on / 'trades.json').unlink()
    with pytest.raises(ValueError, match='trades'):
        harness.compare_replay(off, on)
