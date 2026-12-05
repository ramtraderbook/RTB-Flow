import hashlib
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from results.rust_engine.candlefeed_book_inputs import verify_book_inputs


def digest(data):
    return hashlib.sha256(data).hexdigest()


def make_inputs(root):
    day = '2026-10-01'
    generation = 'test-generation'
    prefix = f'canonical/book/binance/BTCUSDT/{day}/gen={generation}/'
    names = ['snapshot.parquet'] + [f'depth/{i:02}.parquet' for i in range(24)]
    entries, outputs = [], []
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table({'x': [1, 2]}), path)
        raw = path.read_bytes()
        entries.append(dict(name=name, size=len(raw), sha256=digest(raw), rows=2))
        outputs.append(dict(key=prefix + name, bytes=len(raw), sha256=digest(raw), rows=2))
    manifest = dict(date=day, symbol='BTCUSDT', exchange='binance', generation=generation,
                    gaps=[], conflicts=dict(count=0, cross_node=0, branches=0, within_node_copies={}, malformed_events={}, examples=[], branch_examples=[]),
                    unmarked_breaks=0, uncertain_breaks=0, schema_errors={}, row_errors={},
                    canonical=dict(segments=1, day_start_markers=[], gap_ms_total=0, unanchored_ms_total=0, coverage_pct=100.0), outputs=outputs)
    raw = json.dumps(manifest).encode()
    (root / 'manifest.json').write_bytes(raw)
    entries.append(dict(name='manifest.json', size=len(raw), sha256=digest(raw), rows=None))
    listing = json.dumps(dict(day_utc=day, files=entries)).encode()
    (root / 'listing-redacted.json').write_bytes(listing)
    receipt = dict(date=day, all_files_sha256_verified=True, announced_files=26,
                   bytes=sum(e['size'] for e in entries), listing_redacted_sha256=digest(listing), manifest_sha256=digest(raw))
    return save_receipt(root, receipt)


def save_receipt(root, receipt):
    raw = json.dumps(receipt).encode()
    (root / 'download-receipt.json').write_bytes(raw)
    return digest(raw)


def rebind(root, *, listing=None, manifest=None, receipt=None):
    receipt = receipt or json.loads((root / 'download-receipt.json').read_bytes())
    listing = listing or json.loads((root / 'listing-redacted.json').read_bytes())
    if manifest is not None:
        raw = json.dumps(manifest).encode()
        (root / 'manifest.json').write_bytes(raw)
        item = next(e for e in listing['files'] if e['name'] == 'manifest.json')
        item.update(size=len(raw), sha256=digest(raw))
        receipt['manifest_sha256'] = digest(raw)
    raw = json.dumps(listing).encode()
    (root / 'listing-redacted.json').write_bytes(raw)
    receipt['listing_redacted_sha256'] = digest(raw)
    receipt['bytes'] = sum(e['size'] for e in listing['files'])
    return save_receipt(root, receipt)


def test_valid_and_extra_local_file(tmp_path):
    expected = make_inputs(tmp_path)
    (tmp_path / 'unrelated').write_text('ignored')
    assert verify_book_inputs(tmp_path, expected, day='2026-10-01') is not None


@pytest.mark.parametrize('mutation', ['receipt', 'listing', 'parquet', 'duplicate', 'missing', 'extra', 'rows', 'key', 'conflict', 'day', 'traversal'])
def test_rejects_bad_binding(tmp_path, mutation):
    expected = make_inputs(tmp_path)
    listing = json.loads((tmp_path / 'listing-redacted.json').read_bytes())
    manifest = json.loads((tmp_path / 'manifest.json').read_bytes())
    if mutation == 'receipt':
        expected = '0' * 64
    elif mutation == 'listing':
        (tmp_path / 'listing-redacted.json').write_bytes(b'{}')
    elif mutation == 'parquet':
        (tmp_path / 'snapshot.parquet').write_bytes(b'broken')
    elif mutation in ('duplicate', 'missing', 'extra', 'traversal'):
        if mutation == 'duplicate': listing['files'][0] = listing['files'][1].copy()
        if mutation == 'missing': listing['files'].pop()
        if mutation == 'extra': listing['files'].append(dict(name='extra', size=0, sha256='0'*64, rows=0))
        if mutation == 'traversal': listing['files'][0]['name'] = '../snapshot.parquet'
        expected = rebind(tmp_path, listing=listing)
    elif mutation == 'rows':
        manifest['outputs'][0]['rows'] = listing['files'][0]['rows'] = 3
        expected = rebind(tmp_path, listing=listing, manifest=manifest)
    elif mutation == 'key':
        manifest['outputs'][0]['key'] += '/evil'
        expected = rebind(tmp_path, manifest=manifest)
    elif mutation == 'conflict':
        manifest['conflicts']['count'] = 1
        expected = rebind(tmp_path, manifest=manifest)
    with pytest.raises((ValueError, OSError)):
        verify_book_inputs(tmp_path, expected, day='2026-10-02' if mutation == 'day' else '2026-10-01')


def test_relative_directory_rejected(tmp_path, monkeypatch):
    expected = make_inputs(tmp_path)
    monkeypatch.chdir(tmp_path.parent)
    with pytest.raises(ValueError):
        verify_book_inputs(Path(tmp_path.name), expected, day='2026-10-01')
