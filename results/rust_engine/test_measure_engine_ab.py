"""Behavioral checks for the isolated timing harness."""
import importlib.util
import hashlib
import os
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


@pytest.fixture
def staging_input(committed_repo):
    repo, _ = committed_repo
    artifact = repo / 'native' / 'engine.bin'
    artifact.parent.mkdir()
    artifact.write_bytes(b'pinned artifact')
    subprocess.run(['git', '-C', str(repo), 'add', 'native/engine.bin'], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(repo), 'commit', '-qm', 'artifact'], check=True, capture_output=True)
    commit = subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'], check=True, capture_output=True).stdout.decode().strip()
    artifact.write_bytes(b'dirty artifact')
    blobs = {'source.txt': b'committed\x00data', 'native/engine.bin': b'pinned artifact'}
    digests = {name: hashlib.sha256(data).hexdigest() for name, data in blobs.items()}
    return repo, commit, blobs, digests


def test_held_stage_context_keeps_sources_readable_and_immutable(tmp_path, staging_input):
    repo, commit, blobs, digests = staging_input
    dest = tmp_path / 'stage'
    with harness.held_stage_sources(repo, commit, list(blobs), dest, digests, trusted_root=tmp_path) as manifest:
        assert manifest == digests
        assert (dest / 'source.txt').read_bytes() == blobs['source.txt']
        with pytest.raises(OSError):
            (dest / 'source.txt').write_bytes(b'changed')
    assert (dest / 'source.txt').read_bytes() == blobs['source.txt']


@pytest.fixture
def startup_fixture(committed_repo):
    repo, _ = committed_repo
    source = ("import hashlib, json, pathlib, sys\n"
              "p = pathlib.Path(__file__).resolve()\n"
              "print(json.dumps({'source': str(p), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}))\n"
              "(pathlib.Path(sys.argv[1]) / 'marker').write_bytes(b'fixture marker')\n").encode()
    (repo / 'probe.py').write_bytes(source)
    subprocess.run(['git', '-C', str(repo), 'add', 'probe.py'], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(repo), 'commit', '-qm', 'probe fixture'], check=True, capture_output=True)
    commit = subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'], check=True, capture_output=True).stdout.decode().strip()
    return repo, commit, hashlib.sha256(source).hexdigest()


def run_fixture_probe(tmp_path, startup_fixture, digest):
    # Test-only registered interpreter: the exact interpreter running this pytest.
    from results.rust_engine import win_scratch
    repo, commit, _ = startup_fixture
    root = tmp_path / 'private'
    root.mkdir()
    stage = root / 'source'
    output = root / 'output'
    with harness.held_stage_sources(repo, commit, ['probe.py'], stage,
                                    {'probe.py': digest}, trusted_root=root) as manifest:
        if manifest != {'probe.py': digest}:
            raise ValueError('invalid manifest')
        with win_scratch.open_scratch_root(str(root)) as parent:
            with win_scratch.create_child_directory(parent, 'output'):
                env = {'SystemRoot': os.environ['SystemRoot']}
                result = subprocess.run([sys.executable, '-I', '-S', '-B', str(stage / 'probe.py'), str(output)],
                                        cwd=output, env=env, capture_output=True, text=True, timeout=30)
                assert result.returncode == 0
                assert result.stderr == ''
                assert result.stdout == json.dumps({'source': str((stage / 'probe.py').resolve()), 'sha256': digest}) + '\n'
                assert (output / 'marker').read_bytes() == b'fixture marker'
                return result


def test_real_fixture_child_uses_held_committed_source(tmp_path, startup_fixture):
    result = run_fixture_probe(tmp_path, startup_fixture, startup_fixture[2])
    assert result.returncode == 0


def test_invalid_manifest_prevents_fixture_child(tmp_path, startup_fixture, monkeypatch):
    run = subprocess.run
    launched = []
    def monitor(args, **kwargs):
        if args[0] == sys.executable:
            launched.append(args)
        return run(args, **kwargs)
    monkeypatch.setattr(subprocess, 'run', monitor)
    with pytest.raises(ValueError, match='digest mismatch'):
        run_fixture_probe(tmp_path, startup_fixture, '0' * 64)
    assert launched == []
    assert not (tmp_path / 'private' / 'output').exists()


