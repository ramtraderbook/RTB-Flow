"""Partial research staging utilities: no projection or public CLI exists yet."""

import hashlib
import json
import math
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path


def verify_mark_receipt(directory, expected_sha256, *, expected_slices=144):
    """Verify receipt-bound NDJSON bytes and record counts, without loading slices."""
    root = Path(directory)
    if not root.is_absolute():
        raise ValueError('mark directory must be absolute')
    raw = (root / 'mark-receipt.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('mark receipt digest mismatch')
    receipt = json.loads(raw)
    slices = receipt['slices']
    if len(slices) != expected_slices:
        raise ValueError('mark slice count mismatch')
    total_bytes = total_records = 0
    for index, entry in enumerate(slices):
        if entry['offset'] != index * 10 or entry['file'] != f'{index * 10:04d}.ndjson':
            raise ValueError('mark slice identity mismatch')
        path = root / entry['file']
        if path.is_symlink():
            raise ValueError('mark slice symlink rejected')
        hasher = hashlib.sha256()
        size = lines = 0
        with path.open('rb') as stream:
            for line in stream:
                hasher.update(line)
                size += len(line)
                if line not in (b'\n', b'\r\n'):
                    lines += 1
        if size != entry['ndjson_bytes']:
            raise ValueError('mark slice size mismatch')
        if hasher.hexdigest() != entry['ndjson_sha256']:
            raise ValueError('mark slice digest mismatch')
        if lines != entry['records']:
            raise ValueError('mark slice record count mismatch')
        total_bytes += size
        total_records += lines
    if total_bytes != receipt['ndjson_total_bytes'] or total_records != receipt['events']:
        raise ValueError('mark receipt totals mismatch')
    return receipt


def read_mark_prices(directory, expected_sha256, *, day, expected_slices=144):
    """Validate receipt and content before returning causal availability and prices."""
    receipt = verify_mark_receipt(directory, expected_sha256, expected_slices=expected_slices)
    if receipt['day'] != day or date.fromisoformat(day).isoformat() != day:
        raise ValueError('mark day mismatch')
    start = (date.fromisoformat(day) - date(1970, 1, 1)).days * 86400 * 10**9
    result = []
    previous_e = previous_avail = None
    max_boundary = max_internal = markers = 0
    for entry in receipt['slices']:
        first = last = None
        internal = 0
        markers += entry['disconnect_markers']
        if type(entry['disconnect_markers']) is not int or entry['disconnect_markers'] < 0:
            raise ValueError('invalid disconnect markers')
        with (Path(directory) / entry['file']).open('rb') as stream:
            for line in stream:
                if line in (b'\n', b'\r\n'):
                    continue
                try:
                    timestamp, payload = line.decode('utf-8').split(' ', 1)
                    match = re.fullmatch(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z', timestamp)
                    if not match:
                        raise ValueError('invalid UTC timestamp')
                    dt = datetime.strptime(match.group(1), '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc)
                    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
                    delta = dt - epoch
                    recv = (delta.days * 86400 + delta.seconds) * 10**9 + int((match.group(2) or '').ljust(9, '0') or '0')
                    obj = json.loads(payload)
                    data = obj['data']
                    e = data['E']
                    price = Decimal(data['p'])
                    value = float(price)
                    if (obj['stream'] != 'btcusdt@markPrice@1s' or data['e'] != 'markPriceUpdate'
                            or data['s'] != 'BTCUSDT' or type(e) is not int
                            or not price.is_finite() or price <= 0 or not math.isfinite(value) or value <= 0):
                        raise ValueError('invalid mark event')
                except (KeyError, TypeError, UnicodeError, InvalidOperation, OverflowError) as exc:
                    raise ValueError('invalid mark event') from exc
                avail = max(e * 10**6, recv)
                window = start + entry['offset'] * 60 * 10**9
                if not (window <= recv < window + 600 * 10**9 and start <= e * 10**6 < start + 86400 * 10**9):
                    raise ValueError('mark timestamp outside day or slice')
                if previous_e is not None:
                    if e <= previous_e or avail <= previous_avail or avail - previous_avail > 2 * 10**9:
                        raise ValueError('mark clock order or causal gap')
                    gap = e - previous_e
                    if first is None:
                        max_boundary = max(max_boundary, gap)
                    else:
                        internal = max(internal, gap)
                if first is None:
                    first = e
                last = e
                previous_e, previous_avail = e, avail
                result.append((avail, value))
        if (entry['min_exchange_ms'] != first or entry['max_exchange_ms'] != last
                or entry['internal_max_gap_ms'] != internal):
            raise ValueError('mark slice metadata mismatch')
        max_internal = max(max_internal, internal)
    if (receipt['disconnect_markers'] != markers or receipt['max_boundary_gap_ms'] != max_boundary
            or receipt['max_internal_gap_ms'] != max_internal):
        raise ValueError('mark receipt metadata mismatch')
    return result
