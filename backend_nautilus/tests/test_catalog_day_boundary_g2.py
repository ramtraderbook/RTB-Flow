"""Regression test for FIX G2 — catalog day-boundary double-feed.

`ParquetDataCatalog.trade_ticks()`/`.bars()` are inclusive on BOTH ends, and
bars are timestamped at their CLOSE (period_start + duration_ms). So a day's
last bar (and any tick exactly at midnight) sits on the same instant shared
with the NEXT day's query and, before the fix, was delivered TWICE — once per
adjacent day's per-day loop iteration in `scripts/run_backtest_nautilus.py`
(`--use-catalog` path only; the default pandas replay path is unaffected).

This test builds a synthetic 3-day `ParquetDataCatalog` (tempdir, no real
`data/` needed) with a tick AND a 1D bar sitting exactly on EACH internal
day boundary (day1/day2 and day2/day3), then replays the per-day
catalog-query + G2 filter loop exactly as `scripts/run_backtest_nautilus.py`
does, and asserts:
  (a) no item is duplicated across either internal boundary
  (b) no item is lost
  (c) the final day's (day3's) true closing bar/tick is present exactly
      once (not dropped by the filter, since there is no following day to
      catch it)
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
# NOTE: pytest's own package-rootdir insertion (backend_nautilus/tests both
# have __init__.py) may already have _PROJECT_ROOT somewhere in sys.path but
# NOT at index 0 — a plain "if not in sys.path" guard would then let
# _NAUTILUS_ROOT jump in front of it, and the "scripts" namespace package
# would resolve submodules from the MASTER checkout instead of this worktree.
# Force _PROJECT_ROOT to the front unconditionally.
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

# Also purge any already-cached "scripts" (sub)modules bound to the wrong
# checkout by an earlier-collected test file — sys.modules caching survives
# across sys.path reordering within the same process.
for _mod_name in list(sys.modules):
    if _mod_name == "scripts" or _mod_name.startswith("scripts."):
        del sys.modules[_mod_name]

nautilus_trader = pytest.importorskip("nautilus_trader")

from nautilus_trader.persistence.catalog import ParquetDataCatalog  # noqa: E402

from backend_nautilus.data.catalog_helpers import (  # noqa: E402
    make_instrument,
    trade_ticks_from_df,
    bars_from_df,
)
from scripts.run_backtest_nautilus import _filter_catalog_day_boundary  # noqa: E402


DAY1 = "2026-01-01"
DAY2 = "2026-01-02"
DAY3 = "2026-01-03"
DAYS = [DAY1, DAY2, DAY3]


def _day_bounds_ns(day_str: str) -> tuple[int, int]:
    dt = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_next = dt + timedelta(days=1)
    start_ns = int(dt.timestamp()) * 1_000_000_000
    end_ns = int(dt_next.timestamp()) * 1_000_000_000
    return start_ns, end_ns


def _day_start_ms(day_str: str) -> int:
    dt = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _build_synthetic_catalog(tmp_path: Path):
    """Three full days of trades — enough for bars_from_df to produce 1D
    bars whose close lands EXACTLY at the following day's start (the
    boundary case under test, at BOTH the day1/day2 and day2/day3 seams),
    plus ticks placed exactly at each midnight.
    """
    day1_start_ms = _day_start_ms(DAY1)
    day2_start_ms = _day_start_ms(DAY2)
    day3_start_ms = _day_start_ms(DAY3)

    rows = [
        # Day 1 trades.
        {"timestamp": day1_start_ms + 15, "price": 90000.0, "quantity": 0.01, "is_buyer_maker": False},
        {"timestamp": day1_start_ms + 3_600_000, "price": 90010.0, "quantity": 0.02, "is_buyer_maker": True},
        {"timestamp": day1_start_ms + 43_200_000, "price": 90020.0, "quantity": 0.03, "is_buyer_maker": False},
        # Tick exactly AT the day1/day2 boundary (midnight) — ambiguous instant.
        {"timestamp": day2_start_ms, "price": 90030.0, "quantity": 0.04, "is_buyer_maker": False},
        # Day 2 trades.
        {"timestamp": day2_start_ms + 3_600_000, "price": 90040.0, "quantity": 0.05, "is_buyer_maker": True},
        {"timestamp": day2_start_ms + 43_200_000, "price": 90050.0, "quantity": 0.06, "is_buyer_maker": False},
        # Tick exactly AT the day2/day3 boundary (midnight) — ambiguous instant.
        {"timestamp": day3_start_ms, "price": 90060.0, "quantity": 0.07, "is_buyer_maker": False},
        # Day 3 trades (final day of the requested range).
        {"timestamp": day3_start_ms + 3_600_000, "price": 90070.0, "quantity": 0.08, "is_buyer_maker": True},
        {"timestamp": day3_start_ms + 43_200_000, "price": 90080.0, "quantity": 0.09, "is_buyer_maker": False},
    ]
    df = pd.DataFrame(rows).sort_values("timestamp", kind="mergesort").reset_index(drop=True)

    instrument = make_instrument()
    ticks = trade_ticks_from_df(df, instrument)
    bars = bars_from_df(df, instrument)

    catalog_dir = tmp_path / "catalog"
    catalog_dir.mkdir(parents=True, exist_ok=True)
    catalog = ParquetDataCatalog(str(catalog_dir))
    catalog.write_data(ticks)
    catalog.write_data(bars)

    return catalog, instrument, ticks, bars


def test_g2_no_duplication_no_loss_across_boundaries(tmp_path):
    catalog, instrument, all_ticks, all_bars = _build_synthetic_catalog(tmp_path)
    instrument_id = instrument.id.value

    delivered_tick_events: list[int] = []
    delivered_bar_events: list[tuple[str, int]] = []

    for day_idx, day_str in enumerate(DAYS):
        start_ns, end_ns = _day_bounds_ns(day_str)
        is_last_day = day_idx == len(DAYS) - 1

        ticks = catalog.trade_ticks(instrument_ids=[instrument_id], start=start_ns, end=end_ns)
        bars = catalog.bars(instrument_ids=[instrument_id], start=start_ns, end=end_ns)

        # FIX E: type-aware exemption — ticks never keep the final-day
        # boundary item (it belongs to the day AFTER --to), bars do (true
        # closing bar).
        ticks = _filter_catalog_day_boundary(ticks, end_ns, is_last_day, keep_final_day_boundary=False)
        bars = _filter_catalog_day_boundary(bars, end_ns, is_last_day, use_init_timestamp=True)

        delivered_tick_events.extend(int(t.ts_event) for t in ticks)
        delivered_bar_events.extend((str(b.bar_type), int(b.ts_event)) for b in bars)

    # (b) nothing lost — every written tick/bar must be delivered at least once.
    written_tick_events = {int(t.ts_event) for t in all_ticks}
    written_bar_events = {(str(b.bar_type), int(b.ts_event)) for b in all_bars}
    assert set(delivered_tick_events) == written_tick_events, "some tick(s) lost across the day-boundary fix"
    assert set(delivered_bar_events) == written_bar_events, "some bar(s) lost across the day-boundary fix"

    # (a) no duplication — every tick/bar delivered EXACTLY once across the run.
    assert len(delivered_tick_events) == len(written_tick_events), (
        "tick(s) duplicated across a day boundary "
        f"(delivered={len(delivered_tick_events)}, unique_written={len(written_tick_events)})"
    )
    assert len(delivered_bar_events) == len(written_bar_events), (
        "bar(s) duplicated across a day boundary "
        f"(delivered={len(delivered_bar_events)}, unique_written={len(written_bar_events)})"
    )

    # Specifically: each boundary tick must appear exactly once (the concrete
    # double-feed scenario from the audit finding).
    _, day1_end_ns = _day_bounds_ns(DAY1)
    _, day2_end_ns = _day_bounds_ns(DAY2)
    for boundary_ns in (day1_end_ns, day2_end_ns):
        count = sum(1 for ts in delivered_tick_events if ts == boundary_ns)
        assert count == 1, f"boundary tick @ {boundary_ns} delivered {count} times, expected exactly 1"


def test_g2_final_day_closing_bar_not_dropped(tmp_path):
    """Day3's TRUE closing 1D bar sits exactly at day3's own end_ns. Since
    day3 is the LAST day of the requested range, there is no following
    day-query to pick it up, so the filter must NOT drop it.
    """
    catalog, instrument, all_ticks, all_bars = _build_synthetic_catalog(tmp_path)
    instrument_id = instrument.id.value

    day_idx = len(DAYS) - 1  # DAY3 — the last day
    day_str = DAYS[day_idx]
    start_ns, end_ns = _day_bounds_ns(day_str)
    is_last_day = day_idx == len(DAYS) - 1
    assert is_last_day

    ticks = catalog.trade_ticks(instrument_ids=[instrument_id], start=start_ns, end=end_ns)
    bars = catalog.bars(instrument_ids=[instrument_id], start=start_ns, end=end_ns)

    filtered_ticks = _filter_catalog_day_boundary(ticks, end_ns, is_last_day, keep_final_day_boundary=False)
    filtered_bars = _filter_catalog_day_boundary(bars, end_ns, is_last_day, use_init_timestamp=True)

    # Day3's 1D bar closes exactly at end_ns (day3_start + 1 day).
    day3_1d_bars = [b for b in all_bars if "-1-DAY-" in str(b.bar_type) and int(b.ts_event) == end_ns]
    assert day3_1d_bars, "test setup sanity: expected a 1D bar closing exactly at day3's end_ns"

    delivered_ts = {int(b.ts_event) for b in filtered_bars if "-1-DAY-" in str(b.bar_type)}
    assert end_ns in delivered_ts, "final day's true closing 1D bar was dropped by the boundary filter"

    # Every tick placed within day3 (including the day2/day3 boundary tick at
    # start_ns, inclusive) must survive on the last day's unfiltered query.
    delivered_tick_ts = {int(t.ts_event) for t in filtered_ticks}
    assert start_ns in delivered_tick_ts, "day2/day3 boundary tick missing from the final day's delivery"


def test_g2_non_last_day_excludes_boundary_item():
    """Non-last days must exclude ts_event == end_ns so the NEXT day's
    (inclusive) query is the sole deliverer of that instant — regardless of
    `keep_final_day_boundary` (only relevant when `is_last_day` is True)."""

    class _Fake:
        def __init__(self, ts_event):
            self.ts_event = ts_event

    end_ns = 1_767_312_000_000_000_000
    items = [_Fake(end_ns - 1), _Fake(end_ns)]

    filtered = _filter_catalog_day_boundary(items, end_ns, is_last_day=False)
    assert [i.ts_event for i in filtered] == [end_ns - 1]

    # Final day, keep_final_day_boundary=True (default — the `bars` call
    # site): the true closing item at end_ns is kept.
    filtered_last_bar = _filter_catalog_day_boundary(items, end_ns, is_last_day=True)
    assert [i.ts_event for i in filtered_last_bar] == [end_ns - 1, end_ns]


def test_g2_final_day_boundary_is_type_aware():
    """FIX E — the final-day exemption must be TYPE-AWARE: a `TradeTick` at
    end_ns on the final day is out-of-range (day AFTER --to) and must be
    DROPPED even though it is the final day; a `Bar` at end_ns on the final
    day is the true closing bar and must be KEPT."""

    class _Fake:
        def __init__(self, ts_event):
            self.ts_event = ts_event

    end_ns = 1_767_312_000_000_000_000
    items = [_Fake(end_ns - 1), _Fake(end_ns)]

    # ticks call site: keep_final_day_boundary=False -> boundary item DROPPED.
    filtered_ticks = _filter_catalog_day_boundary(
        items, end_ns, is_last_day=True, keep_final_day_boundary=False
    )
    assert [i.ts_event for i in filtered_ticks] == [end_ns - 1], (
        "final-day tick at end_ns must be dropped (belongs to the day AFTER --to)"
    )

    # bars call site: keep_final_day_boundary=True (default) -> boundary item KEPT.
    filtered_bars = _filter_catalog_day_boundary(items, end_ns, is_last_day=True)
    assert [i.ts_event for i in filtered_bars] == [end_ns - 1, end_ns], (
        "final-day bar at end_ns is the true closing bar and must be kept"
    )
