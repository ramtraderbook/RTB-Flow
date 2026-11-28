import sys
import pytest
from types import SimpleNamespace
from scripts.profile_cache_build import timed
from scripts import profile_cache_build as profiler


def test_timed_preserves_result_arguments_and_exception():
    measurements = {}
    result = object()
    error = ValueError('same instance')
    calls = []

    def target(*args, **kwargs):
        calls.append((args, kwargs))
        if kwargs.get('fail'):
            raise error
        return result

    wrapped = timed(target, measurements, 'target')
    assert wrapped(1, value=2) is result
    try:
        wrapped(3, fail=True)
    except ValueError as caught:
        assert caught is error
    else:
        raise AssertionError('exception was swallowed')
    assert calls == [((1,), {'value': 2}), ((3,), {'fail': True})]
    assert measurements['target']['calls'] == 2
    assert measurements['target']['inclusive_ns'] >= 0


def test_directory_guards_reject_data_and_nonempty_build(tmp_path):
    data = tmp_path / 'data'
    data.mkdir()
    with pytest.raises(ValueError):
        profiler.validate_cache_dir(data / 'cache', data, tmp_path, False)
    cache = tmp_path / 'cache'
    cache.mkdir()
    (cache / 'existing').write_text('x')
    with pytest.raises(ValueError):
        profiler.validate_cache_dir(cache, data, tmp_path, False)
    profiler.validate_cache_dir(cache, data, tmp_path, True)


@pytest.mark.parametrize('failure', [None, RuntimeError('failure'), SystemExit(7)])
def test_patch_context_restores_on_all_exits(failure):
    def original(value):
        return value
    module = SimpleNamespace(call=original)
    measurements = {}
    def exercise():
        with profiler.patch_timings([(module, 'call', 'call')], measurements):
            assert module.call(4) == 4
            if failure is not None:
                raise failure
    if failure is None:
        exercise()
    else:
        with pytest.raises(type(failure)) as caught:
            exercise()
        assert caught.value is failure
    assert module.call is original
    assert measurements['call']['calls'] == 1


def test_load_and_invoke_builder(tmp_path):
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    (scripts / 'build_cache_nautilus.py').write_text(
        'import sys\nseen = None\ndef main():\n global seen\n seen = sys.argv[:]\n raise SystemExit(7)\n'
    )
    before = sys.argv
    builder = profiler.load_builder(tmp_path)
    code = profiler.invoke_builder(builder, '2026-02-02', '2026-02-06', 'data', 'cache')
    assert code == 7
    assert builder.seen[1:] == ['--from', '2026-02-02', '--to', '2026-02-06', '--data-dir', 'data', '--cache-dir', 'cache', '--workers', '1']
    assert sys.argv is before


def test_invoke_installs_targets_and_restores():
    def replay(): return object()
    builder = SimpleNamespace(replay_one_day=replay)
    def main():
        builder.replay_one_day()
        raise SystemExit(3)
    builder.main = main
    measurements = {}
    code = profiler.invoke_builder(builder, 'a', 'b', 'data', 'cache', targets=[(builder, 'replay_one_day', 'replay_one_day')], measurements=measurements)
    assert code == 3
    assert measurements['replay_one_day']['calls'] == 1
    assert builder.replay_one_day is replay


def test_real_target_list_records_and_restores():
    def call(*args, **kwargs): return 42
    builder = SimpleNamespace(replay_one_day=call, _chunk_fully_cached_with_matching_warmup=call)
    catalog = SimpleNamespace(trade_ticks_from_df=call, bars_from_df=call)
    class Frame:
        sort_values = staticmethod(call)
    pandas = SimpleNamespace(read_parquet=call, DataFrame=Frame)
    class Storage:
        save = staticmethod(call)
    checkpoint = SimpleNamespace(write_checkpoint=call, capture_state=call)
    targets = profiler.profile_targets(builder, catalog, pandas, Storage, checkpoint)
    originals = [(owner, name, getattr(owner, name)) for owner, name, _ in targets]
    timings = {}
    with profiler.patch_timings(targets, timings):
        for owner, name, _ in targets:
            assert getattr(owner, name)([]) == 42
    assert len(timings) == 9
    assert all(item['calls'] == 1 and item['inclusive_ns'] >= 0 for item in timings.values())
    assert all(getattr(owner, name) is original for owner, name, original in originals)


