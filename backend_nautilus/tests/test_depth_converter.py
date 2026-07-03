"""Unit tests for bucketed_depth_from_df() — parquet (bucketed DOM) -> BucketedDepthSnapshot.

Valida la conversion pura (sin I/O de catalog) contra un DataFrame con el
schema real de depth_snapshots (bid_price_0..19, bid_qty_0..19,
ask_price_0..19, ask_qty_0..19, timestamp, mark_price) — un "nivel" es un
bucket de $100, no un rung crudo (finding Engram #2300, design D1). No hay
truncado: se llevan todos los buckets presentes (hasta 20/lado) tal cual.
"""

from __future__ import annotations

import re

import pandas as pd
import pytest

from backend_nautilus.data.catalog_helpers import (
    bucketed_depth_from_df,
    make_instrument,
)
from backend_nautilus.data.depth_data import BucketedDepthSnapshot


def _bucketed_row(ts_ms: int, n_bid_buckets: int = 20, n_ask_buckets: int = 20) -> dict:
    """Fila con precios $100-bucketed reales (gaps de $100, no rungs continuos)."""
    row = {"timestamp": ts_ms, "mark_price": 70200.5}
    for i in range(20):
        if i < n_bid_buckets:
            row[f"bid_price_{i}"] = 70200.0 - i * 100.0
            row[f"bid_qty_{i}"] = round(1.0 + i * 0.1, 3)
        else:
            row[f"bid_price_{i}"] = 0.0
            row[f"bid_qty_{i}"] = 0.0
        if i < n_ask_buckets:
            row[f"ask_price_{i}"] = 70300.0 + i * 100.0
            row[f"ask_qty_{i}"] = round(2.0 + i * 0.1, 3)
        else:
            row[f"ask_price_{i}"] = 0.0
            row[f"ask_qty_{i}"] = 0.0
    return row


def _bucketed_df(n_rows: int = 1, **kwargs) -> pd.DataFrame:
    rows = [_bucketed_row(1_768_000_000_000 + i * 1000, **kwargs) for i in range(n_rows)]
    return pd.DataFrame(rows)


class TestBucketsMatchRowVerbatim:
    def test_bid_ask_lists_exactly_match_row_columns_in_order(self):
        df = _bucketed_df(n_rows=1)
        instrument = make_instrument()

        snap = bucketed_depth_from_df(df, instrument)[0]

        assert isinstance(snap, BucketedDepthSnapshot)
        row = df.iloc[0]
        expected_bid_prices = [row[f"bid_price_{i}"] for i in range(20)]
        expected_bid_qtys = [row[f"bid_qty_{i}"] for i in range(20)]
        expected_ask_prices = [row[f"ask_price_{i}"] for i in range(20)]
        expected_ask_qtys = [row[f"ask_qty_{i}"] for i in range(20)]

        assert snap.bid_prices == pytest.approx(expected_bid_prices)
        assert snap.bid_qtys == pytest.approx(expected_bid_qtys)
        assert snap.ask_prices == pytest.approx(expected_ask_prices)
        assert snap.ask_qtys == pytest.approx(expected_ask_qtys)

    def test_single_row_input_also_accepted(self):
        df = _bucketed_df(n_rows=1)
        instrument = make_instrument()
        row = next(df.itertuples(index=False))

        snap = bucketed_depth_from_df(row, instrument)

        assert isinstance(snap, BucketedDepthSnapshot)
        assert snap.bid_prices[0] == pytest.approx(row.bid_price_0)
        assert snap.ask_prices[0] == pytest.approx(row.ask_price_0)


class TestMarkPriceAndTsPopulated:
    def test_mark_price_and_ts_event_populated_from_row(self):
        df = _bucketed_df(n_rows=1)
        instrument = make_instrument()

        snap = bucketed_depth_from_df(df, instrument)[0]

        assert snap.mark_price == pytest.approx(df.iloc[0]["mark_price"])
        expected_ts_ns = int(df.iloc[0]["timestamp"]) * 1_000_000
        assert snap.ts_event == expected_ts_ns
        assert snap.ts_init == expected_ts_ns

    def test_multi_row_df_produces_one_snapshot_per_row(self):
        df = _bucketed_df(n_rows=3)
        instrument = make_instrument()

        snaps = bucketed_depth_from_df(df, instrument)

        assert len(snaps) == 3


class TestNoTruncationFewerThanTwentyBuckets:
    def test_row_with_fewer_than_twenty_buckets_carries_exactly_that_many(self):
        """A row with fewer real buckets/side (rest are 0.0 padding from the recorder)
        must carry exactly the real bucket count — no dropping, no phantom padding."""
        df = _bucketed_df(n_rows=1, n_bid_buckets=5, n_ask_buckets=8)
        instrument = make_instrument()

        snap = bucketed_depth_from_df(df, instrument)[0]

        assert len(snap.bid_prices) == 5
        assert len(snap.bid_qtys) == 5
        assert len(snap.ask_prices) == 8
        assert len(snap.ask_qtys) == 8
        # No zero-padded phantom bucket leaked in.
        assert 0.0 not in snap.bid_prices
        assert 0.0 not in snap.ask_prices


