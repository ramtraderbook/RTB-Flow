import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location('stage_depth', Path(__file__).with_name('stage_candlefeed_depth_day.py'))
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fixture(tmp_path):
    data = b'2026-10-01T00:00:00Z {"stream":"btcusdt@markPrice@1s","data":{"s":"BTCUSDT","E":1790812800000,"p":"60000"}}\n'
    (tmp_path / '0000.ndjson').write_bytes(data)
    receipt = {'day': '2026-10-01', 'events': 1, 'ndjson_total_bytes': len(data), 'original_receipt_sha256': 'a' * 64, 'size_authority': 'verified source bytes', 'slices': [{'offset': 0, 'file': '0000.ndjson', 'records': 1, 'ndjson_bytes': len(data), 'ndjson_sha256': digest(data)}]}
    raw = json.dumps(receipt).encode()
    (tmp_path / 'mark-receipt.json').write_bytes(raw)
    return digest(raw)


def semantic_fixture(tmp_path, lines):
    data = b''.join(lines)
    (tmp_path / '0000.ndjson').write_bytes(data)
    receipt = {'day': '2026-10-01', 'events': len(lines), 'ndjson_total_bytes': len(data),
               'disconnect_markers': 0, 'max_boundary_gap_ms': 0, 'max_internal_gap_ms': 1000,
               'slices': [{'offset': 0, 'file': '0000.ndjson', 'records': len(lines),
                           'disconnect_markers': 0, 'ndjson_bytes': len(data), 'ndjson_sha256': digest(data),
                           'min_exchange_ms': 1790812800000, 'max_exchange_ms': 1790812801000,
                           'internal_max_gap_ms': 1000}]}
    raw = json.dumps(receipt).encode()
    (tmp_path / 'mark-receipt.json').write_bytes(raw)
    return digest(raw)


def mark_line(recv, exchange, price='83582.73222464', symbol='BTCUSDT', event='markPriceUpdate'):
    payload = {'stream': 'btcusdt@markPrice@1s', 'data': {'e': event, 'E': exchange, 's': symbol, 'p': price}}
    return (recv + ' ' + json.dumps(payload) + '\n').encode()


def test_mark_two_authentic_minute_slices_and_reject_wrong_identity(tmp_path):
    lines = [mark_line('2026-10-01T00:09:59.0623097Z', 1790813399000),
             mark_line('2026-10-01T00:10:00.0623097Z', 1790813400000)]
    slices = []
    for offset, line, exchange in zip((0, 10), lines, (1790813399000, 1790813400000)):
        name = f'{offset:04d}.ndjson'
        (tmp_path / name).write_bytes(line)
        slices.append({'offset': offset, 'file': name, 'records': 1,
                       'disconnect_markers': 0, 'ndjson_bytes': len(line),
                       'ndjson_sha256': digest(line), 'min_exchange_ms': exchange,
                       'max_exchange_ms': exchange, 'internal_max_gap_ms': 0})
    receipt = {'day': '2026-10-01', 'events': 2, 'ndjson_total_bytes': sum(map(len, lines)),
               'disconnect_markers': 0, 'max_boundary_gap_ms': 1000,
               'max_internal_gap_ms': 0, 'slices': slices}

    def write_receipt():
        raw = json.dumps(receipt).encode()
        (tmp_path / 'mark-receipt.json').write_bytes(raw)
        return digest(raw)

    assert module.read_mark_prices(tmp_path, write_receipt(), day='2026-10-01', expected_slices=2) == [
        (1790813399062309700, float('83582.73222464')),
        (1790813400062309700, float('83582.73222464'))]
    slices[1]['offset'], slices[1]['file'] = 600, '0600.ndjson'
    with pytest.raises(ValueError, match='mark slice identity mismatch'):
        module.verify_mark_receipt(tmp_path, write_receipt(), expected_slices=2)


