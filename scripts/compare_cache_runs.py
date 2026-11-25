"""Read-only comparison of explicitly identified Cribado cache artifacts."""
import argparse
import json
import math
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend_nautilus.backtest.cache import CacheKey, CacheStorage


def equal(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, float):
        return (math.isnan(a) and math.isnan(b)) or (a == b and (a != 0 or math.copysign(1, a) == math.copysign(1, b)))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)):
        return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
    return a == b


def load(directory, day, code_hash):
    paths = list(directory.glob(f'{day}__BTCUSDT__{code_hash}__*.pkl.gz'))
    if not paths:
        return None
    if len(paths) != 1:
        raise ValueError('ambiguous artifacts')
    parts = paths[0].name[:-7].split('__')
    if len(parts) != 6:
        raise ValueError('invalid filename')
    key = CacheKey(parts[0], parts[1], parts[2], parts[3], parts[4], engine_order_hash=parts[5])
    result = CacheStorage(directory).load(key)
    if result is None:
        raise ValueError('unreadable artifact')
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for option in ('old-dir', 'old-hash', 'new-dir', 'new-hash', 'from', 'to', 'out'):
        p.add_argument('--' + option, required=True)
    p.add_argument('--limit', type=int, default=20)
    a = p.parse_args()
    old, new, out = Path(a.old_dir).resolve(), Path(a.new_dir).resolve(), Path(a.out).resolve()
    if any(part.lower() == 'data' for part in out.parts) or out.is_relative_to(old) or out.is_relative_to(new):
        p.error('output must be outside cache and data directories')
    try:
        start, end = date.fromisoformat(a.__dict__['from']), date.fromisoformat(a.to)
        if start > end or a.limit < 0:
            raise ValueError()
    except ValueError:
        p.error('invalid range or limit')
    days = []
    while start <= end:
        day = start.isoformat()
        entry = {'day': day, 'differences': [], 'differing_keys': {}}
        try:
            left, right = load(old, day, a.old_hash), load(new, day, a.new_hash)
            if left is None or right is None:
                entry['status'] = 'MISSING_OLD' if left is None else 'MISSING_NEW'
            else:
                entry['metadata'] = {k: {'old': left.metadata.get(k), 'new': right.metadata.get(k)} for k in ('warmup_days', 'chunk_start_day')}
                missing = object()
                def diff(ts, key, x, y):
                    if type(x) is type(y) and isinstance(x, dict):
                        for child in sorted(x.keys() | y.keys(), key=repr):
                            diff(ts, f'{key}.{child}' if key else str(child), x.get(child, missing), y.get(child, missing))
                        return
                    if type(x) is type(y) and isinstance(x, (list, tuple)):
                        for i in range(max(len(x), len(y))):
                            diff(ts, f'{key}[{i}]', x[i] if i < len(x) else missing, y[i] if i < len(y) else missing)
                        return
                    if x is missing or y is missing or not equal(x, y):
                        entry['differing_keys'][key] = entry['differing_keys'].get(key, 0) + 1
                        if len(entry['differences']) < a.limit:
                            entry['differences'].append({'timestamp': ts, 'key': key, 'old': '<missing>' if x is missing else repr(x), 'new': '<missing>' if y is missing else repr(y)})
                diff(None, 'snapshot_count', len(left.snapshots), len(right.snapshots))
                for x, y in zip(left.snapshots, right.snapshots):
                    diff(x.timestamp_ms, 'timestamp', x.timestamp_ms, y.timestamp_ms)
                    diff(x.timestamp_ms, '', x.values, y.values)
                    diff(x.timestamp_ms, 'values_post_htf', x.metadata.get('values_post_htf', {}), y.metadata.get('values_post_htf', {}))
                entry['status'] = 'DIFFERENT' if entry['differing_keys'] else 'IDENTICAL'
        except Exception as exc:
            entry['status'], entry['error'] = 'UNREADABLE', str(exc)
        days.append(entry)
        start += timedelta(days=1)
    summary = {status: sum(d['status'] == status for d in days) for status in ('IDENTICAL', 'DIFFERENT', 'MISSING_OLD', 'MISSING_NEW', 'UNREADABLE')}
    out.write_text(json.dumps({'days': days, 'summary': summary}, indent=2), encoding='utf-8')
    return int(summary['IDENTICAL'] != len(days))


if __name__ == '__main__':
    sys.exit(main())
