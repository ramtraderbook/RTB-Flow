"""Sub-window chunked day-loop (JD round1 dayloop fix) — CRITICAL 2 residual.

Prior round (`sdd/nautilus-l2-depth-feed-layering-pilot/jd-fix-round1-loader`)
bounded the PYTHON-SIDE peak of the raw-L2 feed to one <=20min batch, but left
the Nautilus `BacktestEngine`'s OWN internal accumulation unbounded across a
whole day (~28GB for a ~1000-level/side book) — documented as an
intentionally-RED test
(`test_raw_l2_day_scale_load.py::test_full_day_engine_side_accumulation_still_unbounded_DESIGN_DECISION_PENDING`).

This round closes that residual AT THE PRODUCTION CALL SITE: the day-loop in
`scripts/run_backtest_nautilus.py` now cycles `engine.run(streaming=True)` +
`engine.clear_data()` per <=20min sub-window (`_run_day_chunked_by_subwindow`)
instead of once per whole day, whenever a depth/raw-L2 actor is active. The
STEP1 empirical continuity proof (real `BacktestEngine`, see engram topic
"sdd/nautilus-l2-depth-feed-layering-pilot/jd-fix-round1-dayloop") showed
actor state, open positions/working orders, and the sim-clock all survive a
run()/clear_data() cycle boundary bit-identically to a single-shot run, as
long as sub-windows are fed in strictly ascending, non-overlapping order.

These tests prove, at the PRODUCTION function itself (not a throwaway probe):
  1. genuine RAM boundedness — no add_data() batch before a run()/clear_data()
     cycle ever exceeds one sub-window's worth of data (closing the
     previously-RED design decision for the call site that owns it);
  2. zero-loss/zero-duplication accounting — every tick/bar fed across all
     sub-windows of a day equals EXACTLY the whole-day unchunked equivalent
     (`trade_ticks_from_df`/`bars_from_df`), including a boundary tick/bar
     landing exactly on a sub-window edge or the day's own edge.

Run via .venv-nautilus ONLY:
    C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_dayloop_subwindow_chunking.py -v
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from backend_nautilus.backtest.data_loader import DataLoader
from backend_nautilus.backtest.engine_runner import _RAW_L2_ENGINE_BATCH_MS
from backend_nautilus.data.catalog_helpers import (
    bars_from_df,
    make_instrument,
    trade_ticks_from_df,
)
from backend_nautilus.data.depth_data import BucketedDepthSnapshot, RawL2Snapshot
from scripts.run_backtest_nautilus import _run_day_chunked_by_subwindow

_DAY_STR = "2026-07-09"
_DAY_START_MS = int(datetime(2026, 7, 9, tzinfo=timezone.utc).timestamp() * 1000)
_DAY_MS = 86_400_000


def _empty_df() -> pd.DataFrame:
    return pd.DataFrame(columns=["timestamp", "price", "quantity", "is_buyer_maker"])


def _synthetic_day_df() -> pd.DataFrame:
    """A handful of ticks spread across sub-windows, including one landing
    EXACTLY on a sub-window boundary and one on the day's own final ms."""
    rows = [
        {"timestamp": _DAY_START_MS, "price": 70000.0, "quantity": 0.01, "is_buyer_maker": False},
        {"timestamp": _DAY_START_MS + 5_000, "price": 70001.0, "quantity": 0.02, "is_buyer_maker": True},
        # Exactly on the 2nd sub-window's start boundary (20min in).
        {"timestamp": _DAY_START_MS + _RAW_L2_ENGINE_BATCH_MS, "price": 70002.0, "quantity": 0.03, "is_buyer_maker": False},
        # Mid-day, far sub-window.
        {"timestamp": _DAY_START_MS + 12 * 3_600_000, "price": 70050.0, "quantity": 0.05, "is_buyer_maker": True},
        # Last ms of the day.
        {"timestamp": _DAY_START_MS + _DAY_MS - 1, "price": 70100.0, "quantity": 0.01, "is_buyer_maker": False},
    ]
    df = pd.DataFrame(rows)
    return df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)


