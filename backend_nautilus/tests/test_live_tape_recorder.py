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


def _write_segment(root, day, first, last, rows):
    import pyarrow as pa
    from backend_nautilus.live.tape_recorder import _SCHEMA

    directory = root / day
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'seg-{first}-{last}.parquet'
    pq.write_table(pa.Table.from_pylist(rows, schema=_SCHEMA), path)
    return path


def test_read_contiguous_leading_overlap_and_empty_schema(tmp_path):
    from backend_nautilus.live.tape_recorder import _SCHEMA

    day = '2026-03-10'
    _write_segment(tmp_path, day, 10, 15, [row(i) for i in range(10, 16)])
    recorder = TapeRecorder(tmp_path)
    try:
        mid = recorder.read_contiguous(day, 12)
        assert mid.agg_trade_id.tolist() == [12, 13, 14, 15]
        assert list(mid.columns) == _SCHEMA.names
        assert mid['first_trade_id'].isna().all()
        assert mid['last_trade_id'].isna().all()

        for empty_df in (
            recorder.read_contiguous(day, 16),
            recorder.read_contiguous(day, 5),
            recorder.read_contiguous('2026-03-11', 1),
        ):
            assert empty_df.empty
            assert list(empty_df.columns) == _SCHEMA.names
    finally:
        recorder.stop()


def test_read_contiguous_intra_segment_duplicates_and_gap(tmp_path):
    day_dup_gap = '2026-03-10'
    _write_segment(
        tmp_path, day_dup_gap, 10, 15,
        [row(i) for i in (10, 11, 11, 12, 11, 13, 15, 14)],
    )
    day_dup_only = '2026-03-11'
    _write_segment(
        tmp_path, day_dup_only, 20, 23,
        [row(i) for i in (20, 21, 21, 22, 22, 23)],
    )
    day_gap_only = '2026-03-12'
    _write_segment(
        tmp_path, day_gap_only, 30, 34,
        [row(i) for i in (30, 31, 33, 34)],
    )
    recorder = TapeRecorder(tmp_path)
    try:
        assert recorder.read_contiguous(day_dup_gap, 10).agg_trade_id.tolist() == [10, 11, 12, 13]
        assert recorder.read_contiguous(day_dup_only, 20).agg_trade_id.tolist() == [20, 21, 22, 23]
        assert recorder.read_contiguous(day_gap_only, 30).agg_trade_id.tolist() == [30, 31]
    finally:
        recorder.stop()


def test_read_contiguous_multi_segment_overlap_gap_and_nullable_trade_ids(tmp_path):
    from backend_nautilus.live.tape_recorder import _SCHEMA

    day = '2026-03-10'
    _write_segment(tmp_path, day, 10, 13, [row(i) for i in (10, 11, 12, 13)])
    _write_segment(
        tmp_path, day, 12, 16,
        [{**row(i), 'first_trade_id': i * 10, 'last_trade_id': i * 10 + 1} for i in (12, 13, 14, 15, 16)],
    )
    _write_segment(tmp_path, day, 15, 19, [row(i) for i in (15, 16, 17, 19)])
    _write_segment(tmp_path, day, 18, 20, [row(i) for i in (18, 19, 20)])

    recorder = TapeRecorder(tmp_path)
    try:
        frame = recorder.read_contiguous(day, 11)
        assert list(frame.columns) == _SCHEMA.names
        assert frame.agg_trade_id.tolist() == [11, 12, 13, 14, 15, 16, 17]
        assert frame['first_trade_id'].iloc[:3].isna().all()
        assert frame['first_trade_id'].iloc[3:6].tolist() == [140.0, 150.0, 160.0]
        assert frame['first_trade_id'].iloc[6:].isna().all()
    finally:
        recorder.stop()
