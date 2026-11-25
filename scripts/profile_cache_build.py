"""Non-invasive timing helpers for the cache builder profiler."""
from contextlib import contextmanager
import argparse
import ctypes
import importlib.util
import inspect
import json
import os
import platform
import re
import shutil
from datetime import datetime, timezone
import subprocess
import importlib.metadata
import sys
import tempfile
from pathlib import Path
from functools import wraps
from time import perf_counter_ns, process_time_ns


def timed(function, measurements, name):
    """Time a call without changing its arguments, return value or exception."""
    @wraps(function)
    def wrapper(*args, **kwargs):
        start = perf_counter_ns()
        if name == 'trade_ticks_from_df':
            df = args[0] if args else kwargs.get('df')
            item = measurements.setdefault(name, {"calls": 0, "inclusive_ns": 0})
            item['rows'] = item.get('rows', 0) + len(df)
        try:
            return function(*args, **kwargs)
        finally:
            item = measurements.setdefault(name, {"calls": 0, "inclusive_ns": 0})
            item["calls"] += 1
            item["inclusive_ns"] += perf_counter_ns() - start
    return wrapper


def load_builder(source_root):
    root = str(Path(source_root).resolve())
    spec = importlib.util.spec_from_file_location('_rtb_profiled_builder', Path(root) / 'scripts' / 'build_cache_nautilus.py')
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve annotations through sys.modules[cls.__module__]
    missing = object()
    previous = sys.modules.get(spec.name, missing)
    sys.modules[spec.name] = module
    sys.path.insert(0, root)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
        if previous is missing:
            sys.modules.pop(spec.name, None)
        else:
            sys.modules[spec.name] = previous
    return module


def invoke_builder(builder, date_from, date_to, data_dir, cache_dir, *, targets=None, measurements=None):
    old_argv = sys.argv
    sys.argv = ['build_cache_nautilus.py', '--from', str(date_from), '--to', str(date_to), '--data-dir', str(data_dir), '--cache-dir', str(cache_dir), '--workers', '1']
    try:
        with patch_timings(targets or [], measurements if measurements is not None else {}):
            try:
                builder.main()
            except SystemExit as exc:
                return exc.code if exc.code is not None else 0
            return 0
    finally:
        sys.argv = old_argv


def profile_targets(builder, catalog, pandas, storage, checkpoint):
    return [(builder, 'replay_one_day', 'replay_one_day'),
            (builder, '_chunk_fully_cached_with_matching_warmup', 'skip_guard'),
            (catalog, 'trade_ticks_from_df', 'trade_ticks_from_df'),
            (catalog, 'bars_from_df', 'bars_from_df'),
            (pandas, 'read_parquet', 'read_parquet'),
            (pandas.DataFrame, 'sort_values', 'sort_values'),
            (storage, 'save', 'save'),
            (checkpoint, 'write_checkpoint', 'write_checkpoint'),
            (checkpoint, 'capture_state', 'capture_state')]


@contextmanager
def patch_timings(targets, measurements):
    originals = []
    try:
        for owner, attribute, name in targets:
            raw = inspect.getattr_static(owner, attribute)
            own = attribute in vars(owner)
            function = raw.__func__ if isinstance(raw, (staticmethod, classmethod)) else raw
            wrapper = timed(function, measurements, name)
            if isinstance(raw, (staticmethod, classmethod)):
                wrapper = type(raw)(wrapper)
            setattr(owner, attribute, wrapper)
            originals.append((owner, attribute, raw, own))
        yield
    finally:
        for owner, attribute, original, own in reversed(originals):
            if own:
                setattr(owner, attribute, original)
            else:
                delattr(owner, attribute)


def within(path, root):
    path, root = (os.path.normcase(str(Path(p).resolve())) for p in (path, root))
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def validate_cache_dir(cache, data_dir, source_root, skip_pass):
    cache, data_dir, source_root = map(lambda p: Path(p).resolve(), (cache, data_dir, source_root))
    if within(cache, data_dir) or within(cache, source_root / 'data'):
        raise ValueError('cache directory must not be inside data')
    if not cache.is_dir():
        raise ValueError('cache directory must exist')
    nonempty = any(cache.iterdir())
    if nonempty != skip_pass:
        raise ValueError('build requires empty cache; skip requires non-empty cache')


def collect_targets(builder):
    import pandas
    from backend_nautilus.data import catalog_helpers
    from backend_nautilus.backtest.cache import CacheStorage
    from backend_nautilus.backtest import state_checkpoint
    return profile_targets(builder, catalog_helpers, pandas, CacheStorage, state_checkpoint)


def process_memory():
    result = {'peak_working_set': None, 'page_faults': None}
    if os.name != 'nt':
        return result
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD),
                    ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
                    ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
                    ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                    ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t)]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi = ctypes.WinDLL('psapi', use_last_error=True)
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        result = {'peak_working_set': counters.PeakWorkingSetSize, 'page_faults': counters.PageFaultCount}
    return result


