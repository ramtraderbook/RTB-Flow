"""Partial isolated timing harness; timing execution is deliberately disabled."""
import argparse
import hashlib
import json
import os
import re
import sys
import struct
from contextlib import ExitStack, contextmanager
import subprocess
import unicodedata
from datetime import date, datetime, time, timezone
from pathlib import Path


# Explicit selection: do not rely on an implicit all-slots switch.
SLOTS = ('vwap', 'ohlcv', 'bar_stats', 'general_accumulators', 'oi_tracker',
         'volume_profile', 'vwap_multiperiod', 'price_levels', 'funding',
         'net_positions', 'cvd', 'delta', 'changepoint', 'flow_ema',
         'aggressive', 'absorption', 'imbalance', 'trapped', 'sweep',
         'footprint', 'extras', 'velocity', 'level_rejection',
         'flow_confluence', 'oi_signals', 'liquidation', 'technical')


def read_committed_blob(repo, commit, relative_path, allowed_paths) -> bytes:
    """Read an explicitly allowed ordinary file from a specific Git commit."""
    if not isinstance(commit, str) or not re.fullmatch(r'(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})', commit):
        raise ValueError('commit must be a full hexadecimal object ID')
    if not isinstance(relative_path, str) or relative_path not in allowed_paths:
        raise ValueError('path is not allowed')
    parts = relative_path.split('/')
    if (any(part in ('', '.', '..') or part.lower() == '.env'
            or part.lower().startswith('.env.') for part in parts)
            or '\\' in relative_path or ':' in relative_path
            or any(unicodedata.category(char) == 'Cc' for char in relative_path)):
        raise ValueError('unsafe path')
    env = os.environ.copy()
    env['GIT_LITERAL_PATHSPECS'] = '1'
    env['GIT_OPTIONAL_LOCKS'] = '0'
    def git(*args):
        try:
            return subprocess.run(['git', '-C', str(repo), *args], env=env,
                                  check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout
        except subprocess.CalledProcessError as exc:
            raise ValueError('Git object lookup failed') from exc
    if git('cat-file', '-t', commit) != b'commit\n':
        raise ValueError('object is not a commit')
    result = git('ls-tree', '-r', '-z', '--full-tree', commit, '--', relative_path)
    entries = result.split(b'\0')
    if len(entries) != 2 or entries[-1] != b'':
        raise ValueError('path does not resolve to one blob')
    try:
        header, name = entries[0].split(b'\t', 1)
        mode, kind, oid = header.split(b' ')
    except ValueError as exc:
        raise ValueError('invalid tree entry') from exc
    if (name != relative_path.encode('utf-8') or mode not in (b'100644', b'100755')
            or kind != b'blob' or not re.fullmatch(rb'(?:[0-9a-f]{40}|[0-9a-f]{64})', oid)):
        raise ValueError('path is not an ordinary blob')
    return git('cat-file', 'blob', oid.decode('ascii'))


def stage_sources(repo, commit, approved_paths, dest, expected_digests, *, trusted_root):
    """Stage pinned Git blobs under a trusted, existing scratch root; launch nothing."""
    with held_stage_sources(repo, commit, approved_paths, dest, expected_digests,
                            trusted_root=trusted_root) as manifest:
        return manifest


@contextmanager
def held_stage_sources(repo, commit, approved_paths, dest, expected_digests, *, trusted_root):
    """Stage and hold source handles until the caller leaves the context."""
    root = Path(os.path.abspath(trusted_root))
    dest_input = Path(dest)
    if '..' in dest_input.parts or '..' in Path(trusted_root).parts:
        raise ValueError('parent traversal is not permitted')
    dest = Path(os.path.abspath(dest_input))
    try:
        relative = dest.relative_to(root)
    except ValueError as exc:
        raise ValueError('destination outside trusted root') from exc
    if not relative.parts:
        raise ValueError('destination must be below trusted root')
    paths = list(approved_paths)
    if (not paths or any(not isinstance(p, str) for p in paths)
            or len(paths) != len(set(paths)) or set(paths) != set(expected_digests)):
        raise ValueError('approved paths and digests must match exactly')
    folded = set()
    for path in paths:
        parts = path.split('/')
        if any(not p or p.endswith((' ', '.')) or re.search(r'[<>"|?*]', p)
               or re.fullmatch(r'(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', p)
               for p in parts):
            raise ValueError('unsafe destination path')
        key = path.casefold()
        if key in folded:
            raise ValueError('destination paths collide')
        folded.add(key)
    if any('/'.join(p.split('/')[:i]).casefold() in folded
           for p in paths for i in range(1, len(p.split('/')))):
        raise ValueError('file and directory paths collide')

    blobs = {}
    for path in paths:
        digest = expected_digests[path]
        if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('invalid SHA-256 digest')
        blob = read_committed_blob(repo, commit, path, paths)
        if hashlib.sha256(blob).hexdigest() != digest:
            raise ValueError('committed blob digest mismatch')
        blobs[path] = blob

    # This boundary protects staging only; it does not authorize launching a process.
    from results.rust_engine import win_scratch
    manifest = {}
    with ExitStack() as stack:
        try:
            parent = stack.enter_context(win_scratch.open_scratch_root(str(root)))
        except OSError as exc:
            if 'nonordinary directory' in str(exc):
                raise ValueError('directory chain contains a link or reparse point') from exc
            raise
        for part in relative.parts[:-1]:
            parent = stack.enter_context(win_scratch.open_child_directory(parent, part))
        stage = stack.enter_context(win_scratch.create_child_directory(parent, relative.parts[-1]))
        directories = {(): stage}
        streams = {}
        for path in paths:
            parts = path.split('/')
            key = ()
            parent = stage
            for part in parts[:-1]:
                key += (part.casefold(),)
                if key not in directories:
                    directories[key] = stack.enter_context(win_scratch.create_child_directory(parent, part))
                parent = directories[key]
            stream = stack.enter_context(win_scratch.create_child_file(parent, parts[-1]))
            if stream.write(blobs[path]) != len(blobs[path]):
                raise OSError('incomplete staged write')
            stream.flush()
            streams[path] = stream
        for path, stream in streams.items():
            stream.seek(0)
            contents = stream.read()
            digest = hashlib.sha256(contents).hexdigest()
            if contents != blobs[path] or digest != expected_digests[path]:
                raise ValueError('staged blob digest mismatch')
            manifest[path] = digest
        yield manifest


def compare_replay(off: Path, on: Path) -> None:
    """Compare all replay output, excluding only lane provenance from metrics."""
    for name in ('metrics', 'trades', 'equity'):
        values = []
        for directory in (off, on):
            try:
                value = json.loads((directory / f'{name}.json').read_text(encoding='utf-8'))
            except (OSError, ValueError) as exc:
                raise ValueError(f'{name} missing or invalid') from exc
            if name == 'metrics':
                if not isinstance(value, dict):
                    raise ValueError('metrics invalid')
                value.pop('indicator_engine', None)
            elif not isinstance(value, list):
                raise ValueError(f'{name} invalid')
            values.append(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False))
        if values[0] != values[1]:
            raise ValueError(f'{name} mismatch')