def test_blank_separator_is_not_a_record_and_record_count_stays_strict(tmp_path):
    lines = [mark_line('2026-10-01T00:00:00.0630795Z', 1790812800000),
             mark_line('2026-10-01T00:00:01.000000001Z', 1790812801000)]
    semantic_fixture(tmp_path, lines)
    data = lines[0] + b'\n' + lines[1]
    (tmp_path / '0000.ndjson').write_bytes(data)
    receipt_path = tmp_path / 'mark-receipt.json'
    receipt = json.loads(receipt_path.read_bytes())
    receipt['ndjson_total_bytes'] = receipt['slices'][0]['ndjson_bytes'] = len(data)
    receipt['slices'][0]['ndjson_sha256'] = digest(data)

    def write_receipt():
        raw = json.dumps(receipt).encode()
        receipt_path.write_bytes(raw)
        return digest(raw)

    assert module.read_mark_prices(tmp_path, write_receipt(), day='2026-10-01', expected_slices=1) == [
        (1790812800063079500, float('83582.73222464')),
        (1790812801000000001, float('83582.73222464'))]
    for wrong_count in (1, 3):
        receipt['events'] = receipt['slices'][0]['records'] = wrong_count
        with pytest.raises(ValueError, match='mark slice record count mismatch'):
            module.read_mark_prices(tmp_path, write_receipt(), day='2026-10-01', expected_slices=1)


def test_mark_content_causal_ns(tmp_path):
    lines = [mark_line('2026-10-01T00:00:00.0630795Z', 1790812800000),
             mark_line('2026-10-01T00:00:01.000000001Z', 1790812801000)]
    receipt_hash = semantic_fixture(tmp_path, lines)
    assert list(module.read_mark_prices(tmp_path, receipt_hash, day='2026-10-01', expected_slices=1)) == [
        (1790812800063079500, float('83582.73222464')), (1790812801000000001, float('83582.73222464'))]


@pytest.mark.parametrize('bad', [
    mark_line('2026-10-01T00:00:01Z', 1790812801000, price='NaN'),
    mark_line('2026-10-01T00:00:01Z', 1790812801000, price='0'),
    mark_line('2026-10-01T00:00:01Z', 1790812801000, symbol='ETHUSDT'),
    mark_line('2026-10-01T00:00:01Z', 1790812801000, event='other'),
    mark_line('2026-10-01T00:00:01Z', 1790812800000),
    mark_line('2026-10-01T00:00:04Z', 1790812804000),
])
def test_mark_content_rejects_bad_data(tmp_path, bad):
    receipt_hash = semantic_fixture(tmp_path, [mark_line('2026-10-01T00:00:00Z', 1790812800000), bad])
    with pytest.raises(ValueError):
        list(module.read_mark_prices(tmp_path, receipt_hash, day='2026-10-01', expected_slices=1))


def test_verified_receipt_and_source(tmp_path):
    receipt_hash = fixture(tmp_path)
    result = module.verify_mark_receipt(tmp_path, receipt_hash, expected_slices=1)
    assert result['events'] == 1
    assert result['ndjson_total_bytes'] > 0


def test_reject_changed_bytes_and_receipt(tmp_path):
    receipt_hash = fixture(tmp_path)
    with pytest.raises(ValueError, match='receipt digest'):
        module.verify_mark_receipt(tmp_path, '0' * 64, expected_slices=1)
    file = tmp_path / '0000.ndjson'
    data = file.read_bytes()
    file.write_bytes(data.replace(b'60000', b'60001'))
    with pytest.raises(ValueError, match='digest'):
        module.verify_mark_receipt(tmp_path, receipt_hash, expected_slices=1)


def test_reject_size_and_count(tmp_path):
    receipt_hash = fixture(tmp_path)
    file = tmp_path / '0000.ndjson'
    file.write_bytes(file.read_bytes() + b'\n')
    with pytest.raises(ValueError, match='size'):
        module.verify_mark_receipt(tmp_path, receipt_hash, expected_slices=1)