def test_stage_sources_pins_committed_inputs_and_artifact(tmp_path, staging_input):
    repo, commit, blobs, digests = staging_input
    dest = tmp_path / 'stage'
    assert harness.stage_sources(repo, commit, list(blobs), dest, digests, trusted_root=tmp_path) == digests
    for name, content in blobs.items():
        assert (dest / name).read_bytes() == content
    assert (repo / 'native/engine.bin').read_bytes() == b'dirty artifact'


def test_stage_uses_handle_relative_writes_and_verification(tmp_path, staging_input, monkeypatch):
    from results.rust_engine import win_scratch
    repo, commit, blobs, digests = staging_input
    dest = tmp_path / 'stage'
    calls = []
    original_open = win_scratch.create_child_file

    def record(*args, **kwargs):
        calls.append(args[1])
        return original_open(*args, **kwargs)

    monkeypatch.setattr(win_scratch, 'create_child_file', record)
    original = Path.open
    def reject_staged_path(path, *args, **kwargs):
        if path == dest or dest in path.parents:
            pytest.fail('staged file reopened by path')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', reject_staged_path)
    assert harness.stage_sources(repo, commit, list(blobs), dest, digests, trusted_root=tmp_path) == digests
    assert sorted(calls) == ['engine.bin', 'source.txt']


def test_stage_rejects_bad_handle_readback(tmp_path, staging_input, monkeypatch):
    from contextlib import contextmanager
    from results.rust_engine import win_scratch
    repo, commit, blobs, digests = staging_input
    real = win_scratch.create_child_file

    @contextmanager
    def corrupt_read(*args):
        with real(*args) as stream:
            class Wrapper:
                def __getattr__(self, name):
                    return getattr(stream, name)
                def read(self):
                    return b'wrong bytes'
            yield Wrapper()

    monkeypatch.setattr(win_scratch, 'create_child_file', corrupt_read)
    with pytest.raises(ValueError, match='staged blob digest mismatch'):
        harness.stage_sources(repo, commit, list(blobs), tmp_path / 'stage', digests, trusted_root=tmp_path)


@pytest.mark.parametrize('case', ['mismatch', 'malformed', 'missing', 'extra', 'unsafe', 'existing', 'equal', 'outside'])
def test_stage_sources_rejects_before_writes(tmp_path, staging_input, case):
    repo, commit, blobs, digests = staging_input
    paths = list(blobs)
    dest = tmp_path / 'stage'
    if case == 'mismatch':
        digests['native/engine.bin'] = '0' * 64
    elif case == 'malformed':
        digests['native/engine.bin'] = 'bad'
    elif case == 'missing':
        digests.pop('native/engine.bin')
    elif case == 'extra':
        digests['other.txt'] = '0' * 64
    elif case == 'unsafe':
        paths.append('../escape')
        digests['../escape'] = '0' * 64
    elif case == 'existing':
        dest.mkdir()
        (dest / 'sentinel').write_bytes(b'unchanged')
    elif case == 'equal':
        dest = tmp_path
    elif case == 'outside':
        dest = tmp_path.parent / (tmp_path.name + '-outside')
    with pytest.raises((ValueError, FileExistsError)):
        harness.stage_sources(repo, commit, paths, dest, digests, trusted_root=tmp_path)
    if case == 'existing':
        assert sorted(p.name for p in dest.iterdir()) == ['sentinel']
        assert (dest / 'sentinel').read_bytes() == b'unchanged'
    elif case not in ('equal',):
        assert not dest.exists()


def test_stage_sources_rejects_linked_ancestor(tmp_path, staging_input):
    repo, commit, blobs, digests = staging_input
    target = tmp_path / 'real'
    target.mkdir()
    link = tmp_path / 'linked'
    if os.name == 'nt':
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError):
        harness.stage_sources(repo, commit, list(blobs), link / 'stage', digests, trusted_root=tmp_path)
    assert not (target / 'stage').exists()
    with pytest.raises(ValueError):
        harness.stage_sources(repo, commit, list(blobs), link / 'stage', digests, trusted_root=link)
    assert not (target / 'stage').exists()


