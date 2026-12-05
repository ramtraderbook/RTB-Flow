"""Verify receipt-bound historical book inputs without staging them."""

import hashlib
import json
from datetime import date
from pathlib import Path

import pyarrow.parquet as pq


def _digest(path):
    h = hashlib.sha256()
    size = 0
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            h.update(chunk)
            size += len(chunk)
    return size, h.hexdigest()


def _file(root, name):
    path = root / name
    # Inspect every component, including the supplied directory itself.
    for component in (root, *[root / Path(*Path(name).parts[:i]) for i in range(1, len(Path(name).parts) + 1)]):
        if component.is_symlink():
            raise ValueError('symlink rejected')
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('invalid input path')
    return path


def _load(path):
    with path.open('rb') as stream:
        return json.load(stream)


def verify_book_inputs(directory, expected_download_receipt_sha256, *, day):
    """Validate the linked receipt, listing, manifest and Parquet file metadata."""
    root = Path(directory)
    if not root.is_absolute() or date.fromisoformat(day).isoformat() != day:
        raise ValueError('absolute directory and ISO day required')
    # Reject symlinks in ancestors too, not only inside the input directory.
    if any(p.is_symlink() for p in (root, *root.parents)):
        raise ValueError('symlink rejected')
    try:
        receipt_path = _file(root, 'download-receipt.json')
        if _digest(receipt_path)[1] != expected_download_receipt_sha256:
            raise ValueError('receipt digest mismatch')
        receipt = _load(receipt_path)
        if (receipt['date'] != day or receipt['all_files_sha256_verified'] is not True
                or type(receipt['announced_files']) is not int or receipt['announced_files'] != 26
                or type(receipt['bytes']) is not int or receipt['bytes'] < 0):
            raise ValueError('invalid receipt')
        listing_path = _file(root, 'listing-redacted.json')
        if _digest(listing_path)[1] != receipt['listing_redacted_sha256']:
            raise ValueError('listing digest mismatch')
        listing = _load(listing_path)
        names = {'manifest.json', 'snapshot.parquet', *(f'depth/{i:02}.parquet' for i in range(24))}
        entries = listing['files']
        if listing['day_utc'] != day or not isinstance(entries, list) or len(entries) != 26:
            raise ValueError('invalid listing')
        by_name = {item['name']: item for item in entries}
        if len(by_name) != 26 or set(by_name) != names:
            raise ValueError('listing identities mismatch')
        if sum(item['size'] for item in entries) != receipt['bytes']:
            raise ValueError('receipt byte total mismatch')
        for name, item in by_name.items():
            if type(item['size']) is not int or item['size'] < 0:
                raise ValueError('invalid size')
            size, sha = _digest(_file(root, name))
            if (size, sha) != (item['size'], item['sha256']):
                raise ValueError('file binding mismatch')
        manifest_path = _file(root, 'manifest.json')
        if by_name['manifest.json']['rows'] is not None or by_name['manifest.json']['sha256'] != receipt['manifest_sha256']:
            raise ValueError('manifest binding mismatch')
        manifest = _load(manifest_path)
        if (manifest['date'] != day or manifest['symbol'] != 'BTCUSDT' or manifest['exchange'] != 'binance'
                or not isinstance(manifest['generation'], str) or not manifest['generation']
                or '/' in manifest['generation'] or '\\' in manifest['generation']):
            raise ValueError('manifest identity mismatch')
        conflicts = manifest['conflicts']
        if (manifest['gaps'] != [] or manifest['unmarked_breaks'] != 0 or manifest['uncertain_breaks'] != 0
                or manifest['schema_errors'] != {} or manifest['row_errors'] != {}
                or any(conflicts[k] != 0 for k in ('count', 'cross_node', 'branches'))
                or any(conflicts[k] != {} for k in ('within_node_copies', 'malformed_events'))
                or any(conflicts[k] != [] for k in ('examples', 'branch_examples'))):
            raise ValueError('manifest reports breaks or conflicts')
        canonical = manifest['canonical']
        if (canonical['segments'] != 1 or canonical['day_start_markers'] != []
                or canonical['gap_ms_total'] != 0 or canonical['unanchored_ms_total'] != 0
                or canonical['coverage_pct'] != 100.0):
            raise ValueError('invalid canonical coverage')
        prefix = f"canonical/book/binance/BTCUSDT/{day}/gen={manifest['generation']}/"
        outputs = manifest['outputs']
        if not isinstance(outputs, list) or len(outputs) != 25:
            raise ValueError('invalid outputs')
        mapped = {item['key']: item for item in outputs}
        parquet_names = names - {'manifest.json'}
        if len(mapped) != 25 or set(mapped) != {prefix + name for name in parquet_names}:
            raise ValueError('output identities mismatch')
        for name in parquet_names:
            item, output = by_name[name], mapped[prefix + name]
            rows = item['rows']
            if (type(rows) is not int or rows < 0 or type(output['rows']) is not int
                    or output['rows'] != rows or output['bytes'] != item['size']
                    or output['sha256'] != item['sha256']
                    or pq.ParquetFile(_file(root, name)).metadata.num_rows != rows):
                raise ValueError('parquet metadata mismatch')
        return receipt
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError('invalid book input metadata') from exc
