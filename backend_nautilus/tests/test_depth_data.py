"""Unit tests for BucketedDepthSnapshot(Data) — custom Nautilus data type.

Cubre spec "Bucketed Depth Data Type and Conversion" (data-type half): la
fuente `depth_snapshots` parquet es DOM agregado bucketed en $100 (finding
Engram #2300), NO niveles L2 crudos — por eso el tipo NO usa `OrderBookDepth10`
(que exige <=10 niveles/lado y asume rungs crudos), sino un `@customdataclass`
propio que carga los buckets ($100) tal cual, sin truncar.
"""

from __future__ import annotations

from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.depth_data import BucketedDepthSnapshot

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _make_snapshot(ts_event: int = 123, ts_init: int = 456) -> BucketedDepthSnapshot:
    return BucketedDepthSnapshot(
        instrument_id=INSTRUMENT_ID,
        bid_prices=[70200.0, 70100.0, 70000.0],
        bid_qtys=[1.5, 2.5, 0.75],
        ask_prices=[70200.0, 70300.0, 70400.0],
        ask_qtys=[1.1, 0.9, 3.3],
        mark_price=70200.5,
        ts_event=ts_event,
        ts_init=ts_init,
    )


class TestFieldRoundTrip:
    def test_construct_and_read_back_all_fields_unchanged(self):
        snap = _make_snapshot()

        assert snap.instrument_id == INSTRUMENT_ID
        assert snap.bid_prices == [70200.0, 70100.0, 70000.0]
        assert snap.bid_qtys == [1.5, 2.5, 0.75]
        assert snap.ask_prices == [70200.0, 70300.0, 70400.0]
        assert snap.ask_qtys == [1.1, 0.9, 3.3]
        assert snap.mark_price == 70200.5


class TestToDictFromDictRoundTrip:
    def test_to_dict_from_dict_round_trip_preserves_all_fields(self):
        snap = _make_snapshot()

        d = snap.to_dict()
        restored = BucketedDepthSnapshot.from_dict(d)

        assert restored.instrument_id == snap.instrument_id
        assert restored.bid_prices == snap.bid_prices
        assert restored.bid_qtys == snap.bid_qtys
        assert restored.ask_prices == snap.ask_prices
        assert restored.ask_qtys == snap.ask_qtys
        assert restored.mark_price == snap.mark_price
        assert restored.ts_event == snap.ts_event
        assert restored.ts_init == snap.ts_init


class TestTimestampsSetAndReadable:
    def test_ts_event_and_ts_init_are_set_and_readable(self):
        snap = _make_snapshot(ts_event=1_768_000_000_000_000_000, ts_init=1_768_000_000_500_000_000)

        assert snap.ts_event == 1_768_000_000_000_000_000
        assert snap.ts_init == 1_768_000_000_500_000_000


class TestNoBucketTruncation:
    def test_carries_fewer_than_twenty_buckets_verbatim_no_padding(self):
        """A row with fewer real buckets than 20/side must not be padded to phantom levels."""
        snap = BucketedDepthSnapshot(
            instrument_id=INSTRUMENT_ID,
            bid_prices=[70200.0],
            bid_qtys=[1.5],
            ask_prices=[70200.0, 70300.0],
            ask_qtys=[1.1, 0.9],
            mark_price=70200.5,
            ts_event=1,
            ts_init=1,
        )

        assert len(snap.bid_prices) == 1
        assert len(snap.ask_prices) == 2
