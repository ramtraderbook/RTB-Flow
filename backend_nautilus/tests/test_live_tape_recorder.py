from datetime import datetime, timezone
import time
from pathlib import Path

import pyarrow.parquet as pq

from backend_nautilus.live.tape_recorder import TapeRecorder

FIXTURE = Path('backend_nautilus/tests/fixtures/data/btcusdt/aggTrades/2026-03-10.parquet')


def row(i, timestamp=1773100800000):
    return dict(agg_trade_id=i, price=50000.0, quantity=0.1, timestamp=timestamp, is_buyer_maker=False)


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(.01)


def test_schema_segments_and_recovery(tmp_path):
    recorder = TapeRecorder(tmp_path, flush_rows=2)
    recorder.record(row(1))
    recorder.record(row(2))
    wait_for(lambda: len(list(tmp_path.glob('*/seg-*.parquet'))) == 1)
    day = '2026-03-10'
    segment = next(tmp_path.glob('*/seg-*.parquet'))
    fixture_copy = tmp_path / 'fixture-copy.parquet'
    pq.write_table(pq.read_table(FIXTURE).slice(0, 2), fixture_copy)
    assert pq.read_schema(segment).equals(pq.read_schema(fixture_copy), check_metadata=False)
    (segment.parent / 'unfinished.tmp').write_bytes(b'partial')
    recorder.record(row(4))
    recorder.stop()
    assert recorder.read_contiguous(day, 1).agg_trade_id.tolist() == [1, 2]
    assert recorder.read_contiguous(day, 4).agg_trade_id.tolist() == [4]


def test_time_flush_and_midnight(tmp_path):
    recorder = TapeRecorder(tmp_path, flush_rows=100, flush_seconds=.05)
    midnight = int(datetime(2026, 3, 11, tzinfo=timezone.utc).timestamp() * 1000)
    recorder.record(row(7, midnight - 1))
    recorder.record(row(8, midnight))
    wait_for(lambda: len(list(tmp_path.glob('*/seg-*.parquet'))) == 2)
    recorder.stop()
    assert recorder.read_contiguous('2026-03-10', 7).agg_trade_id.tolist() == [7]
    assert recorder.read_contiguous('2026-03-11', 8).agg_trade_id.tolist() == [8]


def test_overflow_is_nonblocking_and_reported(tmp_path, monkeypatch):
    import queue
    recorder = TapeRecorder(tmp_path)
    def full(_):
        raise queue.Full
    monkeypatch.setattr(recorder._queue, 'put_nowait', full)
    recorder.record(row(1))
    state = recorder.state()
    assert '2026-03-10' in state['incomplete_days']
    assert state['overflow_count'] == 1
    recorder.stop()