def test_process_memory_reports_windows_counters():
    import os
    memory = profiler.process_memory()
    assert set(memory) == {'peak_working_set', 'page_faults'}
    if os.name == 'nt':
        assert isinstance(memory['peak_working_set'], int)
        assert isinstance(memory['page_faults'], int)
    else:
        assert memory['peak_working_set'] is None
        assert memory['page_faults'] is None


def test_collect_metadata_reads_window_parquet(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    data = tmp_path / 'data' / 'btcusdt' / 'aggTrades'
    data.mkdir(parents=True)
    file = data / '2026-02-02.parquet'
    pq.write_table(pa.table({'timestamp': [1, 2]}), file)
    pq.write_table(pa.table({'timestamp': [3]}), data / '2026-02-07.parquet')
    cache = tmp_path / 'cache'
    cache.mkdir()
    (cache / 'result').write_bytes(b'abc')
    args = SimpleNamespace(date_from='2026-02-02', date_to='2026-02-06', data_dir=str(tmp_path / 'data'), source_root=str(tmp_path / 'source'))
    metadata = profiler.collect_metadata(args, cache)
    assert metadata['source_ticks'] == 2
    assert metadata['bytes_read'] == file.stat().st_size
    assert metadata['bytes_written'] == 3
    assert 'code_hash' in metadata['hashes']
    assert 'python' in metadata['environment']


def test_run_profile_writes_baseline_with_fake_builder(monkeypatch, tmp_path):
    import json
    args = SimpleNamespace(date_from='2026-02-02', date_to='2026-02-06', data_dir=str(tmp_path / 'data'), out_dir=str(tmp_path / 'out'), run_id='run', source_root=str(tmp_path / 'source'), cache_dir=str(tmp_path / 'cache'), skip_pass=False)
    args.cache_dir = None
    cache = tmp_path / 'rtb_pr0_test'
    cache.mkdir()
    monkeypatch.setattr(profiler.tempfile, 'mkdtemp', lambda **kw: str(cache))
    monkeypatch.setattr(profiler, 'source_hashes', lambda: {'code_hash': 'fake'})
    builder = SimpleNamespace(main=lambda: (cache / 'day.pkl.gz').write_bytes(b'x' * 7))
    monkeypatch.setattr(profiler, 'pin_source_root', lambda root: None)
    monkeypatch.setattr(profiler, 'load_builder', lambda root: builder)
    monkeypatch.setattr(profiler, 'collect_targets', lambda module: [])
    monkeypatch.setattr(profiler, 'collect_metadata', lambda args, cache: {'hashes': {'code_hash': 'fake'}, 'source_ticks': 0, 'bytes_read': 0, 'bytes_written': 0, 'environment': {}})
    assert profiler.run_profile(args) == 0
    report = json.loads((tmp_path / 'out' / 'run' / 'baseline.json').read_text())
    assert report['builder_exit_code'] == 0
    assert report['hashes']['code_hash'] == 'fake'
    # bytes written are measured AFTER the build, not before it
    assert report['bytes_written'] > 7  # includes the ownership marker
    assert 'builder_import_ns' in report and 'peak_working_set' in report


@pytest.mark.parametrize('run_id', ['..', '../escape', '/absolute', 'CON', 'nul.txt', 'COM1.log', 'name.', 'name '])
def test_run_id_rejected_before_builder(tmp_path, run_id):
    args = SimpleNamespace(run_id=run_id, cache_dir=None, skip_pass=False, out_dir=tmp_path / 'out', data_dir=tmp_path / 'data', source_root=tmp_path)
    with pytest.raises(ValueError):
        profiler.run_profile(args)


def test_resolved_data_link_is_protected(tmp_path):
    data_target = tmp_path / 'target'
    data_target.mkdir()
    source = tmp_path / 'source'
    source.mkdir()
    try:
        (source / 'data').symlink_to(data_target, target_is_directory=True)
    except OSError:
        pytest.skip('directory links unavailable')
    cache = data_target / 'cache'
    cache.mkdir()
    with pytest.raises(ValueError):
        profiler.validate_cache_dir(cache, tmp_path / 'fixture', source, False)


def test_skip_without_marker_refused(tmp_path, monkeypatch):
    cache = tmp_path / 'rtb_pr0_missing'
    cache.mkdir()
    (cache / 'existing').write_text('x')
    args = SimpleNamespace(run_id='run', cache_dir=cache, skip_pass=True, out_dir=tmp_path / 'out', data_dir=tmp_path / 'data', source_root=tmp_path, date_from='a', date_to='b')
    monkeypatch.setattr(profiler, 'pin_source_root', lambda root: None)
    monkeypatch.setattr(profiler, 'source_hashes', lambda: {'code_hash': 'fake'})
    with pytest.raises(ValueError):
        profiler.run_profile(args)


@pytest.mark.parametrize('field', ['from', 'to', 'code_hash'])
def test_skip_marker_mismatch_refused(tmp_path, monkeypatch, field):
    import json
    monkeypatch.setattr(profiler.tempfile, 'gettempdir', lambda: str(tmp_path))
    cache = tmp_path / 'rtb_pr0_cache'
    cache.mkdir()
    marker = {'from': 'a', 'to': 'b', 'code_hash': 'fake'}
    marker[field] = 'different'
    (cache / '.rtb_profile_cache.json').write_text(json.dumps(marker))
    args = SimpleNamespace(run_id='run', cache_dir=cache, skip_pass=True, out_dir=tmp_path / 'out', data_dir=tmp_path / 'data', source_root=tmp_path, date_from='a', date_to='b')
    monkeypatch.setattr(profiler, 'pin_source_root', lambda root: None)
    monkeypatch.setattr(profiler, 'source_hashes', lambda: {'code_hash': 'fake'})
    with pytest.raises(ValueError, match='marker mismatch'):
        profiler.run_profile(args)


def test_skip_replay_invalidates_report(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(profiler.tempfile, 'gettempdir', lambda: str(tmp_path))
    cache = tmp_path / 'rtb_pr0_cache'
    cache.mkdir()
    (cache / '.rtb_profile_cache.json').write_text(json.dumps({'from': 'a', 'to': 'b', 'code_hash': 'fake'}))
    args = SimpleNamespace(run_id='run', cache_dir=cache, skip_pass=True, out_dir=tmp_path / 'out', data_dir=tmp_path / 'data', source_root=tmp_path, date_from='a', date_to='b')
    builder = SimpleNamespace(replay_one_day=lambda: None)
    builder.main = lambda: builder.replay_one_day()
    monkeypatch.setattr(profiler, 'pin_source_root', lambda root: None)
    monkeypatch.setattr(profiler, 'source_hashes', lambda: {'code_hash': 'fake'})
    monkeypatch.setattr(profiler, 'load_builder', lambda root: builder)
    monkeypatch.setattr(profiler, 'collect_targets', lambda module: [(module, 'replay_one_day', 'replay_one_day')])
    monkeypatch.setattr(profiler, 'collect_metadata', lambda args, cache: {'hashes': {'code_hash': 'fake'}, 'source_ticks': 0, 'bytes_read': 0, 'bytes_written': 0, 'environment': {}})
    assert profiler.run_profile(args) != 0
    report = json.loads((tmp_path / 'out' / 'run' / 'skip_pass_1.json').read_text())
    assert report['skip_pass_valid'] is False
    assert isinstance(report['process_cpu_ns'], int) and report['process_cpu_ns'] >= 0


def test_checkout_data_junction_refused(tmp_path):
    import os
    import subprocess
    if os.name != 'nt':
        pytest.skip('Windows junction test')
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    source.mkdir()
    target.mkdir()
    link = source / 'data'
    result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)], capture_output=True)
    if result.returncode:
        pytest.skip('junction creation unavailable')
    (target / 'cache').mkdir()
    with pytest.raises(ValueError, match='inside data'):
        profiler.validate_cache_dir(link / 'cache', tmp_path / 'fixture', source, False)


