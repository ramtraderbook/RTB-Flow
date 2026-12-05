"""Read-only sequence coverage audit of local BTCUSDT USD-M Tardis raw gzip.

Example: python -B audit_tardis_l2_control.py control.ndjson.gz --sha256 HEX
Snapshots are authentic input anchors, never substitutes for missing updates.
This does not reconstruct or validate a book, replay, fills, PnL or testnet.
"""
import argparse
import datetime
import gzip
import hashlib
import json
import re
import sys
import zlib
from decimal import Decimal, InvalidOperation
from pathlib import Path


class Invalid(ValueError):
    pass


def number(value, positive=False):
    if not isinstance(value, str):
        raise Invalid('price and quantity must be strings')
    try:
        x = Decimal(value)
    except InvalidOperation as exc:
        raise Invalid('invalid decimal') from exc
    if not x.is_finite() or x < 0 or (positive and x == 0):
        raise Invalid('invalid price or quantity')


def integer(data, key):
    value = data.get(key)
    if type(value) is not int or value < 0:
        raise Invalid('invalid ' + key)
    return value


def levels(data, key):
    rows = data.get(key)
    if not isinstance(rows, list):
        raise Invalid('invalid ' + key)
    for level in rows:
        if not isinstance(level, list) or len(level) != 2:
            raise Invalid('invalid level')
        number(level[0], True)
        number(level[1])


def audit(raw, digest):
    report = {'scope': 'BTCUSDT Binance USD-M Tardis raw; sequence coverage only, not book validity or replay',
              'sha256': digest, 'arrival_first': None, 'arrival_last': None,
              'depth_rows': 0, 'snapshot_rows': 0, 'mark_rows': 0,
              'anchored_updates': 0, 'anchors': [], 'gaps': [],
              'rejected_prefix_updates': 0, 'disconnects': 0}
    pending = []
    anchor = None
    prior = None
    last_time = None
    bad = False
    broken = False

    def apply(update):
        nonlocal prior, bad, broken
        start, end, prev, timestamp, line = update
        if prior is None:
            if end < anchor['lastUpdateId']:
                report['rejected_prefix_updates'] += 1
                return
            if not start <= anchor['lastUpdateId'] <= end:
                report['gaps'].append({'line': line, 'kind': 'missing_anchor_bridge', 'arrival': timestamp})
                bad = True
                broken = True
                return
            anchor['bridge_line'] = line
            anchor['bridge_arrival'] = timestamp
            anchor['bridge_buffered'] = line < anchor['line']
            anchor['eligible_from'] = anchor['arrival'] if line < anchor['line'] else timestamp
        elif prev != prior:
            report['gaps'].append({'line': line, 'kind': 'pu_mismatch', 'expected': prior, 'actual': prev, 'arrival': timestamp})
            bad = True
            broken = True
            return
        if prior is not None and end <= prior:
            report['gaps'].append({'line': line, 'kind': 'non_advancing_u', 'expected_greater_than': prior, 'actual': end, 'arrival': timestamp})
            bad = True
            broken = True
            return
        prior = end
        report['anchored_updates'] += 1

    for line_no, line in enumerate(gzip.decompress(raw).decode('utf-8').splitlines(), 1):
        if not line.strip():
            bad = True
            report['gaps'].append({'line': line_no, 'kind': 'disconnect'})
            if anchor is not None and prior is None:
                bad = True
                report['gaps'].append({'line': line_no, 'kind': 'incomplete_anchor'})
            report['disconnects'] += 1
            report['rejected_prefix_updates'] += len(pending)
            pending = []
            anchor = None
            prior = None
            broken = False
            continue
        match = re.fullmatch(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?Z (.+)', line)
        if not match:
            raise Invalid(f'line {line_no}: invalid arrival')
        base, fraction, payload = match.groups()
        datetime.datetime.strptime(base, '%Y-%m-%dT%H:%M:%S')
        if not base.startswith('2026-03-'):
            raise Invalid('arrival outside March 2026 scope')
        timestamp = base + ('.' + fraction if fraction else '') + 'Z'
        order = (base, Decimal('0.' + (fraction or '0')))
        if last_time is not None and order < last_time:
            raise Invalid(f'line {line_no}: arrival order')
        last_time = order
        report['arrival_first'] = report['arrival_first'] or timestamp
        report['arrival_last'] = timestamp
        obj = json.loads(payload)
        if not isinstance(obj, dict) or not isinstance(obj.get('data'), dict):
            raise Invalid('invalid envelope')
        stream, data = obj.get('stream'), obj['data']
        integer(data, 'E')
        if stream == 'btcusdt@depth@0ms':
            integer(data, 'T')
            start, end, prev = (integer(data, x) for x in ('U', 'u', 'pu'))
            if start > end:
                raise Invalid('invalid update range')
            levels(data, 'b'); levels(data, 'a')
            report['depth_rows'] += 1
            update = (start, end, prev, timestamp, line_no)
            if anchor is None:
                pending.append(update)
            elif not broken:
                apply(update)
            else:
                pending.append(update)
        elif stream == 'btcusdt@depthSnapshot':
            if obj.get('generated') is not True:
                raise Invalid('snapshot must be generated')
            integer(data, 'T'); levels(data, 'bids'); levels(data, 'asks')
            if not data['bids'] or not data['asks']:
                raise Invalid('empty snapshot')
            if anchor is not None and prior is None:
                bad = True
                report['gaps'].append({'line': line_no, 'kind': 'incomplete_anchor'})
            anchor = {'line': line_no, 'arrival': timestamp, 'eligible_from': None,
                      'lastUpdateId': integer(data, 'lastUpdateId'), 'bids': len(data['bids']), 'asks': len(data['asks']), 'bridge_line': None}
            report['anchors'].append(anchor)
            report['snapshot_rows'] += 1
            prior = None
            broken = False
            for update in pending:
                if broken:
                    report['rejected_prefix_updates'] += 1
                else:
                    apply(update)
            pending = []
        elif isinstance(stream, str) and re.fullmatch(r'btcusdt@markPrice(?:@1s)?', stream):
            number(data.get('p'), True)
            report['mark_rows'] += 1
        else:
            raise Invalid('unsupported stream')
    report['rejected_prefix_updates'] += len(pending)
    if pending or anchor is None or prior is None:
        bad = True
        report['gaps'].append({'kind': 'unseeded_or_incomplete_end'})
    report['complete'] = not bad
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', help='local gzip NDJSON')
    parser.add_argument('--sha256', required=True, help='expected compressed SHA-256')
    args = parser.parse_args()
    try:
        if not re.fullmatch(r'[0-9a-fA-F]{64}', args.sha256):
            raise Invalid('invalid sha256')
        raw = Path(args.input).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != args.sha256.lower():
            raise Invalid('sha256 mismatch')
        report = audit(raw, digest)
        print(json.dumps(report, sort_keys=True))
        if not report['complete']:
            print('incomplete sequence coverage', file=sys.stderr)
            return 1
        return 0
    except (OSError, EOFError, ValueError, UnicodeError, zlib.error) as exc:
        print('audit error: ' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
