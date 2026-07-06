"""Regression tests for FIX G5 (uniform stable sort) and FIX G7 (missing-day
warnings) in backend_nautilus/backtest/data_loader.py.

G5: same-millisecond aggTrades ties must resolve identically regardless of
which loader path reads them. `iter_agg_trades_by_day`, `iter_depth`,
`iter_liquidations_by_day` and `_load_range` now all use
`kind="mergesort"` (stable), matching the pre-existing `load_agg_trades_before`
stable sort — if this ever regresses to pandas' default quicksort, an
already-sorted-with-ties input read in a non-presorted row order would
silently reorder, a fidelity divergence between warmup and replay.

G7: a missing per-day parquet was only `logger.debug`'d, invisible to the
caller. `_load_range` (used by `load_oi_history`/`load_liquidations`/
`load_depth_snapshots`) and the `iter_*_by_day` generators must now emit
ONE `logger.warning` naming the gap when some (but not all) requested days
are missing.
"""
from __future__ import annotations

import logging

import pandas as pd

from backend_nautilus.backtest.data_loader import DataLoader


def _write_aggtrades_with_ties(path, base_ms: int) -> None:
    """Rows deliberately NOT pre-sorted, with same-ms ties whose relative
    order in the source file should be preserved by a STABLE sort.
    """
    rows = [
        {"timestamp": base_ms + 100, "price": 3.0, "quantity": 0.3, "is_buyer_maker": False},  # tie group B, 2nd
        {"timestamp": base_ms + 50, "price": 1.0, "quantity": 0.1, "is_buyer_maker": False},   # earlier ts
        {"timestamp": base_ms + 100, "price": 2.0, "quantity": 0.2, "is_buyer_maker": True},    # tie group B, 1st (appears after B-2nd in file, but must sort by ts then keep original relative order among ties)
    ]
    # Deliberately write out of timestamp order so a real sort is exercised;
    # ties (both @ base_ms+100) keep their FILE order (price=3.0 row first,
    # then price=2.0 row) since that's the order they appear above.
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path, index=False)


def test_iter_agg_trades_by_day_uses_stable_mergesort(tmp_path):
    day = "2026-04-01"
    base_ms = 1_780_358_400_000  # arbitrary fixed epoch ms, not date-accurate
    agg_path = tmp_path / "btcusdt" / "aggTrades" / f"{day}.parquet"
    _write_aggtrades_with_ties(agg_path, base_ms)

    loader = DataLoader(data_dir=str(tmp_path))
    _, df = next(loader.iter_agg_trades_by_day(day, day))

    # Reference: pandas mergesort applied directly to the same raw rows.
    raw = pd.read_parquet(agg_path)
    expected = raw.sort_values("timestamp", kind="mergesort").reset_index(drop=True)

    pd.testing.assert_frame_equal(df, expected)
    # Sanity: the tie group @ base_ms+100 must keep FILE order (price 3.0 before 2.0).
    tie_rows = df[df["timestamp"] == base_ms + 100]
    assert list(tie_rows["price"]) == [3.0, 2.0], (
        "stable sort must preserve original file order for same-ms ties"
    )


def test_iter_liquidations_by_day_uses_stable_mergesort(tmp_path):
    day = "2026-04-01"
    base_ms = 1_780_358_400_000
    liq_path = tmp_path / "btcusdt" / "liquidations" / f"{day}.parquet"
    liq_path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"timestamp": base_ms + 100, "price": 3.0, "quantity": 0.3, "side": "SELL"},
        {"timestamp": base_ms + 50, "price": 1.0, "quantity": 0.1, "side": "BUY"},
        {"timestamp": base_ms + 100, "price": 2.0, "quantity": 0.2, "side": "SELL"},
    ]
    pd.DataFrame(rows).to_parquet(liq_path, index=False)

    loader = DataLoader(data_dir=str(tmp_path))
    _, df = next(loader.iter_liquidations_by_day(day, day))

    tie_rows = df[df["timestamp"] == base_ms + 100]
    assert list(tie_rows["price"]) == [3.0, 2.0], (
        "stable sort must preserve original file order for same-ms ties"
    )


def test_load_range_uses_stable_mergesort_for_oi_history(tmp_path):
    day = "2026-04-01"
    base_ms = 1_780_358_400_000
    oi_path = tmp_path / "btcusdt" / "oi_history" / f"{day}.parquet"
    oi_path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"timestamp": base_ms + 100, "sumOpenInterest": 30.0},
        {"timestamp": base_ms + 50, "sumOpenInterest": 10.0},
        {"timestamp": base_ms + 100, "sumOpenInterest": 20.0},
    ]
    pd.DataFrame(rows).to_parquet(oi_path, index=False)

    loader = DataLoader(data_dir=str(tmp_path))
    df = loader.load_oi_history(day, day)

    tie_rows = df[df["timestamp"] == base_ms + 100]
    assert list(tie_rows["sumOpenInterest"]) == [30.0, 20.0], (
        "stable sort must preserve original file order for same-ms ties"
    )


def test_load_range_warns_on_partial_missing_days(tmp_path, caplog):
    day1 = "2026-04-01"
    day2 = "2026-04-02"  # deliberately missing
    base_ms = 1_780_358_400_000
    oi_path = tmp_path / "btcusdt" / "oi_history" / f"{day1}.parquet"
    oi_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"timestamp": base_ms, "sumOpenInterest": 10.0}]).to_parquet(oi_path, index=False)

    loader = DataLoader(data_dir=str(tmp_path))
    with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.data_loader"):
        loader.load_oi_history(day1, day2)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any(day2 in r.getMessage() or "1/2" in r.getMessage() for r in warnings), (
        "expected a single warning naming the missing day, got: "
        f"{[r.getMessage() for r in warnings]}"
    )
    # One warning per call, not one per missing file.
    gap_warnings = [r for r in warnings if "oi_history" in r.getMessage()]
    assert len(gap_warnings) == 1


def test_iter_agg_trades_by_day_warns_on_partial_missing_days(tmp_path, caplog):
    day1 = "2026-04-01"
    day2 = "2026-04-02"  # deliberately missing
    base_ms = 1_780_358_400_000
    agg_path = tmp_path / "btcusdt" / "aggTrades" / f"{day1}.parquet"
    _write_aggtrades_with_ties(agg_path, base_ms)

    loader = DataLoader(data_dir=str(tmp_path))
    with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.data_loader"):
        list(loader.iter_agg_trades_by_day(day1, day2))

    gap_warnings = [
        r for r in caplog.records
        if r.levelno == logging.WARNING and "aggTrades" in r.getMessage()
    ]
    assert len(gap_warnings) == 1, (
        f"expected exactly one aggTrades gap warning, got: {[r.getMessage() for r in caplog.records]}"
    )