def test_pin_source_root_refuses_a_different_package(tmp_path, monkeypatch):
    import sys
    monkeypatch.setattr(sys, 'path', list(sys.path))
    with pytest.raises(RuntimeError, match='not from source root'):
        profiler.pin_source_root(tmp_path)


def test_cli_dispatches_build_and_skip(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(profiler, 'run_profile', lambda args: calls.append(args) or 0)
    common = ['--from', '2026-02-02', '--to', '2026-02-06', '--data-dir', str(tmp_path / 'data'), '--out-dir', str(tmp_path / 'out'), '--run-id', 'test']
    assert profiler.main(common) == 0
    assert calls[-1].skip_pass is False
    assert profiler.main(common + ['--skip-pass', '--cache-dir', str(tmp_path / 'cache')]) == 0
    assert calls[-1].skip_pass is True


def test_report_schema_and_json(tmp_path):
    import json
    timings = {'replay_one_day': {'calls': 1, 'inclusive_ns': 100}, 'trade_ticks_from_df': {'calls': 1, 'inclusive_ns': 20}, 'bars_from_df': {'calls': 1, 'inclusive_ns': 30}}
    report = profiler.make_report(timings, 3, ['builder'], {'code_hash': 'abc'}, 1000, 10, 5, 7)
    output = tmp_path / 'baseline.json'
    profiler.write_report(output, report)
    loaded = json.loads(output.read_text())
    assert loaded['engine_time_derived_ns'] == 50
    assert loaded['timings']['replay_one_day']['inclusive_ns'] == 100
    assert loaded['builder_exit_code'] == 3
    assert loaded['hashes']['code_hash'] == 'abc'
    assert loaded['source_ticks'] == 10
    assert loaded['bytes_read'] == 5 and loaded['bytes_written'] == 7
    assert 'instrumentation_limitations' in loaded


def test_patch_timings_preserves_descriptors_and_inheritance():
    class Base:
        @staticmethod
        def static(value):
            return value

        @classmethod
        def cls(cls):
            return cls

    class Child(Base):
        pass

    timings = {}
    with profiler.patch_timings([(Child, 'static', 'static'), (Child, 'cls', 'cls')], timings):
        assert Child().static(3) == 3
        assert Child.cls() is Child
    assert 'static' not in vars(Child)
    assert 'cls' not in vars(Child)
    assert timings['static']['calls'] == timings['cls']['calls'] == 1


def test_replayed_tick_report_and_scopes():
    measurements = {}
    class Catalog:
        @staticmethod
        def trade(df):
            return df
    with profiler.patch_timings([(Catalog, 'trade', 'trade_ticks_from_df')], measurements):
        Catalog.trade([1, 2, 3])
        Catalog.trade([4, 5])
    report = profiler.make_report(measurements, 0, [], {}, 1000000000, 100, 1, 2)
    assert report['replayed_ticks'] == 5
    assert report['ticks_per_second'] == 5
    assert report['bytes_read_scope'] == 'window aggTrades parquet sizes only'
    assert report['bytes_written_scope'] == 'final cache dir footprint'
    assert 'exclusive_ns' not in report['timings']['trade_ticks_from_df']


def test_load_builder_restores_module_entry(tmp_path, monkeypatch):
    import sys
    sentinel = object()
    monkeypatch.setitem(sys.modules, '_rtb_profiled_builder', sentinel)
    (tmp_path / 'scripts').mkdir()
    (tmp_path / 'scripts' / 'build_cache_nautilus.py').write_text('def main(): pass\n')
    profiler.load_builder(tmp_path)
    assert sys.modules['_rtb_profiled_builder'] is sentinel


def test_metadata_archive_identity_and_exact_files(tmp_path, monkeypatch):
    import pyarrow.parquet as parquet
    root = tmp_path / 'btcusdt' / 'aggTrades'
    root.mkdir(parents=True)
    (root / '2026-02-02.parquet').write_bytes(b'abc')
    (root / '2026-02-02-copy.parquet').write_bytes(b'ignore')
    (root / 'backup').mkdir()
    (root / 'backup' / '2026-02-02.parquet').write_bytes(b'ignore')
    monkeypatch.setattr(parquet, 'ParquetFile', lambda p: SimpleNamespace(metadata=SimpleNamespace(num_rows=7)))
    monkeypatch.setattr(profiler, 'source_hashes', lambda: {})
    args = SimpleNamespace(data_dir=tmp_path, source_root=tmp_path, date_from='2026-02-02', date_to='2026-02-02', source_commit='archive')
    monkeypatch.setattr(profiler.subprocess, 'run', lambda *a, **k: (_ for _ in ()).throw(AssertionError('must not call git')))
    result = profiler.collect_metadata(args, tmp_path)
    assert result['environment']['git_head'] == 'archive'
    assert result['source_ticks'] == 7 and result['bytes_read'] == 3


def test_metadata_rejects_enclosing_git_root(tmp_path, monkeypatch):
    monkeypatch.setattr(profiler, 'source_hashes', lambda: {})
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout=str(tmp_path.parent))
    monkeypatch.setattr(profiler.subprocess, 'run', run)
    args = SimpleNamespace(data_dir=tmp_path, source_root=tmp_path, date_from='a', date_to='b', source_commit=None)
    assert profiler.collect_metadata(args, tmp_path)['environment']['git_head'] is None
    assert len(calls) == 1 and calls[0][-1] == '--show-toplevel'


