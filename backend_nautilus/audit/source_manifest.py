"""Observational source fingerprints; not a production cache gate."""
import datetime as dt
import hashlib
import json
import math
import os
import re
import subprocess
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

CACHE_BUILD_REQUIRED_FEEDS = frozenset(('aggTrades', 'klines_1m', 'oi_history', 'liquidations', 'net_positions', 'funding_rate'))

REQUIRED_COLUMNS = {
    'aggTrades': {'agg_trade_id': 'int', 'price': 'number', 'quantity': 'number', 'timestamp': 'int', 'is_buyer_maker': 'bool'},
    'oi_history': {'timestamp': 'int', 'sum_open_interest': 'number'},
    'net_positions': {'timestamp': 'int', 'longAccount': 'number', 'shortAccount': 'number'},
    'liquidations': {'timestamp': 'int', 'price': 'number', 'quantity': 'number', 'side': 'string'},
    'klines_1m': {'open_time': 'int', **{k: 'number' for k in ('open', 'high', 'low', 'close', 'volume')}},
    'funding_rate': {'timestamp': 'int', 'funding_rate': 'number'},
}


def _hash(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def build_source_manifest(path, *, feed, symbol, utc_day, data_root, expected_empty=False, now=None, requested_range=None):
    original_root = Path(os.path.abspath(data_root))
    relative = Path(os.path.abspath(path)).relative_to(original_root).as_posix()
    root = Path(data_root).resolve()
    path = root / relative
    path.resolve().relative_to(root)
    result = dict(manifest_schema='rtb-source-manifest/v1', path=relative, feed=feed, symbol=symbol, utc_day=utc_day, source_file_sha256=None, size=None, row_count=None, min_event_ts=None, max_event_ts=None, timestamp_unit='ms', timestamp_unit_suspect=False, rows_outside_utc_day=False, schema_fingerprint=None, id_first=None, id_last=None, completeness='missing', ingestion_producer_revision=None, limitations=[])
    if requested_range is not None:
        result['requested_range'] = list(requested_range)
    result['inspected_by_revision'] = None
    result['limitations'].append('ingestion_producer_revision unavailable from source')
    try:
        result['inspected_by_revision'] = subprocess.check_output(['git', 'rev-parse', 'HEAD'], stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        result['limitations'].append('inspected_by_revision unavailable')
    if not path.is_file():
        result['limitations'].append('source missing')
        result['self_hash'] = hashlib.sha256(_canonical(result)).hexdigest()
        return result
    result['source_file_sha256'] = _hash(path)
    result['size'] = path.stat().st_size
    if feed == 'funding_rate':
        import pyarrow as pa
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(payload, dict) or not isinstance(payload.get('rows'), list):
                raise ValueError('invalid funding payload')
        except (ValueError, OSError):
            payload = {'rows': []}
        raw_rows = payload['rows']
        malformed = any(not isinstance(r, (list, tuple)) or len(r) != 2 or type(r[0]) is not int or type(r[1]) not in (int, float) or not math.isfinite(r[1]) for r in raw_rows)
        rows = [r for r in raw_rows if isinstance(r, (list, tuple)) and len(r) == 2 and type(r[0]) is int and type(r[1]) in (int, float) and math.isfinite(r[1])]
        from backend_nautilus.backtest.funding_rates import _RATE_ABS_CAP
        rate_bad = any(abs(r[1]) > _RATE_ABS_CAP for r in rows)
        if rate_bad:
            result['limitations'].append('funding_rate_out_of_range')
        if malformed:
            result['limitations'].append('funding_malformed_rows')
        symbol_bad = not isinstance(payload.get('symbol'), str) or payload['symbol'].lower() != symbol.lower()
        if symbol_bad:
            result['limitations'].append('symbol_mismatch')
        table = pa.table({'timestamp': [r[0] for r in rows], 'funding_rate': [r[1] for r in rows]})
    else:
        table = pq.read_table(path)
    result['row_count'] = table.num_rows
    import pyarrow as pa
    def usable(name, kind):
        if name not in table.column_names:
            return False
        typ = table.schema.field(name).type
        return {'int': pa.types.is_integer, 'number': lambda t: pa.types.is_integer(t) or pa.types.is_floating(t), 'bool': pa.types.is_boolean, 'string': lambda t: pa.types.is_string(t) or pa.types.is_large_string(t)}[kind](typ)
    required = REQUIRED_COLUMNS.get(feed)
    schema_unusable = required is None or any(not usable(name, kind) for name, kind in required.items())
    if feed in ('klines_1m', 'oi_history', 'net_positions') and table.num_rows and required:
        schema_unusable = schema_unusable or any(name in table.column_names and table[name].null_count == table.num_rows for name, kind in required.items() if kind == 'number')
    if schema_unusable:
        result['limitations'].append('schema_unusable')
    result['schema_fingerprint'] = hashlib.sha256(_canonical([f'{f.name}:{f.type}' for f in table.schema])).hexdigest()
    column = 'open_time' if feed == 'klines_1m' else 'timestamp'
    values = table[column].to_pylist() if usable(column, 'int') else []
    valid = [v for v in values if v is not None]
    if valid:
        result['min_event_ts'], result['max_event_ts'] = min(valid), max(valid)
        result['timestamp_unit_suspect'] = min(valid) < 1577836800000 or max(valid) >= 2082758400000
        if utc_day is not None:
            start = int(dt.datetime.fromisoformat(utc_day).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
            result['rows_outside_utc_day'] = min(valid) < start or max(valid) >= start + 86400000
    else:
        result['limitations'].append('event timestamps unavailable')
    if feed == 'aggTrades' and table.num_rows and usable('agg_trade_id', 'int'):
        ids = table['agg_trade_id'].to_pylist()
        result['id_first'], result['id_last'] = ids[0], ids[-1]
    else:
        result['limitations'].append('id fields not applicable or unavailable')
    expected = {'klines_1m': 1440, 'oi_history': 288, 'net_positions': 288}.get(feed)
    range_bad = False
    if feed == 'funding_rate':
        if requested_range is None:
            result['limitations'].append('expected funding range not supplied')
            range_bad = True
        else:
            first, last = (dt.date.fromisoformat(d) for d in requested_range)
            start_ms = int(dt.datetime.combine(first, dt.time(), dt.timezone.utc).timestamp() * 1000)
            end_ms = int(dt.datetime.combine(last + dt.timedelta(days=1), dt.time(), dt.timezone.utc).timestamp() * 1000)
            slots = list(range(start_ms, end_ms, 28800000))
            selected = [r for r in rows if isinstance(r[0], int) and start_ms <= r[0] < end_ms]
            from backend_nautilus.backtest.funding_rates import _validate_rows, FundingTableError
            try:
                _validate_rows(selected, str(path))
                loader_bad = False
            except FundingTableError:
                loader_bad = True
            range_bad = (last < first or [r[0] for r in selected] != slots or loader_bad or values != sorted(values) or len(values) != len(set(values)) or symbol_bad or malformed or rate_bad)
            if range_bad:
                result['limitations'].append('funding_cadence_incomplete')
    cadence_bad = False
    if expected is not None:
        step = 86400000 // expected
        cadence_bad = utc_day is None or len(valid) != expected or len(set(valid)) != expected or any((v - start) % step != 0 for v in valid)
        if cadence_bad:
            result['limitations'].append('cadence_slots_incomplete')
    incomplete = schema_unusable or range_bad or not valid or len(valid) != len(values) or result['timestamp_unit_suspect'] or result['rows_outside_utc_day'] or cadence_bad
    now = now if now is not None else dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        raise ValueError('now must be timezone-aware')
    closed_day = utc_day if utc_day is not None else (requested_range[1] if requested_range else None)
    closed = closed_day is not None and dt.datetime.fromisoformat(closed_day).replace(tzinfo=dt.timezone.utc) + dt.timedelta(days=1) < now
    if not closed:
        result['limitations'].append('day_open_at_inspection')
        result['completeness'] = 'partial'
    elif expected_empty and feed in ('aggTrades', 'liquidations') and table.num_rows == 0 and not schema_unusable:
        result['completeness'] = 'expected_empty'
    elif incomplete:
        result['completeness'] = 'partial'
    elif feed in ('aggTrades', 'liquidations'):
        result['completeness'] = 'closed_utc_day_unverified_coverage'
    else:
        result['completeness'] = 'closed_utc_day_verified'
    result['self_hash'] = hashlib.sha256(_canonical(result)).hexdigest()
    return result


def build_dataset_manifest(entries, inventory=None):
    entries = sorted(entries, key=lambda x: _canonical(x))
    hashes = sorted(hashlib.sha256(_canonical(entry)).hexdigest() for entry in entries)
    binding = {'source_manifest_hash': hashes, 'inventory': inventory}
    return {'entries': entries, **binding, 'root': hashlib.sha256(_canonical(binding)).hexdigest()}


def verify_manifest(manifest, data_root, *, now=None, profile=None):
    if profile not in (None, 'cache_build'):
        raise ValueError('unknown dependency profile')
    data_root = Path(data_root).resolve()
    if not isinstance(manifest, dict):
        return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['invalid manifest structure']}
    entries = manifest.get('entries', [manifest])
    if not isinstance(entries, list) or not entries:
        return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['invalid manifest entries']}
    required = {'manifest_schema', 'path', 'feed', 'symbol', 'utc_day', 'source_file_sha256', 'size', 'row_count', 'completeness', 'self_hash'}
    for entry in entries:
        if not isinstance(entry, dict) or not required.issubset(entry) or entry.get('manifest_schema') != 'rtb-source-manifest/v1':
            return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['invalid manifest schema or missing fields']}
        missing = entry['completeness'] == 'missing'
        digest = entry['source_file_sha256']
        valid_digest = isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest) is not None
        valid_numbers = all((missing and entry[k] is None) or (type(entry[k]) is int and entry[k] >= 0) for k in ('size', 'row_count'))
        name = entry['path']
        if not ((missing and digest is None) or valid_digest) or not valid_numbers or not isinstance(name, str) or not name or Path(name).is_absolute() or Path(name).drive:
            return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['invalid manifest field type or path']}
        content = {k: v for k, v in entry.items() if k != 'self_hash'}
        if entry['self_hash'] != hashlib.sha256(_canonical(content)).hexdigest():
            return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['manifest integrity mismatch']}
    changed, incomplete = [], []
    unverified_coverage = False
    if 'entries' in manifest:
        inventory = manifest.get('inventory')
        expected = build_dataset_manifest(entries, inventory)
        if manifest.get('source_manifest_hash') != expected['source_manifest_hash'] or manifest.get('root') != expected['root']:
            return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['manifest integrity mismatch']}
        if not isinstance(inventory, dict) or not isinstance(inventory.get('symbol'), str) or not inventory['symbol'] or not isinstance(inventory.get('feeds'), list) or not inventory['feeds'] or not isinstance(inventory.get('days'), list) or not inventory['days'] or any(not isinstance(f, str) or not f for f in inventory['feeds']) or any(d is not None and not isinstance(d, str) for d in inventory['days']):
            return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['invalid or missing inventory']}
        try:
            days = inventory['days']
            if any(not isinstance(day, str) or dt.date.fromisoformat(day).isoformat() != day for day in days) or days != sorted(set(days)) or any((dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days != 1 for a, b in zip(days, days[1:])):
                raise ValueError('invalid days')
        except (ValueError, TypeError):
            return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['inventory integrity mismatch: invalid days']}
        if len(set(inventory['feeds'])) != len(inventory['feeds']):
            return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['inventory integrity mismatch: duplicate feeds']}
        keys = [(e['symbol'], e['feed'], e['utc_day']) for e in entries]
        if len(set(keys)) != len(keys):
            return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['duplicate inventory entry']}
        wanted = {(inventory['symbol'], f, d) for f in inventory['feeds'] for d in ([None] if f == 'funding_rate' else inventory['days'])}
        if set(keys) != wanted:
            return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['inventory missing or unexpected entries']}
    for entry in entries:
        if entry.get('manifest_schema') != 'rtb-source-manifest/v1':
            incomplete.append('invalid manifest schema')
            continue
        if 'entries' in manifest:
            canonical = f"{entry['symbol'].lower()}/{entry['feed']}/" + ('funding_rates.json' if entry['feed'] == 'funding_rate' else f"{entry['utc_day']}.parquet")
            if entry['path'] != canonical:
                incomplete.append(entry['path'] + ': inventory integrity mismatch: noncanonical path')
                continue
        path = data_root / entry['path']
        if not path.resolve().is_relative_to(data_root):
            incomplete.append(entry['path'] + ': path escapes data root')
            continue
        if not path.is_file():
            incomplete.append(entry['path'] + ': missing')
        elif _hash(path) != entry['source_file_sha256']:
            changed.append(entry['path'] + ': bytes changed')
        else:
            try:
                requested_range = entry.get('requested_range')
                if entry['feed'] == 'funding_rate' and 'entries' in manifest:
                    days = inventory['days']
                    if not days or None in days or requested_range != [min(days), max(days)]:
                        incomplete.append(entry['path'] + ': inventory integrity mismatch: funding range does not match inventory')
                        continue
                rebuilt = build_source_manifest(path, feed=entry['feed'], symbol=entry['symbol'], utc_day=entry['utc_day'], data_root=data_root, expected_empty=entry['completeness'] == 'expected_empty', now=now, requested_range=requested_range)
            except (ValueError, TypeError, KeyError, OSError, pa.ArrowException) as exc:
                incomplete.append(entry['path'] + ': cannot inspect source: ' + str(exc))
                continue
            fields = ('size', 'row_count', 'min_event_ts', 'max_event_ts', 'timestamp_unit', 'timestamp_unit_suspect', 'rows_outside_utc_day', 'schema_fingerprint', 'id_first', 'id_last', 'completeness')
            mismatches = [field for field in fields if field not in entry or entry[field] != rebuilt[field]]
            for flag in ('schema_unusable', 'cadence_slots_incomplete', 'event timestamps unavailable', 'symbol_mismatch', 'funding_cadence_incomplete', 'funding_malformed_rows'):
                if (flag in entry.get('limitations', [])) != (flag in rebuilt['limitations']):
                    mismatches.append(flag)
            if mismatches == ['completeness'] and entry['completeness'] == 'partial' and rebuilt['completeness'] != 'partial':
                incomplete.append(entry['path'] + ': re-inspect: day closed after inspection')
            elif mismatches:
                changed.append(entry['path'] + ': changed fields: ' + ', '.join(mismatches))
            elif entry['feed'] in ('aggTrades', 'liquidations') and entry['completeness'] in ('closed_utc_day_unverified_coverage', 'expected_empty'):
                unverified_coverage = True
            elif entry['completeness'] not in ('closed_utc_day_verified', 'expected_empty'):
                incomplete.append(entry['path'] + ': incomplete')
    missing_feeds = sorted(CACHE_BUILD_REQUIRED_FEEDS - {e['feed'] for e in entries})
    scope = {'profile': profile, 'missing_feeds': missing_feeds, 'complete': profile == 'cache_build' and not missing_feeds}
    if profile == 'cache_build' and missing_feeds:
        incomplete.append('cache_build dependency feeds missing: ' + ', '.join(missing_feeds))
    return {'status': 'SOURCE_CHANGED' if changed else 'SOURCE_INCOMPLETE' if incomplete else ('CERTIFIED_SOURCE_UNVERIFIED_COVERAGE' if unverified_coverage else 'CERTIFIED_SOURCE') if profile == 'cache_build' else 'CERTIFIED_INVENTORY_ONLY', 'reasons': changed + incomplete, 'dependency_scope': scope}


def classify_legacy_cache_artifact(cache_file):
    return 'SIDECAR_PRESENT' if Path(str(cache_file) + '.source.json').exists() else 'LEGACY_UNCERTIFIED'


def write_sidecar(cache_file, dataset_manifest):
    path = Path(str(cache_file) + '.source.json')
    path.write_bytes(_canonical(dataset_manifest))
    return path