def collect_metadata(args, cache):
    import pyarrow.parquet as parquet
    root = Path(args.data_dir) / 'btcusdt' / 'aggTrades'
    files = [p for p in root.glob('*.parquet') if re.fullmatch(r'\d{4}-\d{2}-\d{2}\.parquet', p.name) and args.date_from <= p.stem <= args.date_to and p.is_file()]
    ticks = sum(parquet.ParquetFile(p).metadata.num_rows for p in files)
    versions = {}
    for name in ('nautilus_trader', 'pandas', 'pyarrow', 'numpy'):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    head = getattr(args, 'source_commit', None)
    if head is None:
        try:
            prefix = ['git', '-C', str(args.source_root), 'rev-parse']
            top = subprocess.run(prefix + ['--show-toplevel'], capture_output=True, text=True, check=True).stdout.strip()
            if Path(top).resolve() == Path(args.source_root).resolve():
                head = subprocess.run(prefix + ['HEAD'], capture_output=True, text=True, check=True).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            head = None
    environment = {'python': sys.version, 'versions': versions, 'platform': platform.platform(), 'cpu_count': os.cpu_count(), 'git_head': head, 'total_ram': total_ram()}
    return {'source_ticks': ticks, 'bytes_read': sum(p.stat().st_size for p in files),
            'bytes_written': sum(p.stat().st_size for p in Path(cache).rglob('*') if p.is_file()),
            'environment': environment, 'hashes': source_hashes(),
            'peak_working_set': None, 'page_faults': None}


def total_ram():
    if os.name != 'nt':
        return None
    class Status(ctypes.Structure):
        _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong),
                    ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                    ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                    ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                    ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
    status = Status()
    status.dwLength = ctypes.sizeof(status)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return status.ullTotalPhys
    return None


def source_hashes():
    """Hashes of the imported backend_nautilus (must be the source root's copy)."""
    try:
        from backend_nautilus.backtest import cache as cache_module
        return {'code_hash': cache_module._compute_hash_for_backend_nautilus(),
                'actor_plan_hash': cache_module.default_actor_plan_hash(),
                'engine_order_hash': cache_module._engine_order_hash(),
                'package_file': cache_module.__file__, 'error': None}
    except Exception as exc:  # recorded, never raised: hashes are evidence, not control flow
        return {'code_hash': None, 'actor_plan_hash': None, 'engine_order_hash': None, 'error': repr(exc)}


def pin_source_root(source_root):
    """Put the source root first on sys.path for the whole run and prove it is what gets imported."""
    root = Path(source_root).resolve()
    sys.path.insert(0, str(root))
    import backend_nautilus
    package = Path(backend_nautilus.__file__).resolve()
    if not package.is_relative_to(root):
        raise RuntimeError(f'backend_nautilus imported from {package}, not from source root {root}')
    return root


def reject_cache_report_path(path):
    path = Path(path).resolve()
    for parent in (path, *path.parents):
        if parent.is_dir() and ((parent / '.rtb_profile_cache.json').exists()
                                or (parent / '_checkpoints').exists()
                                or next(parent.glob('*.pkl.gz'), None) is not None):
            raise ValueError('report directory must not be inside a cache')


def run_profile(args):
    original_path = sys.path[:]
    try:
        return _run_profile(args)
    finally:
        sys.path[:] = original_path