def test_profile_restores_path_on_success_and_failure(monkeypatch):
    import sys
    original = sys.path[:]
    def fake(args):
        sys.path.insert(0, 'temporary-root')
        if args:
            raise ValueError('failed')
        return 0
    monkeypatch.setattr(profiler, '_run_profile', fake)
    assert profiler.run_profile(False) == 0
    assert sys.path == original
    with pytest.raises(ValueError):
        profiler.run_profile(True)
    assert sys.path == original


def test_residual_schema():
    timings = {'replay_one_day': {'inclusive_ns': 100}, 'trade_ticks_from_df': {'inclusive_ns': 20}, 'bars_from_df': {'inclusive_ns': 30}}
    assert profiler.engine_residual(timings) == 50


def test_load_builder_supports_module_level_dataclasses(tmp_path):
    # Regression: the real builder defines @dataclass classes at import time,
    # which require the module to be registered in sys.modules.
    (tmp_path / 'scripts').mkdir()
    (tmp_path / 'scripts' / 'build_cache_nautilus.py').write_text(
        'from dataclasses import dataclass\n@dataclass(eq=False)\nclass R:\n    x: int = 0\ndef main():\n    return R().x\n',
        encoding='utf-8')
    module = profiler.load_builder(tmp_path)
    assert module.main() == 0