class TestMockedEngineSideRAMBound:
    """Closes the previously-RED design decision: proves the PRODUCTION
    sub-window loop genuinely bounds the engine's own internal accumulation,
    not just the Python-side batching from the prior round."""

    def test_raw_l2_only_bounds_accumulation_between_run_cycles(self, monkeypatch, tmp_path):
        sample_interval_ms = 100
        batch_snapshot_count = _RAW_L2_ENGINE_BATCH_MS // sample_interval_ms  # 12,000
        day_snapshot_count = batch_snapshot_count * 72

        instrument = make_instrument()

        def _fake_iter_raw_l2(self, date_from, date_to, symbol="btcusdt", sample_interval_ms=100):
            for i in range(day_snapshot_count):
                yield RawL2Snapshot(
                    instrument_id=instrument.id,
                    bid_prices=[], bid_qtys=[], ask_prices=[], ask_qtys=[],
                    gap=False, no_data=True,
                    ts_event=i * sample_interval_ms * 1_000_000,
                    ts_init=i * sample_interval_ms * 1_000_000,
                )

        monkeypatch.setattr(DataLoader, "iter_raw_l2", _fake_iter_raw_l2)

        mock_engine = MagicMock()
        call_log: list[tuple[str, int]] = []
        mock_engine.add_data.side_effect = lambda batch, **kw: call_log.append(("add_data", len(batch)))
        mock_engine.run.side_effect = lambda **kw: call_log.append(("run", 0))
        mock_engine.clear_data.side_effect = lambda: call_log.append(("clear_data", 0))

        last_price, last_ts = _run_day_chunked_by_subwindow(
            engine=mock_engine,
            instrument=instrument,
            df=_empty_df(),
            day_str=_DAY_STR,
            day_start_ms=_DAY_START_MS,
            feed_bracket_quotes=False,
            depth_active=False,
            raw_l2_active=True,
            data_dir=str(tmp_path),
            symbol="btcusdt",
            last_tick_price=None,
            last_tick_ts_ns=None,
        )

        assert mock_engine.run.call_count == 72, (
            f"expected exactly 72 run()/clear_data() cycles (one per 20min "
            f"sub-window over a full day), got {mock_engine.run.call_count}"
        )
        assert mock_engine.clear_data.call_count == 72

        # Walk the call log and verify NO add_data() total between two
        # consecutive run()->clear_data() boundaries ever exceeds one batch
        # — the genuine engine-side bound this round's fix must guarantee.
        pending = 0
        max_pending_before_run = 0
        for kind, size in call_log:
            if kind == "add_data":
                pending += size
            elif kind == "run":
                max_pending_before_run = max(max_pending_before_run, pending)
            elif kind == "clear_data":
                pending = 0

        assert max_pending_before_run <= batch_snapshot_count, (
            f"genuine engine-side RAM bound broken: {max_pending_before_run} "
            f"RawL2Snapshot-equivalent objects were pending in a single "
            f"run()/clear_data() cycle (bound = {batch_snapshot_count})"
        )

        total_fed = sum(size for kind, size in call_log if kind == "add_data")
        assert total_fed == day_snapshot_count

    def test_raw_l2_batches_align_exactly_with_subwindows_no_residual(self, monkeypatch, tmp_path):
        """If the two 20min grids ever drifted, the function must fail loud
        (RuntimeError), never silently drop a trailing batch."""
        instrument = make_instrument()

        def _fake_iter_raw_l2_one_extra_sample(self, date_from, date_to, symbol="btcusdt", sample_interval_ms=100):
            # One sample MORE than a full day's worth -> a stray 73rd partial
            # batch that the 72-iteration outer loop will never drain.
            count = (_RAW_L2_ENGINE_BATCH_MS // 100) * 72 + 1
            for i in range(count):
                yield RawL2Snapshot(
                    instrument_id=instrument.id,
                    bid_prices=[], bid_qtys=[], ask_prices=[], ask_qtys=[],
                    gap=False, no_data=True,
                    ts_event=i * 100 * 1_000_000,
                    ts_init=i * 100 * 1_000_000,
                )

        monkeypatch.setattr(DataLoader, "iter_raw_l2", _fake_iter_raw_l2_one_extra_sample)

        mock_engine = MagicMock()
        import pytest as _pytest

        with _pytest.raises(RuntimeError, match="unconsumed"):
            _run_day_chunked_by_subwindow(
                engine=mock_engine,
                instrument=instrument,
                df=_empty_df(),
                day_str=_DAY_STR,
                day_start_ms=_DAY_START_MS,
                feed_bracket_quotes=False,
                depth_active=False,
                raw_l2_active=True,
                data_dir=str(tmp_path),
                symbol="btcusdt",
                last_tick_price=None,
                last_tick_ts_ns=None,
            )


class TestTickBarAccountingCompleteness:
    """Proves the tick/bar slicing across sub-windows never drops or
    duplicates a row relative to the whole-day unchunked equivalent —
    including boundary ticks/bars landing exactly on a sub-window or day
    edge."""

    def test_every_tick_and_bar_fed_exactly_once(self, tmp_path):
        instrument = make_instrument()
        df = _synthetic_day_df()

        expected_ticks = trade_ticks_from_df(df, instrument)
        expected_bars = bars_from_df(df, instrument)

        mock_engine = MagicMock()
        fed_ticks: list = []
        fed_bars: list = []
        run_count = 0

        def _add_data(batch, **kw):
            if not batch:
                return
            # TradeTick vs Bar — both are real nautilus_trader types here
            # (no depth/raw-L2 active in this test), distinguish by class.
            from nautilus_trader.model.data import Bar, TradeTick

            if isinstance(batch[0], TradeTick):
                fed_ticks.extend(batch)
            elif isinstance(batch[0], Bar):
                fed_bars.extend(batch)

        mock_engine.add_data.side_effect = _add_data

        def _run(**kw):
            nonlocal run_count
            run_count += 1

        mock_engine.run.side_effect = _run

        last_price, last_ts = _run_day_chunked_by_subwindow(
            engine=mock_engine,
            instrument=instrument,
            df=df,
            day_str=_DAY_STR,
            day_start_ms=_DAY_START_MS,
            feed_bracket_quotes=False,
            depth_active=False,
            raw_l2_active=False,
            data_dir=str(tmp_path),
            symbol="btcusdt",
            last_tick_price=None,
            last_tick_ts_ns=None,
        )

        assert len(fed_ticks) == len(expected_ticks) == len(df)
        fed_ts_sorted = sorted(int(t.ts_event) for t in fed_ticks)
        expected_ts_sorted = sorted(int(t.ts_event) for t in expected_ticks)
        assert fed_ts_sorted == expected_ts_sorted, (
            "chunked sub-window ticks diverge from the whole-day unchunked "
            "equivalent (a tick was dropped, duplicated, or misassigned to "
            "the wrong sub-window)"
        )

        assert len(fed_bars) == len(expected_bars), (
            f"expected {len(expected_bars)} bars (whole-day aggregation), "
            f"got {len(fed_bars)} fed across sub-windows — a bar was dropped "
            f"or duplicated by the per-window slicing"
        )
        fed_bar_keys = sorted((str(b.bar_type), int(b.ts_event)) for b in fed_bars)
        expected_bar_keys = sorted((str(b.bar_type), int(b.ts_event)) for b in expected_bars)
        assert fed_bar_keys == expected_bar_keys

        assert last_price == float(df.iloc[-1]["price"])
        assert last_ts == int(df.iloc[-1]["timestamp"]) * 1_000_000

        # Every non-empty sub-window ran its own run()/clear_data() cycle —
        # since ticks span sub-windows 0, 0, 1, 36, 71 (5 distinct
        # sub-windows out of 72), expect exactly that many cycles (bars may
        # add a couple more windows for e.g. the 1D close, but never all 72
        # given how sparse this fixture is).
        assert 0 < run_count < 72
        assert mock_engine.clear_data.call_count == run_count


class TestDepthSnapshotCompletenessCheck:
    """JD round2 fix W4(b): the depth-snapshot path gets the SAME fail-loud
    completeness check the raw-L2 path already had (residual-batch guard).
    Before this fix, `add_depth_snapshots_window_to_engine`'s per-window
    `ts_init` filter had ZERO test coverage (all prior dayloop tests used
    `depth_active=False`) and no accounting — a depth snapshot whose
    `ts_init` falls outside EVERY sub-window's `[window_start, window_end)`
    bound (e.g. recorder clock skew placing it outside `[day_start,
    day_end]`) would be silently dropped."""

    @staticmethod
    def _depth_snapshot(instrument, ts_ms: int) -> BucketedDepthSnapshot:
        ts_ns = ts_ms * 1_000_000
        return BucketedDepthSnapshot(
            instrument_id=instrument.id,
            bid_prices=[70000.0], bid_qtys=[1.0],
            ask_prices=[70100.0], ask_qtys=[1.0],
            mark_price=70050.0,
            ts_event=ts_ns, ts_init=ts_ns,
        )

    def test_depth_snapshots_fed_completely_across_subwindows(self, monkeypatch, tmp_path):
        instrument = make_instrument()
        depths = [
            self._depth_snapshot(instrument, _DAY_START_MS),                          # first ms of day
            self._depth_snapshot(instrument, _DAY_START_MS + 5 * 60_000),             # 5min in
            # Exactly on the 2nd sub-window's start boundary (20min in) —
            # same edge case _synthetic_day_df() exercises for ticks.
            self._depth_snapshot(instrument, _DAY_START_MS + _RAW_L2_ENGINE_BATCH_MS),
            self._depth_snapshot(instrument, _DAY_START_MS + 12 * 3_600_000),          # mid-day
            self._depth_snapshot(instrument, _DAY_START_MS + _DAY_MS - 1),             # last ms of day
        ]
        monkeypatch.setattr(DataLoader, "load_depth", lambda self, *a, **k: depths)

        mock_engine = MagicMock()
        depth_add_data_sizes: list[int] = []

        def _add_data(batch, **kw):
            # Depth feed is the only add_data() caller in this test
            # (raw_l2_active=False, df is empty) that passes client_id —
            # ticks/bars never do (see engine_runner.add_depth_snapshots_
            # window_to_engine vs trade_ticks_from_df call sites).
            if kw.get("client_id") is not None:
                depth_add_data_sizes.append(len(batch))

        mock_engine.add_data.side_effect = _add_data

        _run_day_chunked_by_subwindow(
            engine=mock_engine,
            instrument=instrument,
            df=_empty_df(),
            day_str=_DAY_STR,
            day_start_ms=_DAY_START_MS,
            feed_bracket_quotes=False,
            depth_active=True,
            raw_l2_active=False,
            data_dir=str(tmp_path),
            symbol="btcusdt",
            last_tick_price=None,
            last_tick_ts_ns=None,
        )

        assert sum(depth_add_data_sizes) == len(depths), (
            "every depth snapshot must be fed exactly once across the "
            "sub-window loop when all timestamps fall within "
            "[day_start, day_end] — the completeness check must not raise "
            "for a genuinely complete feed"
        )

    def test_depth_snapshot_outside_all_subwindows_raises_completeness_error(
        self, monkeypatch, tmp_path
    ):
        instrument = make_instrument()
        depths = [
            self._depth_snapshot(instrument, _DAY_START_MS),
            # Deliberately BEFORE day_start (simulates recorder clock skew) —
            # add_depth_snapshots_window_to_engine's per-window ts_init filter
            # never matches this row in ANY sub-window (every window's start
            # bound is >= day_start_ns), so it would be silently dropped
            # without the completeness check this fix adds.
            self._depth_snapshot(instrument, _DAY_START_MS - 3_600_000),
        ]
        monkeypatch.setattr(DataLoader, "load_depth", lambda self, *a, **k: depths)

        mock_engine = MagicMock()
        import pytest as _pytest

        with _pytest.raises(RuntimeError, match="completeness"):
            _run_day_chunked_by_subwindow(
                engine=mock_engine,
                instrument=instrument,
                df=_empty_df(),
                day_str=_DAY_STR,
                day_start_ms=_DAY_START_MS,
                feed_bracket_quotes=False,
                depth_active=True,
                raw_l2_active=False,
                data_dir=str(tmp_path),
                symbol="btcusdt",
                last_tick_price=None,
                last_tick_ts_ns=None,
            )
