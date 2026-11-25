"""Observational source fingerprints; not a production cache gate."""
import datetime as dt
import hashlib
import json
import re
import subprocess
from pathlib import Path

import pyarrow.parquet as pq


def _hash(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def build_source_manifest(path, *, feed, symbol, utc_day, data_root, expected_empty=False):
    path, root = Path(path), Path(data_root)
    relative = path.resolve().relative_to(root.resolve()).as_posix()
    result = dict(manifest_schema='rtb-source-manifest/v1', path=relative, feed=feed, symbol=symbol, utc_day=utc_day, source_file_sha256=None, size=None, row_count=None, min_event_ts=None, max_event_ts=None, timestamp_unit='ms', timestamp_unit_suspect=False, rows_outside_utc_day=False, schema_fingerprint=None, id_first=None, id_last=None, completeness='missing', ingestion_producer_revision=None, limitations=[])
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
        rows = json.loads(path.read_text(encoding='utf-8'))['rows']
        table = pa.table({'timestamp': [r[0] for r in rows], 'funding_rate': [r[1] for r in rows]})
    else:
        table = pq.read_table(path)
    result['row_count'] = table.num_rows
    result['schema_fingerprint'] = hashlib.sha256(_canonical([f'{f.name}:{f.type}' for f in table.schema])).hexdigest()
    column = 'open_time' if feed == 'klines_1m' else 'timestamp'
    values = table[column].to_pylist()
    valid = [v for v in values if v is not None]
    if valid:
        result['min_event_ts'], result['max_event_ts'] = min(valid), max(valid)
        result['timestamp_unit_suspect'] = min(valid) < 1577836800000 or max(valid) >= 2082758400000
        if utc_day is not None:
            start = int(dt.datetime.fromisoformat(utc_day).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
            result['rows_outside_utc_day'] = min(valid) < start or max(valid) >= start + 86400000
    else:
        result['limitations'].append('event timestamps unavailable')
    if feed == 'aggTrades' and table.num_rows:
        ids = table['agg_trade_id'].to_pylist()
        result['id_first'], result['id_last'] = ids[0], ids[-1]
    else:
        result['limitations'].append('id fields not applicable or unavailable')
    expected = {'klines_1m': 1440, 'oi_history': 288, 'net_positions': 288}.get(feed)
    if feed == 'funding_rate':
        result['limitations'].append('expected funding range not supplied')
    incomplete = feed == 'funding_rate' or not valid or len(valid) != len(values) or result['timestamp_unit_suspect'] or result['rows_outside_utc_day'] or (expected is not None and table.num_rows < expected)
    result['completeness'] = 'expected_empty' if expected_empty and table.num_rows == 0 and utc_day is not None else 'partial' if incomplete else 'closed_utc_day_verified'
    result['self_hash'] = hashlib.sha256(_canonical(result)).hexdigest()
    return result


def build_dataset_manifest(entries):
    entries = sorted(entries, key=lambda x: _canonical(x))
    hashes = sorted(hashlib.sha256(_canonical(entry)).hexdigest() for entry in entries)
    return {'entries': entries, 'source_manifest_hash': hashes, 'root': hashlib.sha256(_canonical(hashes)).hexdigest()}


def verify_manifest(manifest, data_root):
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
    if 'entries' in manifest:
        expected = build_dataset_manifest(entries)
        if manifest.get('source_manifest_hash') != expected['source_manifest_hash'] or manifest.get('root') != expected['root']:
            return {'status': 'SOURCE_INCOMPLETE', 'reasons': ['manifest integrity mismatch']}
    for entry in entries:
        if entry.get('manifest_schema') != 'rtb-source-manifest/v1':
            incomplete.append('invalid manifest schema')
            continue
        path = (Path(data_root) / entry['path']).resolve()
        if not path.is_relative_to(Path(data_root).resolve()):
            incomplete.append(entry['path'] + ': path escapes data root')
            continue
        if not path.is_file():
            incomplete.append(entry['path'] + ': missing')
        elif _hash(path) != entry['source_file_sha256']:
            changed.append(entry['path'] + ': bytes changed')
        elif entry['completeness'] not in ('closed_utc_day_verified', 'expected_empty'):
            incomplete.append(entry['path'] + ': incomplete')
    return {'status': 'SOURCE_CHANGED' if changed else 'SOURCE_INCOMPLETE' if incomplete else 'CERTIFIED_SOURCE', 'reasons': changed + incomplete}


def classify_legacy_cache_artifact(cache_file):
    return 'SIDECAR_PRESENT' if Path(str(cache_file) + '.source.json').exists() else 'LEGACY_UNCERTIFIED'


def write_sidecar(cache_file, dataset_manifest):
    path = Path(str(cache_file) + '.source.json')
    path.write_bytes(_canonical(dataset_manifest))
    return path