@pytest.mark.parametrize('artifact', ['.rtb_profile_cache.json', 'day.pkl.gz', '_checkpoints'])
def test_output_inside_other_cache_refused(tmp_path, artifact):
    cache = tmp_path / 'other'
    cache.mkdir()
    if artifact == '_checkpoints':
        (cache / artifact).mkdir()
    else:
        (cache / artifact).write_text('x')
    args = SimpleNamespace(run_id='run', cache_dir=None, skip_pass=False, out_dir=cache / 'reports', data_dir=tmp_path / 'data', source_root=tmp_path)
    with pytest.raises(ValueError):
        profiler.run_profile(args)


def test_skip_builder_only_mutates_copy(tmp_path, monkeypatch):
    import json, hashlib
    monkeypatch.setattr(profiler.tempfile, 'gettempdir', lambda: str(tmp_path))
    cache = tmp_path / 'rtb_pr0_cache'
    cache.mkdir()
    (cache / '.rtb_profile_cache.json').write_text(json.dumps({'from': 'a', 'to': 'b', 'code_hash': 'fake'}))
    (cache / 'cache_build_report.json').write_text('original')
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in cache.iterdir()}
    args = SimpleNamespace(run_id='different', cache_dir=cache, skip_pass=True, out_dir=tmp_path / 'out', data_dir=tmp_path / 'data', source_root=tmp_path, date_from='a', date_to='b')
    monkeypatch.setattr(profiler, 'pin_source_root', lambda root: None)
    monkeypatch.setattr(profiler, 'source_hashes', lambda: {'code_hash': 'fake'})
    monkeypatch.setattr(profiler, 'load_builder', lambda root: object())
    monkeypatch.setattr(profiler, 'collect_targets', lambda builder: [])
    monkeypatch.setattr(profiler, 'collect_metadata', lambda args, cache: {'hashes': {}, 'source_ticks': 0, 'bytes_read': 0, 'bytes_written': 0, 'environment': {}})
    def invoke(builder, start, end, data, target, **kwargs):
        assert target != cache
        (target / 'cache_build_report.json').write_text('changed')
        return 0
    monkeypatch.setattr(profiler, 'invoke_builder', invoke)
    assert profiler.run_profile(args) == 0
    assert before == {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in cache.iterdir()}


