"""Inspect recorded trade and raw depth inputs without modifying them."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from backend_nautilus.audit.provenance import build_manifest, source_entry
from backend_nautilus.backtest.data_coverage import _inclusive_dates
from backend_nautilus.backtest.l2_manifest import _COLUMNS

_REQUIRED = {'timestamp', 'price', 'quantity', 'is_buyer_maker'}


def _trade_day(day, frame):
    missing = sorted(_REQUIRED - set(frame.columns))
    report = {'date': day, 'missing_day': False, 'rows': len(frame), 'missing_columns': missing,
              'first_ts': None, 'last_ts': None, 'price_nan': 0, 'price_inf': 0,
              'quantity_nan': 0, 'quantity_inf': 0, 'price_nonpositive': 0,
              'quantity_negative': 0, 'quantity_zero': 0, 'timestamp_out_of_order': 0,
              'timestamp_ties': 0, 'ties_id_nondecreasing': None,
              'duplicate_agg_trade_id': 0, 'id_jumps': 0, 'id_jump_intervals': [],
              'max_time_gap_ms': None, 'invalid_values': 0}
    for col in ('price', 'quantity'):
        if col in frame:
            values = pd.to_numeric(frame[col], errors='coerce')
            report[col + '_nan'] = int(values.isna().sum())
            report[col + '_inf'] = int(np.isinf(values).sum())
            if col == 'price':
                report['price_nonpositive'] = int((values <= 0).sum())
            else:
                report['quantity_negative'] = int((values < 0).sum())
                report['quantity_zero'] = int((values == 0).sum())
    if 'timestamp' in frame:
        ts = pd.to_numeric(frame.timestamp, errors='coerce')
        report['invalid_values'] += int(ts.isna().sum() + np.isinf(ts).sum())
        if len(ts) and ts.notna().all() and np.isfinite(ts).all():
            report['first_ts'], report['last_ts'] = int(ts.iloc[0]), int(ts.iloc[-1])
            delta = ts.diff()
            report['timestamp_out_of_order'] = int((delta < 0).sum())
            report['timestamp_ties'] = int((delta == 0).sum())
            report['max_time_gap_ms'] = int(max(0, delta.max())) if len(ts) > 1 else 0
            if 'agg_trade_id' in frame:
                ids = pd.to_numeric(frame.agg_trade_id, errors='coerce')
                report['ties_id_nondecreasing'] = bool(((ids.diff() >= 0) | (delta != 0)).all()) if ids.notna().all() else False
    if 'is_buyer_maker' in frame:
        report['invalid_values'] += int(frame.is_buyer_maker.isna().sum())
    if 'agg_trade_id' in frame:
        ids = pd.to_numeric(frame.agg_trade_id, errors='coerce')
        report['invalid_values'] += int(ids.isna().sum() + np.isinf(ids).sum())
        report['duplicate_agg_trade_id'] = int(ids.duplicated().sum())
        jumps = ids.diff() > 1
        report['id_jumps'] = int(jumps.sum())
        report['id_jump_intervals'] = [[int(ids.iloc[i-1]), int(ids.iloc[i])] for i in range(1, len(ids)) if jumps.iloc[i]][:5]
    return report


def _l2(root, symbol, dates, entries):
    base = root / symbol / 'depth_l2_raw'
    events, issues = [], []
    for kind in ('checkpoint', 'diff'):
        for day in dates:
            folder = base / kind
            flat = folder / (day + '.parquet')
            paths = ([flat] if flat.is_file() else []) + sorted(p for p in (folder / day).glob('*.parquet') if not p.name.startswith('tmp'))
            for path in paths:
                try:
                    frame = pd.read_parquet(path)
                    entries.append(source_entry(root, path, kind, frame))
                    missing = sorted(set(_COLUMNS[kind]) - set(frame.columns))
                    if missing:
                        issues.append({'path': path.relative_to(root).as_posix(), 'missing_columns': missing})
                        continue
                    rows = frame.to_dict('records')
                    scalar = ('timestamp', 'last_u') if kind == 'checkpoint' else ('timestamp', 'U', 'u', 'pu')
                    for row in rows:
                        for column in scalar:
                            value = row[column]
                            if value is None or not np.isfinite(value) or int(value) != value:
                                raise ValueError('invalid sequence value')
                    for row in rows:
                        events.append((int(row['timestamp']), 0 if kind == 'checkpoint' else 1, int(row.get('last_u', row.get('U', 0))), int(row.get('u', row.get('last_u', 0))), len(events), kind, row))
                except (ValueError, TypeError, OSError, OverflowError):
                    issues.append({'path': path.relative_to(root).as_posix(), 'error': 'invalid parquet or values'})
    start = int(datetime.fromisoformat(dates[0]).replace(tzinfo=timezone.utc).timestamp() * 1000)
    end = int((datetime.fromisoformat(dates[-1]).replace(tzinfo=timezone.utc) + timedelta(days=1)).timestamp() * 1000) - 1
    events.sort(key=lambda x: x[:5])
    events = [event for event in events if start <= event[0] <= end]
    result = {'status': 'AVAILABLE' if events or issues else 'UNAVAILABLE', 'segments': [], 'gaps': 0,
              'diffs_applied': 0, 'diffs_suppressed': 0, 'diffs_stale': 0, 'issues': issues}
    if not events:
        return result
    state, reason, last, seed = 'INVALID_GAP', 'before_snapshot', None, None
    segment_start = start
    def transition(timestamp, new_state, new_reason):
        nonlocal state, reason, segment_start
        if (state, reason) != (new_state, new_reason):
            if timestamp > segment_start:
                result['segments'].append({'start_ts': segment_start, 'end_ts': timestamp - 1, 'status': state, 'reason': reason})
            segment_start, state, reason = timestamp, new_state, new_reason
    for ts, _, _, _, _, kind, row in events:
        if kind == 'checkpoint':
            last = seed = int(row['last_u'])
            transition(ts, 'VALID', None)
        elif state != 'VALID':
            result['diffs_suppressed'] += 1
        elif int(row['u']) <= seed:
            result['diffs_stale'] += 1
        elif int(row['pu']) != last:
            result['gaps'] += 1
            result['diffs_suppressed'] += 1
            transition(ts, 'INVALID_GAP', 'pu_discontinuity')
            last = None
        else:
            result['diffs_applied'] += 1
            last = int(row['u'])
    result['segments'].append({'start_ts': segment_start, 'end_ts': end, 'status': state, 'reason': reason})
    return result


def audit_inputs(root, symbol, date_from, date_to, include_l2=False):
    root = Path(root)
    dates = _inclusive_dates(date_from, date_to)
    entries, days, cross = [], [], []
    fail = missing = False
    previous = None
    for day in dates:
        path = root / symbol / 'aggTrades' / (day + '.parquet')
        if not path.is_file():
            days.append({'date': day, 'missing_day': True})
            missing = True
            previous = None
            continue
        try:
            frame = pd.read_parquet(path)
            entries.append(source_entry(root, path, 'agg_trade', frame))
            result = _trade_day(day, frame)
        except (ValueError, TypeError, OSError, OverflowError):
            days.append({'date': day, 'missing_day': False, 'error': 'invalid parquet or values'})
            fail = True
            previous = None
            continue
        days.append(result)
        fail |= bool(result['missing_columns'] or any(result[k] for k in ('price_nan', 'price_inf', 'quantity_nan', 'quantity_inf', 'price_nonpositive', 'quantity_negative', 'timestamp_out_of_order', 'duplicate_agg_trade_id', 'invalid_values')) or result['ties_id_nondecreasing'] is False)
        if len(frame) and 'agg_trade_id' in frame and frame.agg_trade_id.notna().all():
            first, last = int(frame.agg_trade_id.iloc[0]), int(frame.agg_trade_id.iloc[-1])
            if previous is not None:
                cross.append({'previous_day': previous[0], 'day': day, 'previous_last_id': previous[1], 'first_id': first, 'continuous': first == previous[1] + 1})
            previous = (day, last)
        else:
            previous = None
    depth = _l2(root, symbol, dates, entries) if include_l2 else {'status': 'NOT_REQUESTED'}
    # A pu discontinuity or unreadable file is an integrity anomaly (FAIL).
    # The 'before_snapshot' segment is a declared, expected invalid period
    # (book not seeded yet): it is reported but does not fail the audit.
    fail |= bool(depth.get('gaps') or depth.get('issues'))
    quality = {'status': 'FAIL' if fail else 'UNKNOWN' if missing else 'PASS', 'days': days,
               'cross_day_id_continuity': cross, 'l2': depth,
               'quote_source': 'synthetic_from_aggTrades', 'spread_observed': False,
               'quote_note': 'Native-bracket replay builds bid=ask=last-trade quotes; spread is not observed.'}
    return quality, build_manifest(entries)
