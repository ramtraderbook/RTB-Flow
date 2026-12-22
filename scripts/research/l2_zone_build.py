#!/usr/bin/env python
"""Resumable S7 feature builder for the L2 zone-trigger research study."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
import json
import math
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

INTERVAL_MS = 1000
BATCH_ROWS = 4096
SCHEMA_VERSION = 2
INPUT_KEYS = ('schema_version', 'day', 'data_dir', 'extra_klines_dir',
              'l2_roots', 'selected_l2_root', 'windows', 'columns', 'raw_files')


def _parse_date(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f'invalid date {value!r}; expected YYYY-MM-DD') from exc
    if parsed.isoformat() != value:
        raise ValueError(f'invalid date {value!r}; expected YYYY-MM-DD')
    return parsed


def _raw_dir(root: Path) -> Path:
    root = Path(root)
    if (root / 'btcusdt' / 'depth_l2_raw').is_dir():
        return root / 'btcusdt' / 'depth_l2_raw'
    if (root.name.lower() == 'depth_l2_raw' and root.is_dir()
            and (root / 'diff').is_dir() and (root / 'checkpoint').is_dir()):
        if root.parent.name.lower() != 'btcusdt':
            raise ValueError(f'depth_l2_raw must live under btcusdt/: {root}')
        return root
    raise ValueError(f'L2 root must contain btcusdt/depth_l2_raw: {root}')


def _has_day(raw_dir: Path, day: date) -> bool:
    day_str = day.isoformat()
    base = raw_dir / 'diff'
    return (base / f'{day_str}.parquet').is_file() or (base / day_str).is_dir()



def _raw_fingerprint(raw_dir: Path, day: date) -> list[dict]:
    """Fingerprint every raw file the day reader can consult, recording absences."""
    entries: list[dict] = []
    for scan_day in (day - timedelta(days=1), day, day + timedelta(days=1)):
        day_str = scan_day.isoformat()
        for kind in ('diff', 'checkpoint'):
            base = raw_dir / kind
            paths: list[Path] = []
            legacy = base / f'{day_str}.parquet'
            if legacy.is_file():
                paths.append(legacy)
            day_dir = base / day_str
            if day_dir.is_dir():
                paths.extend(sorted(path for path in day_dir.iterdir() if path.is_file()))
            for path in paths:
                stat = path.stat()
                entries.append({'path': str(path.resolve()), 'exists': True,
                                'size': int(stat.st_size),
                                'mtime_ns': int(stat.st_mtime_ns)})
    for report_day in (day - timedelta(days=1), day, day + timedelta(days=1),
                       day + timedelta(days=2)):
        report = raw_dir / 'reports' / report_day.isoformat() / '_done.json'
        path = str(report.resolve())
        if report.is_file():
            stat = report.stat()
            entries.append({'path': path, 'exists': True,
                            'size': int(stat.st_size),
                            'mtime_ns': int(stat.st_mtime_ns)})
        else:
            entries.append({'path': path, 'exists': False})
    entries.sort(key=lambda item: item['path'])
    return entries


def _atomic_write_text(path: Path, payload: str) -> None:
    temp = path.with_name(f'.{path.name}.tmp-{os.getpid()}')
    try:
        temp.write_text(payload, encoding='utf-8')
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def _schema():
    import pyarrow as pa
    from backend_nautilus.analysis.setup_lab.l2_windows import COLUMNS
    return pa.schema([
        (name, pa.bool_() if name == 'usable'
         else pa.int64() if name == 'ts_ms' else pa.float64())
        for name in COLUMNS
    ])


def _build_day(task: dict) -> dict:
    import pyarrow as pa
    import pyarrow.parquet as pq

    from backend_nautilus.analysis.edge_scan.safety import (
        InsufficientMemory, MemoryGuard, lower_priority, process_rss_bytes,
    )
    from backend_nautilus.analysis.setup_lab import l2_zone
    from backend_nautilus.analysis.setup_lab.l2_windows import (
        COLUMNS, MAX_CHUNK_MS, iter_l2_window_rows,
    )
    from backend_nautilus.analysis.setup_lab.source import MarketSource
    from backend_nautilus.analysis.setup_lab.volume_profile import complete_bars
    from backend_nautilus.analysis.setup_lab.source import MINUTES

    day = _parse_date(task['day'])
    day_str = day.isoformat()
    data_dir = Path(task['data_dir'])
    extra = Path(task['extra_klines_dir']) if task['extra_klines_dir'] else None
    roots = [Path(item) for item in task['l2_roots']]
    out = Path(task['out'])
    min_free_ram_gb = float(task['min_free_ram_gb'])
    max_rss_gb = float(task['max_rss_gb'])
    max_seconds = float(task['max_seconds'])
    if task['low_priority']:
        lower_priority()

    source = MarketSource(data_dir, extra)
    previous = source.day(day - timedelta(days=1)).bars
    market = source.day(day).bars
    if not complete_bars(previous, MINUTES):
        raise ValueError(f'prior UTC day profile is incomplete: {day - timedelta(days=1)}')
    windows = l2_zone.event_windows(previous, market, day)

    selected_root = None
    selected_raw = None
    for root in roots:
        raw = _raw_dir(root)
        if _has_day(raw, day):
            selected_root, selected_raw = root.resolve(), raw
            break
    if selected_root is None:
        raise ValueError(f'no l2 root has data for day {day_str}')

    parquet_path = out / f'{day_str}.parquet'
    manifest_path = out / f'{day_str}.manifest.json'
    expected = {
        'schema_version': SCHEMA_VERSION,
        'day': day_str,
        'data_dir': str(data_dir.resolve()),
        'extra_klines_dir': None if extra is None else str(extra.resolve()),
        'l2_roots': [str(root.resolve()) for root in roots],
        'selected_l2_root': str(selected_root),
        'windows': [list(window) for window in windows],
        'columns': list(COLUMNS),
        'raw_files': _raw_fingerprint(selected_raw, day),
    }
    if parquet_path.is_file() and manifest_path.is_file():
        try:
            existing = json.loads(manifest_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            existing = None
        if isinstance(existing, dict) and all(
                existing.get(key) == expected[key] for key in INPUT_KEYS):
            return {
                'day': day_str,
                'status': 'skipped',
                'root': str(selected_root),
                'window_count': len(windows),
                'row_count': int(existing.get('row_count', 0)),
                'usable_rows': int(existing.get('usable_rows', 0)),
                'wall_time_s': float(existing.get('wall_time_s', 0.0)),
                'rows_per_second': float(existing.get('rows_per_second', 0.0)),
                'peak_rss_bytes': int(existing.get('peak_rss_bytes', 0)),
                'peak_rss_gib': float(existing.get('peak_rss_gib', 0.0)),
                'parquet_path': str(parquet_path),
            }

    schema = _schema()
    started = time.perf_counter()
    peak_rss = process_rss_bytes()
    row_count = 0
    usable_rows = 0
    temp = parquet_path.with_name(f'.{day_str}.parquet.tmp-{os.getpid()}')
    try:
        with MemoryGuard(min_free_ram_gb, max_rss_gb) as guard:
            def safety_check() -> None:
                nonlocal peak_rss
                elapsed = time.perf_counter() - started
                if elapsed > max_seconds:
                    raise InsufficientMemory(
                        f'time budget {max_seconds:g}s exceeded for day {day_str}')
                guard.check()
                peak_rss = max(peak_rss, process_rss_bytes())

            safety_check()
            if not windows:
                pq.write_table(pa.Table.from_pylist([], schema=schema), temp)
            else:
                with pq.ParquetWriter(temp, schema, compression='snappy') as writer:
                    batch: list[dict] = []
                    for row in iter_l2_window_rows(
                            selected_root, windows, chunk_ms=MAX_CHUNK_MS,
                            safety_check=safety_check):
                        batch.append(row)
                        row_count += 1
                        usable_rows += int(bool(row['usable']))
                        if len(batch) >= BATCH_ROWS:
                            writer.write_table(pa.Table.from_pylist(batch, schema=schema))
                            batch.clear()
                    if batch:
                        writer.write_table(pa.Table.from_pylist(batch, schema=schema))
            safety_check()
        os.replace(temp, parquet_path)
    finally:
        if temp.exists():
            temp.unlink()

    wall_seconds = time.perf_counter() - started
    peak_rss = max(peak_rss, process_rss_bytes())
    summary = dict(expected)
    summary.update({
        'window_count': len(windows),
        'row_count': row_count,
        'usable_rows': usable_rows,
        'usable_fraction': usable_rows / row_count if row_count else 0.0,
        'wall_time_s': wall_seconds,
        'rows_per_second': row_count / wall_seconds if wall_seconds > 0 else 0.0,
        'peak_rss_bytes': peak_rss,
        'peak_rss_gib': peak_rss / 1024**3,
        'parquet_path': str(parquet_path),
    })
    _atomic_write_text(manifest_path, json.dumps(summary, indent=2, sort_keys=True) + '\n')
    return {
        'day': day_str,
        'status': 'built',
        'root': str(selected_root),
        'window_count': len(windows),
        'row_count': row_count,
        'usable_rows': usable_rows,
        'wall_time_s': wall_seconds,
        'rows_per_second': summary['rows_per_second'],
        'peak_rss_bytes': peak_rss,
        'peak_rss_gib': summary['peak_rss_gib'],
        'parquet_path': str(parquet_path),
    }


def build_range(l2_roots: list[Path], data_dir: Path, extra: Path | None,
                date_from: date, date_to: date, out: Path, *, workers: int = 1,
                min_free_ram_gb: float = 15.0, max_rss_gb: float = 5.0,
                max_seconds: float = 2400.0, low_priority: bool = False) -> dict:
    if date_from > date_to:
        raise ValueError('--from must not be after --to')
    if type(workers) is not int or not (1 <= workers <= 64):
        raise ValueError('--workers must be an integer from 1 to 64')
    roots = [Path(root) for root in l2_roots]
    if not roots:
        raise ValueError('at least one --l2-root is required')
    for root in roots:
        if not root.is_absolute():
            raise ValueError(f'--l2-root must be absolute: {root}')
        _raw_dir(root.resolve())
    if not data_dir.is_dir():
        raise ValueError(f'--data-dir must be a directory: {data_dir}')
    if extra is not None and not extra.is_dir():
        raise ValueError(f'--extra-klines-dir must be a directory: {extra}')
    out = Path(out).resolve()
    worktree = ROOT.resolve()
    if out.is_relative_to(worktree):
        raise ValueError(f'output directory must be outside the worktree: {out}')
    protected = [root.resolve() for root in roots] + [data_dir.resolve()]
    if extra is not None:
        protected.append(extra.resolve())
    if any(out.is_relative_to(path) or path.is_relative_to(out) for path in protected):
        raise ValueError(f'output cannot overlap an input root: {out}')

    days = [date_from + timedelta(days=offset)
            for offset in range((date_to - date_from).days + 1)]
    for day in days:
        if not any(_has_day(_raw_dir(root.resolve()), day) for root in roots):
            raise ValueError(f'no l2 root has data for day {day.isoformat()}')
    out.mkdir(parents=True, exist_ok=True)
    tasks = [{
        'day': day.isoformat(),
        'data_dir': str(data_dir.resolve()),
        'extra_klines_dir': None if extra is None else str(extra.resolve()),
        'l2_roots': [str(root.resolve()) for root in roots],
        'out': str(out),
        'min_free_ram_gb': min_free_ram_gb,
        'max_rss_gb': max_rss_gb,
        'max_seconds': max_seconds,
        'low_priority': low_priority,
    } for day in days]
    results = []
    if workers == 1 or len(tasks) == 1:
        for task in tasks:
            results.append(_build_day(task))
    else:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            results = list(executor.map(_build_day, tasks))
    manifest = {
        'schema_version': SCHEMA_VERSION,
        'data_dir': str(data_dir.resolve()),
        'extra_klines_dir': None if extra is None else str(extra.resolve()),
        'l2_roots': [str(root.resolve()) for root in roots],
        'date_from': date_from.isoformat(),
        'date_to': date_to.isoformat(),
        'workers': workers,
        'days': {item['day']: item for item in results},
    }
    _atomic_write_text(out / 'manifest.json',
                       json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    return manifest


def cli_main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog='l2_zone_build.py',
        description='Resumable S7 builder of causal L2 zone-event feature days '
                    '(one Parquet per UTC day, read-only inputs).',
        epilog='Exit codes: 0 built/skipped, 2 invalid inputs/IO, 3 resource abort.')
    parser.add_argument('--l2-root', action='append', required=True, type=Path,
                        help='Absolute read-only root containing btcusdt/depth_l2_raw '
                             '(repeatable; first root with the day wins).')
    parser.add_argument('--data-dir', type=Path, default=Path('data'),
                        help='Read-only data root containing btcusdt/klines_1m.')
    parser.add_argument('--extra-klines-dir', type=Path,
                        help='Optional daily 1m klines directory filling missing slots.')
    parser.add_argument('--from', dest='date_from', required=True,
                        help='Inclusive UTC start day YYYY-MM-DD.')
    parser.add_argument('--to', dest='date_to', required=True,
                        help='Inclusive UTC end day YYYY-MM-DD.')
    parser.add_argument('--out', required=True, type=Path,
                        help='Output directory outside the worktree.')
    parser.add_argument('--workers', type=int, default=1,
                        help='Parallel UTC days (1–64, default 1).')
    parser.add_argument('--min-free-ram-gb', type=float, default=15.0)
    parser.add_argument('--max-rss-gb', type=float, default=5.0)
    parser.add_argument('--max-seconds', type=float, default=2400.0,
                        help='Per-day wall-clock budget in seconds.')
    parser.add_argument('--low-priority', action='store_true')
    args = parser.parse_args(argv)
    try:
        for name in ('min_free_ram_gb', 'max_rss_gb', 'max_seconds'):
            value = getattr(args, name)
            if (not math.isfinite(value) or value < 0
                    or (name != 'min_free_ram_gb' and value == 0)):
                raise ValueError(f'invalid --{name.replace("_", "-")}')
        date_from = _parse_date(args.date_from)
        date_to = _parse_date(args.date_to)
        manifest = build_range(
            args.l2_root, args.data_dir, args.extra_klines_dir,
            date_from, date_to, args.out, workers=args.workers,
            min_free_ram_gb=args.min_free_ram_gb, max_rss_gb=args.max_rss_gb,
            max_seconds=args.max_seconds, low_priority=args.low_priority)
        for day in sorted(manifest['days']):
            item = manifest['days'][day]
            print(f"{day} {item['status']} root={item['root']} "
                  f"windows={item['window_count']} rows={item['row_count']} "
                  f"usable={item['usable_rows']} wall_s={item['wall_time_s']:.2f} "
                  f"rows_per_s={item['rows_per_second']:.1f} "
                  f"peak_rss_gib={item['peak_rss_gib']:.3f}")
        return 0
    except Exception as exc:
        from backend_nautilus.analysis.edge_scan.safety import InsufficientMemory
        if isinstance(exc, (InsufficientMemory, MemoryError)):
            print(f'l2_zone_build: {exc}', file=sys.stderr)
            return 3
        if isinstance(exc, (OSError, ValueError)):
            print(f'l2_zone_build: error: {exc}', file=sys.stderr)
            return 2
        raise


if __name__ == '__main__':
    raise SystemExit(cli_main())