def test_skip_pass_elapsed_excludes_cache_copy(monkeypatch, tmp_path):
    # JD-A-R2-001 / JD-B-R2-001: the disposable copy is setup, not builder time.
    import json
    import tempfile
    from types import SimpleNamespace as NS
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(tempfile, 'gettempdir', lambda: str(tmp_path))
    cache = tmp_path / 'rtb_pr0_a'
    cache.mkdir()
    (cache / '.rtb_profile_cache.json').write_text(json.dumps({'from': 'a', 'to': 'b', 'code_hash': 'f'}))
    clock = [0]
    real_copytree = profiler.shutil.copytree

    def slow_copy(*a, **k):
        clock[0] += 1_000_000
        return real_copytree(*a, **k)

    def fake_main():
        clock[0] += 10

    monkeypatch.setattr(profiler, 'perf_counter_ns', lambda: clock[0])
    monkeypatch.setattr(profiler.shutil, 'copytree', slow_copy)
    monkeypatch.setattr(profiler, 'pin_source_root', lambda root: None)
    monkeypatch.setattr(profiler, 'source_hashes', lambda: {'code_hash': 'f'})
    monkeypatch.setattr(profiler, 'load_builder', lambda root: NS(main=fake_main))
    monkeypatch.setattr(profiler, 'collect_targets', lambda builder: [])
    monkeypatch.setattr(profiler, 'collect_metadata', lambda *a: {'hashes': {}, 'source_ticks': 0, 'bytes_read': 0, 'bytes_written': 0, 'environment': {}})
    args = NS(run_id='unrelated', source_root=tmp_path, out_dir=tmp_path / 'out', data_dir=tmp_path / 'data',
              date_from='a', date_to='b', skip_pass=True, cache_dir=cache)
    profiler.run_profile(args)
    report = json.loads((tmp_path / 'out' / 'unrelated' / 'skip_pass_1.json').read_text())
    assert report['elapsed_ns'] == 10
