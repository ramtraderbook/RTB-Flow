import json
from types import SimpleNamespace

from backend_nautilus.tests.test_fill_recorder import _make_filled, _make_recorder


def test_distinct_trade_ids_at_same_timestamp_and_duplicate(tmp_path):
    recorder = _make_recorder(tmp_path)
    ts = 1796206080420000000
    first = _make_filled('C1', 'V1', 'T1', ts, last_qty=0.0010)
    second = _make_filled('C1', 'V1', 'T2', ts, last_qty=0.0008)
    recorder._on_order_event(first)
    recorder._on_order_event(second)
    recorder._on_order_event(first)
    recorder.on_stop()
    rows = [json.loads(line) for line in (tmp_path / 'live_capture/test_session/fills/fills.jsonl').read_text().splitlines()]
    assert [row['last_qty'] for row in rows] == [0.001, 0.0008]


def test_missing_trade_id_uses_old_composite_key(tmp_path):
    recorder = _make_recorder(tmp_path)
    original = _make_filled('C1', 'V1', 'T1', 1796206080420000000)
    values = {name: getattr(original, name) for name in ('client_order_id', 'venue_order_id', 'ts_event', 'order_side', 'order_type', 'last_qty', 'last_px', 'commission', 'liquidity_side', 'position_id')}
    event = SimpleNamespace(**values)
    recorder._buffer_fill(event)
    recorder._buffer_fill(event)
    recorder.on_stop()
    assert len((tmp_path / 'live_capture/test_session/fills/fills.jsonl').read_text().splitlines()) == 1