def _run_profile(args):
    if (not re.fullmatch(r'[A-Za-z0-9_.-]+', args.run_id)
            or args.run_id.endswith(('.', ' '))
            or re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', args.run_id, re.I)):
        raise ValueError('invalid run id')
    if not args.skip_pass and args.cache_dir:
        raise ValueError('build cache must be created by profiler')
    out = Path(args.out_dir).resolve()
    if within(out, args.data_dir) or within(out, Path(args.source_root) / 'data'):
        raise ValueError('report directory must not be inside data')
    reject_cache_report_path(out)
    reject_cache_report_path(out / args.run_id)
    cache = Path(args.cache_dir).resolve() if args.cache_dir else Path(tempfile.mkdtemp(prefix='rtb_pr0_')).resolve()
    validate_cache_dir(cache, args.data_dir, args.source_root, args.skip_pass)
    if within(out, cache) or not within(out / args.run_id, out):
        raise ValueError('unsafe report directory')
    directory = out / args.run_id
    if args.skip_pass:
        index = 1
        while (directory / f'skip_pass_{index}.json').exists():
            index += 1
        path = directory / f'skip_pass_{index}.json'
    else:
        path = directory / 'baseline.json'
    if not within(path, out) or within(path, cache) or within(path, args.data_dir) or within(path, Path(args.source_root) / 'data'):
        raise ValueError('unsafe report path')
    pin_source_root(args.source_root)
    hashes = source_hashes()
    code_hash = hashes.get('code_hash')
    if not code_hash:
        raise ValueError('cannot establish source code hash')
    marker = cache / '.rtb_profile_cache.json'
    if args.skip_pass:
        if not cache.name.startswith('rtb_pr0_') or not within(cache, tempfile.gettempdir()):
            raise ValueError('skip cache must be a profiler temporary directory')
        try:
            info = json.loads(marker.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise ValueError('missing or invalid profiler marker') from exc
        if any(info.get(k) != v for k, v in {'code_hash': code_hash, 'from': args.date_from, 'to': args.date_to}.items()):
            raise ValueError('skip cache marker mismatch')
    else:
        marker.write_text(json.dumps({'run_id': args.run_id, 'code_hash': code_hash, 'from': args.date_from, 'to': args.date_to, 'created_utc': datetime.now(timezone.utc).isoformat()}), encoding='utf-8')
    import_start = perf_counter_ns()
    builder = load_builder(args.source_root)
    import_ns = perf_counter_ns() - import_start
    metadata = collect_metadata(args, cache)
    targets = collect_targets(builder)
    measurements = {}
    if args.skip_pass:
        # The copy keeps the marked cache untouched; it is setup, not part of the measured builder call.
        with tempfile.TemporaryDirectory(prefix='rtb_pr0_skip_') as copy_dir:
            copy = Path(copy_dir)
            shutil.copytree(cache, copy, dirs_exist_ok=True)
            start = perf_counter_ns()
            cpu_start = process_time_ns()
            code = invoke_builder(builder, args.date_from, args.date_to, args.data_dir, copy, targets=targets, measurements=measurements)
            cpu_elapsed = process_time_ns() - cpu_start
            elapsed = perf_counter_ns() - start
    else:
        start = perf_counter_ns()
        cpu_start = process_time_ns()
        code = invoke_builder(builder, args.date_from, args.date_to, args.data_dir, cache, targets=targets, measurements=measurements)
        cpu_elapsed = process_time_ns() - cpu_start
        elapsed = perf_counter_ns() - start
    argv = ['build_cache_nautilus.py', '--from', args.date_from, '--to', args.date_to, '--data-dir', str(args.data_dir), '--cache-dir', str(cache), '--workers', '1']
    report = make_report(measurements, code, argv, metadata['hashes'], elapsed, metadata['source_ticks'], metadata['bytes_read'], metadata['bytes_written'])
    report['process_cpu_ns'] = cpu_elapsed
    report['environment'] = metadata['environment']
    report['builder_import_ns'] = import_ns
    report['cache_dir'] = str(cache)
    report['bytes_written'] = sum(p.stat().st_size for p in cache.rglob('*') if p.is_file())
    report.update(process_memory())
    report['instrumentation_limitations'].append('peak_working_set/page_faults are whole-process values (includes imports and metadata collection)')
    if args.skip_pass:
        report['skip_pass_valid'] = measurements.get('replay_one_day', {}).get('calls', 0) == 0
        if not report['skip_pass_valid']:
            code = code or 1
    reject_cache_report_path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if not within(path, out) or within(path, cache) or within(path, args.data_dir) or within(path, Path(args.source_root) / 'data'):
        raise ValueError('unsafe report path')
    write_report(path, report)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description='Profile an isolated cache build')
    parser.add_argument('--from', dest='date_from', required=True)
    parser.add_argument('--to', dest='date_to', required=True)
    parser.add_argument('--data-dir', required=True)
    parser.add_argument('--out-dir', required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--cache-dir')
    parser.add_argument('--skip-pass', action='store_true')
    parser.add_argument('--source-root', default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument('--source-commit')
    args = parser.parse_args(argv)
    if args.skip_pass and not args.cache_dir:
        parser.error('--skip-pass requires --cache-dir')
    return run_profile(args)


def make_report(timings, exit_code, argv, hashes, elapsed_ns, source_ticks, bytes_read, bytes_written):
    stages = {name: dict(values) for name, values in timings.items()}
    residual = engine_residual(timings)
    replayed_ticks = timings.get('trade_ticks_from_df', {}).get('rows', 0)
    return {'timings': stages, 'engine_time_derived_ns': residual,
            'builder_exit_code': exit_code, 'effective_argv': argv, 'hashes': hashes,
            'elapsed_ns': elapsed_ns, 'source_ticks': source_ticks,
            'replayed_ticks': replayed_ticks,
            'ticks_per_second': replayed_ticks * 1e9 / elapsed_ns if elapsed_ns and replayed_ticks else None,
            'bytes_read': bytes_read, 'bytes_written': bytes_written,
            'bytes_read_scope': 'window aggTrades parquet sizes only',
            'bytes_written_scope': 'final cache dir footprint',
            'instrumentation_limitations': ['engine time is a derived residual, not exclusive or a direct measurement']}


def write_report(path, report):
    Path(path).write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')


def engine_residual(timings):
    def ns(name):
        return timings.get(name, {}).get('inclusive_ns', 0)
    return ns('replay_one_day') - ns('trade_ticks_from_df') - ns('bars_from_df')


if __name__ == "__main__":
    sys.exit(main())
