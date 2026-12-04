"""Partial isolated timing harness; timing execution is deliberately disabled."""
import argparse
import json
import os
import re
import sys
import struct
from datetime import date, datetime, time, timezone
from pathlib import Path


# Explicit selection: do not rely on an implicit all-slots switch.
SLOTS = ('vwap', 'ohlcv', 'bar_stats', 'general_accumulators', 'oi_tracker',
         'volume_profile', 'vwap_multiperiod', 'price_levels', 'funding',
         'net_positions', 'cvd', 'delta', 'changepoint', 'flow_ema',
         'aggressive', 'absorption', 'imbalance', 'trapped', 'sweep',
         'footprint', 'extras', 'velocity', 'level_rejection',
         'flow_confluence', 'oi_signals', 'liquidation', 'technical')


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
    parser.add_argument('--dry-run', action='store_true', help='Print a deterministic plan without executing it')
    parser.add_argument('--run-id', default='dry-run-plan', help='Single safe name for the run target')
    args = parser.parse_args()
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