def _exact_value_equal(left, right):
    """Compare supported cache values by type, recursively and by float bits."""
    if type(left) is not type(right):
        return False
    if type(left) is float:
        return struct.pack('>d', left) == struct.pack('>d', right)
    if type(left) in (type(None), bool, int, str, bytes):
        return left == right
    if type(left) in (list, tuple):
        return len(left) == len(right) and all(_exact_value_equal(a, b) for a, b in zip(left, right))
    if type(left) is dict:
        if any(type(k) is not str for k in left) or any(type(k) is not str for k in right):
            raise ValueError('unsupported cache dictionary key')
        return left.keys() == right.keys() and all(_exact_value_equal(left[k], right[k]) for k in left)
    raise ValueError(f'unsupported cache value type: {type(left).__name__}')


def compare_cache_day(off: Path, off_key, on: Path, on_key) -> None:
    """Compare trusted full-day 5m cache artifacts; never use with untrusted pickle."""
    from backend_nautilus.backtest.cache import CacheStorage, CACHE_SCHEMA_VERSION, CACHE_SOURCE_NAUTILUS_NATIVE

    if off_key.date != on_key.date:
        raise ValueError('cache day mismatch')
    try:
        parsed = date.fromisoformat(off_key.date)
        if parsed.isoformat() != off_key.date:
            raise ValueError('invalid cache day')
        start = int(datetime.combine(parsed, time.min, tzinfo=timezone.utc).timestamp() * 1000)
        days = []
        for directory, key in ((off, off_key), (on, on_key)):
            directory = Path(directory)
            if not directory.is_dir() or not (directory / key.file_name()).is_file():
                raise ValueError('cache artifact missing')
            day = CacheStorage(directory).load_strict(key)
            if (day.metadata.get('cache_schema_version') != CACHE_SCHEMA_VERSION
                    or day.metadata.get('source') != CACHE_SOURCE_NAUTILUS_NATIVE
                    or day.metadata.get('snapshot_boundary') != '5m_bar_close'):
                raise ValueError('invalid cache metadata')
            stamps = [s.timestamp_ms for s in day.snapshots]
            # Both midnight conventions are used by bar-close feeds; never accept
            # a partial or gapped day even when both lanes have the same defect.
            if stamps not in ([start + i * 300_000 for i in range(288)],
                              [start + (i + 1) * 300_000 for i in range(288)]):
                raise ValueError('incomplete or invalid cache day timestamps')
            for snapshot in day.snapshots:
                if not snapshot.values or snapshot.metadata.get('day') != key.date or snapshot.metadata.get('boundary') != '5m_bar_close':
                    raise ValueError('invalid snapshot metadata or empty values')
                if type(snapshot.metadata.get('values_post_htf')) is not dict:
                    raise ValueError('invalid post-boundary values')
            days.append(day)
    except Exception as exc:
        raise ValueError(f'cache day invalid: {exc}') from exc
    for index, (a, b) in enumerate(zip(days[0].snapshots, days[1].snapshots)):
        if (a.timestamp_ms != b.timestamp_ms
                or not _exact_value_equal(a.values, b.values)
                or not _exact_value_equal(a.metadata['values_post_htf'], b.metadata['values_post_htf'])):
            raise ValueError(f'cache snapshot mismatch at {index}')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--dry-run', action='store_true', help='Print a deterministic plan without executing it')
    modes.add_argument('--execute', action='store_true', help='Execute only after source isolation is proven (currently disabled)')
    parser.add_argument('--run-id', default='dry-run-plan', help='Single safe name for the run target')
    args = parser.parse_args()
    if args.execute:
        parser.exit(2, 'Harness incomplete: source isolation is not proven; no execution is available.\n')
    if not args.dry_run:
        parser.exit(2, 'Harness incomplete: no timing or planned execution is available.\n')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', args.run_id):
        parser.error('invalid run-id')
    root = Path(__file__).resolve().parents[2]
    runs_root = root / 'results' / 'rust_engine' / 'engine_ab_runs'
    if runs_root.resolve() != runs_root:
        parser.error('run root must not resolve outside its expected path')
    run_dir = runs_root / args.run_id
    if os.path.lexists(run_dir):
        parser.error('run target already exists')
    data = str(root / 'results' / 'rust_engine' / 'pilot_input')
    runs = []
    for workload in ('replay', 'cache'):
        for index, lane in enumerate(('OFF', 'ON', 'ON', 'OFF'), 1):
            target = str(run_dir / f'{workload}-{index}-{lane.lower()}')
            script = 'run_backtest_nautilus.py' if workload == 'replay' else 'build_cache_nautilus.py'
            command = [str(Path(sys.executable).resolve()), str(root / 'scripts' / script)]
            if workload == 'replay':
                command += ['--strategy', '05142026_test_generator_manual_vah_position_only',
                            '--capital', '500', '--leverage', '5']
            command += ['--from', '2026-08-01', '--to', '2026-08-01', '--data-dir', data]
            if workload == 'replay':
                command += ['--execution-mode', 'nautilus_trade_fill', '--output', target]
            else:
                command += ['--workers', '1', '--no-checkpoint', '--cache-dir', target]
            runs.append({'workload': workload, 'lane': lane, 'command': command,
                         'env_set': {'RTB_NATIVE_ENGINE': ','.join(SLOTS)} if lane == 'ON' else {},
                         'env_unset': [] if lane == 'ON' else ['RTB_NATIVE_ENGINE']})
    print(json.dumps({'run_dir': str(run_dir), 'runs': runs}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