class TestCorruptRowSkippedWithWarning:
    """G8 (JD Round 3): a single corrupt/non-finite row must not abort the
    ENTIRE day's depth replay -- skip it with a rate-limited WARNING (count
    skipped), keep the good rows. Determinism preserved: same data always
    skips the same row (no wall-clock in the decision)."""

    def test_single_corrupt_row_is_skipped_not_fatal_for_whole_day(self, caplog):
        df = _bucketed_df(n_rows=3)
        df.loc[1, "mark_price"] = "not-a-number"  # corrupt: raises on float()
        instrument = make_instrument()

        with caplog.at_level("WARNING"):
            snaps = bucketed_depth_from_df(df, instrument)

        assert len(snaps) == 2, "the 2 good rows must still load despite 1 corrupt row"
        assert any(
            "omit" in r.message.lower() or "skip" in r.message.lower()
            for r in caplog.records
        ), "the skip must be logged, not silent"

    def test_non_finite_mark_price_is_skipped_not_silently_included(self, caplog):
        """NaN/inf mark_price must be treated as corrupt and excluded --
        before this fix it silently passed through float(nan) without
        raising, leaking garbage into the depth stream."""
        df = _bucketed_df(n_rows=3)
        df.loc[1, "mark_price"] = float("nan")
        instrument = make_instrument()

        with caplog.at_level("WARNING"):
            snaps = bucketed_depth_from_df(df, instrument)

        assert len(snaps) == 2
        assert all(snap.mark_price == snap.mark_price for snap in snaps)  # no NaN survives (NaN != NaN)

    def test_corrupt_row_skip_is_deterministic_same_row_always_skipped(self):
        """Determinism: replaying the same corrupt df twice must skip the
        exact same row and produce identical good snapshots both times."""
        df = _bucketed_df(n_rows=5)
        df.loc[2, "mark_price"] = float("inf")
        instrument = make_instrument()

        snaps_a = bucketed_depth_from_df(df, instrument)
        snaps_b = bucketed_depth_from_df(df, instrument)

        assert len(snaps_a) == len(snaps_b) == 4
        assert [s.ts_init for s in snaps_a] == [s.ts_init for s in snaps_b]

    def test_all_rows_corrupt_returns_empty_list_not_exception(self):
        """Pathological case: every row corrupt -- must return an empty list
        (the day has no usable depth data), never raise."""
        df = _bucketed_df(n_rows=2)
        df["mark_price"] = float("nan")
        instrument = make_instrument()

        snaps = bucketed_depth_from_df(df, instrument)
        assert snaps == []

    def test_all_rows_corrupt_in_present_file_logs_error_not_just_warning(self, caplog):
        """R4-3: an all-corrupt PRESENT file (total > 0, every row bad data)
        is a stronger signal than a legitimately-empty/missing day -- it
        must escalate to ERROR (in addition to the per-row WARNINGs), so an
        operator scanning logs for ERROR doesn't mistake systematic file
        corruption for the benign "no snapshots that day" case. Still
        returns [] -- this does not change the no-raise contract."""
        df = _bucketed_df(n_rows=2)
        df["mark_price"] = float("nan")
        instrument = make_instrument()

        with caplog.at_level("WARNING"):
            snaps = bucketed_depth_from_df(df, instrument)

        assert snaps == []
        error_records = [r for r in caplog.records if r.levelno == 40]  # logging.ERROR
        assert error_records, "an all-corrupt present file must log at ERROR level"

    def test_missing_columns_raises_instead_of_silently_returning_empty_day(self):
        """G8 (JD Round 3 fix): a systematic schema bug (df missing the
        expected bid/ask columns entirely -- wrong table, column typo,
        schema drift) must NOT degrade to a silent "0 depth snapshots this
        day". `_valid_buckets()`'s bare `getattr(row, ...)` raises
        AttributeError for EVERY row in that case -- that's structural, not
        a genuine per-row data corruption, and must propagate loudly
        instead of being swallowed by the per-row skip-and-continue."""
        df = _bucketed_df(n_rows=3).drop(
            columns=[f"bid_price_{i}" for i in range(20)] + [f"bid_qty_{i}" for i in range(20)]
        )
        instrument = make_instrument()

        with pytest.raises(AttributeError):
            bucketed_depth_from_df(df, instrument)

    def test_single_row_path_still_raises_on_corrupt_data(self):
        """The single-row call path (used by live/tick consumers, e.g.
        test_dom_parity.py) is UNCHANGED -- it still raises immediately.
        Only the DataFrame (whole-day) path skips-with-warning."""
        df = _bucketed_df(n_rows=1)
        df.loc[0, "mark_price"] = "not-a-number"
        instrument = make_instrument()
        row = next(df.itertuples(index=False))

        with pytest.raises((TypeError, ValueError)):
            bucketed_depth_from_df(row, instrument)


class TestOrderBookDepth10NeverReferenced:
    def test_orderbookdepth10_not_referenced_in_catalog_helpers(self):
        """spec scenario: OrderBookDepth10 is never used for this data."""
        import backend_nautilus.data.catalog_helpers as mod

        with open(mod.__file__, "r", encoding="utf-8") as f:
            source = f.read()

        assert not re.search(r"\bOrderBookDepth10\b", source)
