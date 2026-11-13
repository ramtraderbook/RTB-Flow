"""Bounded observations of canonical replay input files, not consumption proof."""
from __future__ import annotations

import hashlib
import math
from datetime import datetime, timezone
from pathlib import Path

from backend_nautilus.backtest.data_coverage import _inclusive_dates

_MAX_BYTES = 64 * 1024 * 1024
_MAX_ROWS = 2_000_000
_MAX_TOTAL_BYTES = 256 * 1024 * 1024
_MAX_DAYS = 366


def _day_evidence(path: Path, day: str, budget: list[int], feed: str) -> dict:
    result = {"status": "unreadable", "rows": None, "first_ts": None, "last_ts": None, "sha256": None}
    try:
        if path.is_symlink():
            return {**result, "status": "unknown", "reason": "symlink"}
        before = path.stat()
        if before.st_size > _MAX_BYTES:
            return {**result, "status": "unknown", "reason": "file_too_large"}
        if before.st_size > budget[0]:
            return {**result, "status": "unknown", "reason": "inspection_budget_exceeded"}
        budget[0] -= before.st_size
        digest = hashlib.sha256()
        with path.open('rb') as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
        result['sha256'] = digest.hexdigest()
        try:
            import pyarrow.parquet as pq
        except ImportError:
            return {**result, "status": "unknown", "reason": "parquet_reader_unavailable"}
        parquet = pq.ParquetFile(path)
        count = parquet.metadata.num_rows
        result['rows'] = count
        if count > _MAX_ROWS:
            return {**result, "status": "unknown", "reason": "row_limit"}
        if count == 0:
            result['status'] = 'empty'
        else:
            columns = set(parquet.schema_arrow.names)
            if 'timestamp' not in columns:
                return {**result, 'reason': 'missing_timestamp'}
            if feed == 'oi' and not ({'sum_open_interest', 'sumOpenInterest'} & columns):
                return {**result, 'reason': 'missing_payload_columns'}
            if feed == 'force_order' and not {'price', 'quantity', 'side'} <= columns:
                return {**result, 'reason': 'missing_payload_columns'}
            start = int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)
            first = None
            last = None
            payload = ([next(name for name in ('sum_open_interest', 'sumOpenInterest') if name in columns)]
                       if feed == 'oi' else ['price', 'quantity'])
            selected = ['timestamp', *payload, *(['side'] if feed == 'force_order' else [])]
            for batch in parquet.iter_batches(columns=selected, batch_size=65536):
                if feed == 'force_order' and any(value is None for value in batch.column(batch.schema.get_field_index('side')).to_pylist()):
                    return {**result, 'reason': 'invalid_payload'}
                for column in payload:
                    for item in batch.column(batch.schema.get_field_index(column)).to_pylist():
                        try:
                            if item is None or isinstance(item, bool) or not math.isfinite(float(item)):
                                return {**result, 'reason': 'invalid_payload'}
                        except (TypeError, ValueError, OverflowError):
                            return {**result, 'reason': 'invalid_payload'}
                for value in batch.column(batch.schema.get_field_index('timestamp')).to_pylist():
                    if isinstance(value, bool) or not isinstance(value, int) or not start <= value < start + 86400000:
                        return {**result, 'reason': 'invalid_timestamp'}
                    first = value if first is None else min(first, value)
                    last = value if last is None else max(last, value)
            if first is not None:
                result.update(status='verified', first_ts=first, last_ts=last)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            return {**result, "status": "unknown", "reason": "file_changed"}
    except (OSError, ValueError, TypeError, KeyError):
        return {**result, 'reason': 'inspection_failed'}
    except Exception:
        return {**result, 'reason': 'inspection_failed'}
    return result


def inspect_inputs(data_root: str | Path, date_from: str, date_to: str) -> dict:
    """Inspect requested parquet days at launch; never infer process consumption."""
    dates = _inclusive_dates(date_from, date_to)
    root = Path(data_root) / 'btcusdt'
    result = {'date_from': date_from, 'date_to': date_to}
    if len(dates) > _MAX_DAYS:
        for label in ('oi', 'force_order'):
            result[label] = {'status': 'unknown', 'dates_expected': dates, 'dates_covered': [], 'reason': 'window_limit'}
        return result
    budget = [_MAX_TOTAL_BYTES]
    for label, directory in (('oi', 'oi_history'), ('force_order', 'liquidations')):
        try:
            entries = {p.name: p for p in root.iterdir()}
            if directory not in entries:
                files = {}
            else:
                feed = entries[directory]
                if feed.is_symlink() or not feed.is_dir():
                    raise OSError('feed directory unavailable')
                files = {p.name: p for p in feed.iterdir()}
            days = {}
            for day in dates:
                file = files.get(f'{day}.parquet')
                days[day] = _day_evidence(file, day, budget, label) if file is not None else {
                    'status': 'missing', 'rows': None, 'first_ts': None, 'last_ts': None, 'sha256': None,
                }
            statuses = [entry['status'] for entry in days.values()]
            if 'unknown' in statuses:
                status = 'unknown'
            elif all(item == 'verified' for item in statuses):
                status = 'verified'
            elif all(item == 'missing' for item in statuses):
                status = 'absent'
            elif 'verified' not in statuses:
                status = 'unusable'
            else:
                status = 'partial'
            result[label] = {'status': status, 'dates_expected': dates,
                             'dates_covered': [day for day in dates if days[day]['status'] == 'verified'],
                             'days': days}
        except OSError:
            result[label] = {'status': 'unknown', 'dates_expected': dates, 'dates_covered': [], 'reason': 'directory_unavailable'}
    return result


def describe_inputs(date_from: str, date_to: str) -> dict:
    return {
        'date_from': date_from,
        'date_to': date_to,
        'oi': {'status': 'unknown', 'dates_covered': []},
        'force_order': {'status': 'unknown', 'dates_covered': []},
    }
