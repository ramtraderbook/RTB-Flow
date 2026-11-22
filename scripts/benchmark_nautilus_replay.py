"""Compare fresh Replay Nautilus output and timing across two trees."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
# A child must import the replay tree, never the benchmark's source tree.
if len(sys.argv) > 1 and sys.argv[1] == '--child':
    tree = Path.cwd().resolve()
    benchmark_scripts = (ROOT / 'scripts').resolve()
    sys.path[:] = [p for p in sys.path if Path(p or os.curdir).resolve() != benchmark_scripts]
    sys.path[:0] = [str(tree), str(tree / 'scripts')]
else:
    sys.path.insert(0, str(ROOT))
from scripts.backtest_audit_baseline import _flatten, _is_volatile

FORBIDDEN = ('--strategy', '--output', '--from', '--to', '--use-nautilus-cache')
# Keep in sync with path-valued arguments of run_backtest_nautilus.py.
# --parity-report is a boolean switch, not a path.
PATH_OPTIONS = ('--strategies-dir', '--data-dir', '--data-quality-report', '--catalog-dir',
                '--cache-dir', '--l2-manifest-path', '--l2-authority-path')


def pair_order(pair):
    return ('baseline', 'candidate') if pair % 2 == 0 else ('candidate', 'baseline')


def compare_artifacts(first, second):
    differences = []
    for name in ('trades.json', 'equity.json'):
        if (first / name).read_bytes() != (second / name).read_bytes():
            differences.append(name)
    def stable(path):
        flat = _flatten(json.loads((path / 'metrics.json').read_text(encoding='utf-8')))
        return {k: v for k, v in flat.items() if not _is_volatile(k)}
    def canonical(value):
        return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    if canonical(stable(first)) != canonical(stable(second)):
        differences.append('metrics.json')
    return differences


def peak_memory():
    try:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            class Counters(ctypes.Structure):
                _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [(name, ctypes.c_size_t) for name in ('PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage', 'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage', 'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage')]
            c = Counters(); c.cb = ctypes.sizeof(c)
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            psapi = ctypes.WinDLL('psapi', use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(c), c.cb):
                raise ctypes.WinError(ctypes.get_last_error())
            return c.PeakWorkingSetSize, None
        import resource
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(value if sys.platform == 'darwin' else value * 1024), None
    except (ImportError, OSError, AttributeError) as exc:
        return None, str(exc)


def child(out, replay_args, hash_registry):
    digest = hashlib.sha256()
    count = 0
    if hash_registry:
        from backend_nautilus.registry.adapter import RegistryAdapter
        original = RegistryAdapter.set
        original_snapshot = RegistryAdapter.set_snapshot
        def record(key, value):
            nonlocal count
            payload = json.dumps([key, repr(value)], ensure_ascii=True, separators=(',', ':')).encode()
            digest.update(len(payload).to_bytes(8, 'big')); digest.update(payload)
            count += 1
        def wrapped(self, key, value):
            record(key, value)
            return original(self, key, value)
        def wrapped_snapshot(self, tf, snapshot):
            store = self._store
            class RecordingStore(dict):
                def __setitem__(self, key, value):
                    record(key, value)
                    store[key] = value
                    super().__setitem__(key, value)
            self._store = RecordingStore(store)
            try:
                return original_snapshot(self, tf, snapshot)
            finally:
                self._store = store
        RegistryAdapter.set = wrapped
        RegistryAdapter.set_snapshot = wrapped_snapshot
    start = time.perf_counter(); cpu = time.process_time()
    code = 0
    try:
        sys.argv = ['scripts/run_backtest_nautilus.py', *replay_args]
        runpy.run_path('scripts/run_backtest_nautilus.py', run_name='__main__')
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        if code:
            print(exc, file=sys.stderr)
    finally:
        peak, reason = peak_memory()
        result = {'wall_s': time.perf_counter() - start, 'cpu_s': time.process_time() - cpu,
                  'peak_bytes': peak, 'peak_unavailable_reason': reason,
                  'registry': {'sha256': digest.hexdigest(), 'count': count} if hash_registry else None}
        (out / 'timing.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    return code


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Child is launched with an absolute script path, but imports must come from its tree.
    if argv and argv[0] == '--child':
        return child(Path(argv[1]), argv[3:], argv[2] == '1')
    extra = []
    if '--' in argv:
        cut = argv.index('--'); argv, extra = argv[:cut], argv[cut + 1:]
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--baseline-ref'); group.add_argument('--baseline-tree')
    parser.add_argument('--candidate-tree', type=Path, default=ROOT)
    parser.add_argument('--strategy', required=True)
    parser.add_argument('--from', dest='date_from', required=True)
    parser.add_argument('--to', dest='date_to', required=True)
    parser.add_argument('--pairs', type=int, default=3)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--hash-registry', action='store_true')
    args = parser.parse_args(argv)
    if args.baseline_ref is not None and not args.baseline_ref.strip(): parser.error('--baseline-ref must not be empty')
    if args.baseline_tree is not None and not args.baseline_tree.strip(): parser.error('--baseline-tree must not be empty')
    if args.pairs < 1: parser.error('--pairs must be >= 1')
    for token in extra:
        flag = token.split('=', 1)[0]
        if flag.startswith('--') and any(name.startswith(flag) for name in FORBIDDEN):
            parser.error(f'{flag} is not allowed after --')
        if flag.startswith('--') and flag not in PATH_OPTIONS and any(name.startswith(flag) for name in PATH_OPTIONS):
            parser.error(f'{flag} is an abbreviated path option; use its full name')
    # Keep explicit caller-relative input paths meaningful after changing cwd.
    for i, token in enumerate(extra):
        if token in PATH_OPTIONS and i + 1 < len(extra) and not extra[i + 1].startswith('--'):
            extra[i + 1] = str(Path(extra[i + 1]).absolute())
        for name in PATH_OPTIONS:
            if token.startswith(name + '=') and token[len(name) + 1:]:
                extra[i] = name + '=' + str(Path(token[len(name) + 1:]).absolute())
    candidate = args.candidate_tree.resolve()
    baseline = Path(args.baseline_tree).resolve() if args.baseline_tree is not None else None
    for tree in (candidate, baseline):
        if tree is not None and not (tree / 'scripts/run_backtest_nautilus.py').is_file():
            parser.error(f'invalid tree: {tree}')
    out = args.output.absolute()
    if out.exists(): parser.error('output directory already exists')
    with tempfile.TemporaryDirectory(prefix='replay-benchmark-') as temp:
        if args.baseline_ref:
            baseline = Path(temp) / 'baseline'; baseline.mkdir()
            try:
                archive = subprocess.run(['git', 'archive', args.baseline_ref], cwd=ROOT, capture_output=True, check=True).stdout
                import io
                with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                    tar.extractall(baseline, filter='data')
            except (OSError, subprocess.CalledProcessError, tarfile.TarError) as exc:
                parser.error(f'cannot export baseline: {exc}')
            if not (baseline / 'scripts/run_backtest_nautilus.py').is_file(): parser.error('invalid baseline ref')
        try: out.mkdir(parents=True)
        except OSError as exc: parser.error(f'cannot create output: {exc}')
        runs = []; status = 'PARITY_OK'; reference = None; registry = None
        for pair in range(args.pairs):
            for side in pair_order(pair):
                tree = baseline if side == 'baseline' else candidate
                run = out / f'pair_{pair}_{side}'; run.mkdir()
                env = os.environ.copy()
                for key in ('RTB_FRESH_ARTIFACT_DIR', 'RTB_FRESH_STARTED_AT_NS', 'RTB_FRESH_GENERATION_ID'): env.pop(key, None)
                env['PYTHONPATH'] = str(tree)
                replay = ['--strategy', args.strategy, '--from', args.date_from, '--to', args.date_to, '--output', str(run), *extra]
                command = [sys.executable, '-B', str(Path(__file__).resolve()), '--child', str(run), '1' if args.hash_registry else '0', *replay]
                entry = {'pair': pair, 'side': side, 'output_dir': str(run)}
                try:
                    with (run / 'run.log').open('wb') as log:
                        proc = subprocess.run(command, cwd=tree, env=env, stdout=log, stderr=subprocess.STDOUT)
                    entry['exit_code'] = proc.returncode
                    if (run / 'timing.json').is_file(): entry.update(json.loads((run / 'timing.json').read_text(encoding='utf-8')))
                    if proc.returncode: raise RuntimeError(f'child exit {proc.returncode}')
                    if 'wall_s' not in entry or 'cpu_s' not in entry or (args.hash_registry and not isinstance(entry.get('registry'), dict)):
                        raise RuntimeError('missing timing or registry evidence')
                    metrics = json.loads((run / 'metrics.json').read_text(encoding='utf-8'))
                    if not isinstance(metrics, dict) or metrics.get('result_class') == 'BLOCKED' or metrics.get('days_missing'):
                        raise RuntimeError('replay is blocked or has incomplete coverage')
                    if reference is None:
                        compare_artifacts(run, run); reference = run; registry = entry.get('registry')
                    else:
                        diffs = compare_artifacts(reference, run)
                        if args.hash_registry and registry != entry.get('registry'): diffs.append('registry')
                        if diffs: entry['differences'] = diffs; status = 'PARITY_FAIL'
                except (OSError, ValueError, RuntimeError) as exc:
                    status = 'RUN_FAILED'
                    entry['error_tail'] = (run / 'run.log').read_text(encoding='utf-8', errors='replace')[-2000:] if (run / 'run.log').exists() else str(exc)
                    entry['error_tail'] = entry['error_tail'] or str(exc)
                runs.append(entry)
                if status == 'RUN_FAILED': break
            if status == 'RUN_FAILED': break
        medians = {}; deltas = []
        for side in ('baseline', 'candidate'):
            selected = [r for r in runs if r['side'] == side and 'wall_s' in r]
            if selected:
                medians[side] = {k: statistics.median(r[k] for r in selected if r.get(k) is not None) if any(r.get(k) is not None for r in selected) else None for k in ('wall_s', 'cpu_s', 'peak_bytes')}
        for pair in range(args.pairs):
            group = {r['side']: r for r in runs if r['pair'] == pair and 'wall_s' in r}
            if len(group) == 2 and group['baseline']['wall_s']:
                deltas.append({'pair': pair, 'delta_pct': 100 * (group['candidate']['wall_s'] / group['baseline']['wall_s'] - 1)})
        values = [d['delta_pct'] for d in deltas]
        trades = None
        if reference:
            try: trades = len(json.loads((reference / 'trades.json').read_text(encoding='utf-8')))
            except (OSError, ValueError, TypeError): status = 'RUN_FAILED'
        if status != 'PARITY_OK':
            # Timings of failed or non-identical runs are not a valid comparison.
            medians, deltas, values = {}, [], []
        summary = {'status': status, 'runs': runs, 'medians': medians, 'paired_deltas': deltas,
                   'median_paired_delta_pct': statistics.median(values) if values else None,
                   'min_delta_pct': min(values) if values else None, 'max_delta_pct': max(values) if values else None,
                   'number_of_trades': trades, 'timing_note': 'Timings depend on host load.'}
        (out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
        for entry in runs:
            print(f"pair={entry['pair']} {entry['side']} wall_s={entry.get('wall_s')} cpu_s={entry.get('cpu_s')} peak_bytes={entry.get('peak_bytes')}")
        print(f"{status} trades={trades} medians={medians} paired_deltas={deltas} "
              f"median_delta_pct={summary['median_paired_delta_pct']} min_delta_pct={summary['min_delta_pct']} max_delta_pct={summary['max_delta_pct']}")
        print(summary['timing_note'])
        return 0 if status == 'PARITY_OK' else 1


if __name__ == '__main__':
    raise SystemExit(main())