def test_committed_cli_help_in_private_stage(tmp_path, request):
    commit = '075f35fec5c804a6da3bddedda570252b76aa510'
    repo = Path(__file__).resolve().parents[2]
    paths = [
        'scripts/run_backtest_nautilus.py', 'scripts/build_cache_nautilus.py',
        'backend_nautilus/__init__.py', 'backend_nautilus/signals/__init__.py',
        'backend_nautilus/signals/models.py', 'backend_nautilus/api/__init__.py',
        'backend_nautilus/api/fresh_run_artifacts.py',
        'backend_nautilus/backtest/__init__.py',
        'backend_nautilus/backtest/cache_build_core.py',
        'backend_nautilus/backtest/actor_planner.py', 'backend_nautilus/backtest/cache.py',
        'backend/__init__.py', 'backend/generator/__init__.py',
        'backend/generator/screening_priority.py',
    ]
    blobs = {p: harness.read_committed_blob(repo, commit, p, paths) for p in paths}
    digests = {p: hashlib.sha256(b).hexdigest() for p, b in blobs.items()}
    root = tmp_path / 'private'
    root.mkdir()
    stage = root / 'source'
    cwd = root / 'cwd'
    cwd.mkdir()
    wrapper = '''import hashlib, importlib.abc, importlib.machinery, json, pathlib, runpy, sys
stage = pathlib.Path(sys.argv[1]).resolve()
script = stage / sys.argv[2]
class FirstPartyGuard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] not in ('backend', 'backend_nautilus'):
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None or spec.origin is None or not pathlib.Path(spec.origin).resolve().is_relative_to(stage):
            raise ModuleNotFoundError('first-party import outside staged sources: ' + fullname, name=fullname)
        return spec
sys.meta_path.insert(0, FirstPartyGuard())
sys.argv = [str(script), '--help']
try:
    runpy.run_path(str(script), run_name='__main__')
finally:
    files = {str(pathlib.Path(m.__file__).resolve()) for m in list(sys.modules.values())
             if getattr(m, '__file__', None) and pathlib.Path(m.__file__).resolve().is_relative_to(stage)}
    files.add(str(script.resolve()))
    print('PROVENANCE=' + json.dumps({pathlib.Path(p).relative_to(stage).as_posix(): hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest() for p in sorted(files)}, sort_keys=True), file=sys.stderr)
'''
    with harness.held_stage_sources(repo, commit, paths, stage, digests, trusted_root=root):
        for script, option in [('scripts/run_backtest_nautilus.py', '--execution-mode'),
                               ('scripts/build_cache_nautilus.py', '--no-checkpoint')]:
            env = {'SystemRoot': os.environ['SystemRoot']}
            result = subprocess.run([sys.executable, '-I', '-B', '-c', wrapper, str(stage), script],
                                    cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
            assert result.returncode == 0, (script, result.returncode, result.stdout, result.stderr)
            assert option in result.stdout
            lines = result.stderr.splitlines()
            assert len(lines) == 1 and lines[0].startswith('PROVENANCE=')
            provenance = json.loads(lines[0].removeprefix('PROVENANCE='))
            assert provenance[script] == digests[script]
            assert all(digests.get(p) == digest for p, digest in provenance.items())
            reporter = request.config.pluginmanager.get_plugin('terminalreporter')
            reporter.write_line(f'CLI_HELP commit={commit} script={script} rc={result.returncode} option={option} provenance={json.dumps(provenance, sort_keys=True)}')


def invoke(*args):
    return subprocess.run([sys.executable, '-B', str(Path(__file__).with_name('measure_engine_ab.py')), *args],
                          capture_output=True, text=True)


def test_dry_run_plan_is_deterministic_and_side_effect_free(tmp_path):
    root = tmp_path
    script = root / 'results/rust_engine/measure_engine_ab.py'
    script.parent.mkdir(parents=True)
    script.write_bytes(Path(__file__).with_name('measure_engine_ab.py').read_bytes())
    target = root / 'results/rust_engine/engine_ab_runs/dry-run-plan'
    assert not target.exists()
    before = set(target.parent.iterdir()) if target.parent.exists() else None
    a = subprocess.run([sys.executable, '-B', str(script), '--dry-run'], capture_output=True, text=True)
    b = subprocess.run([sys.executable, '-B', str(script), '--dry-run'], capture_output=True, text=True)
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
