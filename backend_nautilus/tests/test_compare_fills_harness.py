"""Unit tests for scripts/compare_fills_vs_backtest.py matcher (WU5, H3).

Only tests the pure matching/diff/summary logic (no subprocess, no I/O beyond
tmp_path fixtures for load_real_fills). No wall-clock enters any of this --
timestamps come only from the fixtures.

Run (must use .venv-nautilus):
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_compare_fills_harness.py -v
"""
from __future__ import annotations

import json
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest

from backend_nautilus.analysis.contracts import Trade
from scripts.compare_fills_vs_backtest import (
    FillComparisonError,
    _leg_matches,
    adverse_slippage_bps,
    aggregate_fills_by_order,
    load_real_fills,
    pair_and_diff,
    summarize,
)


def _fill(
    client_order_id: str,
    ts_event_ms: int,
    order_side: str,
    last_px: float,
    *,
    latency_ms=10,
    commission=0.5,
    tags=None,
    position_id=None,
) -> dict:
    return {
        "client_order_id": client_order_id,
        "venue_order_id": f"V-{client_order_id}",
        "ts_submit_ms": ts_event_ms - (latency_ms or 0) if latency_ms is not None else None,
        "ts_event_ms": ts_event_ms,
        "latency_to_fill_ms": latency_ms,
        "order_side": order_side,
        "order_type": "MARKET",
        "last_qty": 0.1,
        "last_px": last_px,
        "avg_px": None,
        "commission": commission,
        "commission_currency": "USDT",
        "liquidity_side": "TAKER",
        "tags": tags,
        "position_id": position_id,
    }


def _trade(
    trade_id: int,
    direction: str,
    entry_time: int,
    exit_time: int,
    entry_price: float,
    exit_price: float,
    *,
    entry_fee: float = 0.4,
    exit_fee: float = 0.4,
    exit_reason: str = "TP1",
    is_partial: bool = False,
) -> Trade:
    return Trade(
        id=trade_id,
        strategy_name="test_strategy",
        direction=direction,
        entry_time=entry_time,
        exit_time=exit_time,
        entry_price=entry_price,
        exit_price=exit_price,
        exit_reason=exit_reason,
        pnl_gross=1.0,
        pnl_net=0.5,
        pnl_pct=0.01,
        duration_seconds=60.0,
        max_favorable=0.0,
        max_adverse=0.0,
        convergence_score=2,
        market_mode="TRENDING_BULLISH",
        position_size_usdt=100.0,
        leverage=5,
        entry_fee=entry_fee,
        exit_fee=exit_fee,
        is_partial=is_partial,
    )


# ---------------------------------------------------------------------------
# T1 -- load_real_fills reads and sorts JSONL deterministically
# ---------------------------------------------------------------------------

def test_load_real_fills_sorted(tmp_path):
    path = tmp_path / "fills.jsonl"
    rows = [
        _fill("C2", 2000, "SELL", 50100.0),
        _fill("C1", 1000, "BUY", 50000.0),
    ]
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")

    loaded = load_real_fills(str(path))
    assert [r["client_order_id"] for r in loaded] == ["C1", "C2"]


def test_load_real_fills_missing_file_raises(tmp_path):
    with pytest.raises(FillComparisonError, match="not found"):
        load_real_fills(str(tmp_path / "missing.jsonl"))


def test_load_real_fills_malformed_line_raises(tmp_path):
    path = tmp_path / "fills.jsonl"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("not json\n")
    with pytest.raises(FillComparisonError, match="malformed"):
        load_real_fills(str(path))


# ---------------------------------------------------------------------------
# T2 -- correct pairing + bps/latency computation for a clean 1:1 match
# ---------------------------------------------------------------------------

def test_correct_pairing_and_diff_computation():
    real_fills = [
        _fill("C1e", 1_000_000, "BUY", 50005.0, latency_ms=120),
        _fill("C1x", 1_060_000, "SELL", 50205.0, latency_ms=80),
    ]
    trades = [_trade(1, "LONG", 1_000_000, 1_060_000, 50000.0, 50200.0)]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)

    assert unmatched == []
    assert len(diffs) == 1
    d = diffs[0]
    assert d["trade_id"] == 1
    # entry: (50005-50000)/50000 * 10000 = 1.0 bps
    assert d["entry_price_delta_bps"] == pytest.approx(1.0)
    # exit: (50205-50200)/50200 * 10000 ~= 0.9960 bps
    assert d["exit_price_delta_bps"] == pytest.approx((50205.0 - 50200.0) / 50200.0 * 10_000)
    assert d["entry_latency_ms"] == 120
    assert d["exit_latency_ms"] == 80
    assert d["entry_commission_delta"] == pytest.approx(0.5 - 0.4)
    assert d["exit_commission_delta"] == pytest.approx(0.5 - 0.4)


def test_short_direction_side_expectations():
    real_fills = [
        _fill("C1e", 1_000_000, "SELL", 50000.0),
        _fill("C1x", 1_060_000, "BUY", 49800.0),
    ]
    trades = [_trade(1, "SHORT", 1_000_000, 1_060_000, 50000.0, 49800.0)]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)
    assert unmatched == []
    assert len(diffs) == 1


# ---------------------------------------------------------------------------
# T3 -- unmatched: side mismatch never silently paired
# ---------------------------------------------------------------------------

def test_side_mismatch_is_unmatched_not_silently_paired():
    real_fills = [
        _fill("C1e", 1_000_000, "SELL", 50000.0),  # wrong side for a LONG entry
        _fill("C1x", 1_060_000, "SELL", 50200.0),
    ]
    trades = [_trade(1, "LONG", 1_000_000, 1_060_000, 50000.0, 50200.0)]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)
    assert diffs == []
    assert len(unmatched) == 1
    assert unmatched[0]["reason"] == "side_mismatch"


# ---------------------------------------------------------------------------
# T4 -- unmatched: timestamp outside tolerance
# ---------------------------------------------------------------------------

def test_timestamp_outside_tolerance_is_unmatched():
    real_fills = [
        _fill("C1e", 1_000_000, "BUY", 50000.0),
        _fill("C1x", 1_060_000, "SELL", 50200.0),
    ]
    # Backtest entry_time is 10 minutes away from the real fill -> outside a 1s tolerance
    trades = [_trade(1, "LONG", 1_000_000 + 600_000, 1_060_000, 50000.0, 50200.0)]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)
    assert diffs == []
    assert len(unmatched) == 1
    assert unmatched[0]["reason"] == "timestamp_tolerance_exceeded"


# ---------------------------------------------------------------------------
# T5 -- unmatched: real-order-count vs backtest-trade-count asymmetry is
# DETECTED UP FRONT as a single explicit diagnostic (never a confusing
# cascade of side_mismatch/timestamp_tolerance/odd-leftover noise). This
# covers both a leftover unpaired real order and a real/backtest count
# mismatch -- same underlying asymmetry class (see FIX 2 / module docstring
# KNOWN LIMITATION: partial-TP positions are the primary real-world cause).
# ---------------------------------------------------------------------------

def test_leftover_real_order_triggers_asymmetry_diagnostic():
    real_fills = [
        _fill("C1e", 1_000_000, "BUY", 50000.0),
        _fill("C1x", 1_060_000, "SELL", 50200.0),
        _fill("C2e", 2_000_000, "BUY", 51000.0),  # leftover, no matching exit order
    ]
    trades = [_trade(1, "LONG", 1_000_000, 1_060_000, 50000.0, 50200.0)]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)
    assert diffs == []
    assert len(unmatched) == 1
    assert unmatched[0]["reason"] == "partial_tp_session_unsupported"
    assert unmatched[0]["real_order_count"] == 3
    assert unmatched[0]["backtest_trade_count"] == 1
    assert unmatched[0]["expected_real_order_count"] == 2


def test_more_backtest_trades_than_real_pairs_triggers_asymmetry_diagnostic():
    real_fills = [
        _fill("C1e", 1_000_000, "BUY", 50000.0),
        _fill("C1x", 1_060_000, "SELL", 50200.0),
    ]
    trades = [
        _trade(1, "LONG", 1_000_000, 1_060_000, 50000.0, 50200.0),
        _trade(2, "LONG", 2_000_000, 2_060_000, 51000.0, 51200.0),
    ]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)
    assert diffs == []
    assert len(unmatched) == 1
    assert unmatched[0]["reason"] == "partial_tp_session_unsupported"
    assert unmatched[0]["real_order_count"] == 2
    assert unmatched[0]["backtest_trade_count"] == 2
    assert unmatched[0]["expected_real_order_count"] == 4


# ---------------------------------------------------------------------------
# T7 -- aggregate_fills_by_order: multiple partial fills on the SAME
# client_order_id collapse into one order execution (summed qty, VWAP
# price, summed commission) -- this must happen BEFORE entry/exit pairing.
# ---------------------------------------------------------------------------

def test_aggregate_fills_by_order_vwap_and_sums():
    real_fills = [
        _fill("C1e", 1_000_000, "BUY", 50000.0, commission=0.2),
        _fill("C1e", 1_000_100, "BUY", 50010.0, commission=0.2),  # 2nd partial fill, same order
    ]
    orders = aggregate_fills_by_order(real_fills)
    assert len(orders) == 1
    order = orders[0]
    assert order["client_order_id"] == "C1e"
    assert order["last_qty"] == pytest.approx(0.2)  # 0.1 + 0.1
    # VWAP: (0.1*50000 + 0.1*50010) / 0.2 = 50005.0
    assert order["last_px"] == pytest.approx(50005.0)
    assert order["commission"] == pytest.approx(0.4)
    # ts_event_ms takes the LATEST fill's timestamp (order completion time).
    assert order["ts_event_ms"] == 1_000_100


def test_aggregate_fills_by_order_none_commission_leg_is_unknown():
    """A multi-fill order with a None commission on ANY leg must aggregate to
    an unknown (None) commission, never an understated partial sum --
    regardless of whether the None leg is the first or a later fill."""
    # None on the FIRST fill, real commission on the second.
    real_fills_first_none = [
        _fill("C2e", 1_000_000, "BUY", 50000.0, commission=None),
        _fill("C2e", 1_000_100, "BUY", 50010.0, commission=0.2),
    ]
    order = aggregate_fills_by_order(real_fills_first_none)[0]
    assert order["commission"] is None
    assert order["last_qty"] == pytest.approx(0.2)

    # None on a LATER fill, real commission on the first.
    real_fills_later_none = [
        _fill("C3e", 1_000_000, "BUY", 50000.0, commission=0.2),
        _fill("C3e", 1_000_100, "BUY", 50010.0, commission=None),
    ]
    order = aggregate_fills_by_order(real_fills_later_none)[0]
    assert order["commission"] is None
    assert order["last_qty"] == pytest.approx(0.2)


def test_aggregate_fills_by_order_none_coid_rows_never_merge(capsys):
    """L-agg-None: two fill rows with a missing/empty client_order_id must
    NOT be merged into a single phantom order -- they must be excluded from
    aggregation entirely (fail-loud via stderr warning), never silently
    collapsed under a shared None/"" key."""
    real_fills = [
        _fill("C4e", 1_000_000, "BUY", 50000.0, commission=0.2),
        _fill(None, 1_000_050, "BUY", 60000.0, commission=0.3),
        _fill("", 1_000_075, "SELL", 70000.0, commission=0.1),
    ]
    orders = aggregate_fills_by_order(real_fills)
    # Only the well-formed C4e row survives -- the two coid-less rows are
    # dropped, never merged into a single None-keyed "order".
    assert len(orders) == 1
    assert orders[0]["client_order_id"] == "C4e"
    assert orders[0]["last_qty"] == pytest.approx(0.1)
    assert orders[0]["last_px"] == pytest.approx(50000.0)

    captured = capsys.readouterr()
    assert "WARNING" in captured.err
    assert "excluded 2 fill row" in captured.err


# ---------------------------------------------------------------------------
# T8 -- partial-TP fill-count asymmetry: 3 real orders (1 entry + 2 partial
# TP exits) vs 2 backtest Trade legs. Explicit diagnostic + non-zero-exit
# posture (no diffs produced), never a silent/confusing pairing attempt.
# ---------------------------------------------------------------------------

def test_partial_tp_three_orders_vs_two_backtest_legs_is_unsupported():
    real_fills = [
        _fill("C1e", 1_000_000, "BUY", 50000.0),   # shared entry
        _fill("C1x_tp1", 1_030_000, "SELL", 50100.0),  # TP1 partial exit
        _fill("C1x_final", 1_060_000, "SELL", 50200.0),  # final exit
    ]
    trades = [
        _trade(1, "LONG", 1_000_000, 1_030_000, 50000.0, 50100.0),  # leg 1 (TP1)
        _trade(2, "LONG", 1_000_000, 1_060_000, 50000.0, 50200.0),  # leg 2 (final)
    ]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)
    assert diffs == []
    assert len(unmatched) == 1
    diag = unmatched[0]
    assert diag["reason"] == "partial_tp_session_unsupported"
    assert diag["real_order_count"] == 3
    assert diag["backtest_trade_count"] == 2
    assert diag["expected_real_order_count"] == 4


# ---------------------------------------------------------------------------
# T6 -- summarize() aggregates matched diffs only; unmatched_count is exposed
# ---------------------------------------------------------------------------

def test_summarize_aggregates_and_reports_unmatched():
    real_fills = [
        _fill("C1e", 1_000_000, "BUY", 50005.0, latency_ms=100),
        _fill("C1x", 1_060_000, "SELL", 50210.0, latency_ms=50),
    ]
    trades = [_trade(1, "LONG", 1_000_000, 1_060_000, 50000.0, 50200.0)]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)
    summary = summarize(diffs, len(unmatched))

    assert summary["matched_trade_count"] == 1
    assert summary["unmatched_count"] == 0
    assert summary["adverse_slippage_bps_median"] is not None
    assert summary["entry_adverse_slippage_bps_median"] is not None
    assert summary["exit_adverse_slippage_bps_median"] is not None
    assert summary["mean_latency_to_fill_ms"] == pytest.approx((100 + 50) / 2)


def test_summarize_empty_diffs_reports_none_stats():
    summary = summarize([], unmatched_count=3)
    assert summary["matched_trade_count"] == 0
    assert summary["unmatched_count"] == 3
    assert summary["adverse_slippage_bps_median"] is None
    assert summary["entry_adverse_slippage_bps_median"] is None
    assert summary["exit_adverse_slippage_bps_median"] is None
    assert summary["mean_latency_to_fill_ms"] is None


# ---------------------------------------------------------------------------
# WU1 (H3) -- adverse_slippage_bps: full 4-way direction/leg sign matrix.
# Positive = ADVERSE (worse execution than backtest reference price).
# ---------------------------------------------------------------------------

def test_adverse_slippage_long_entry_paid_more_is_adverse():
    # LONG entry, fill_px > ref_px (paid MORE) -> adverse (positive).
    assert adverse_slippage_bps(50050.0, 50000.0, "LONG", "entry") == pytest.approx(10.0)


def test_adverse_slippage_long_entry_paid_less_is_favorable():
    # LONG entry, fill_px < ref_px (paid LESS) -> favorable (negative).
    assert adverse_slippage_bps(49950.0, 50000.0, "LONG", "entry") == pytest.approx(-10.0)


def test_adverse_slippage_long_exit_received_less_is_adverse():
    # LONG exit, fill_px < ref_px (received LESS) -> adverse (positive).
    assert adverse_slippage_bps(49950.0, 50000.0, "LONG", "exit") == pytest.approx(10.0)


def test_adverse_slippage_long_exit_received_more_is_favorable():
    # LONG exit, fill_px > ref_px (received MORE) -> favorable (negative).
    assert adverse_slippage_bps(50050.0, 50000.0, "LONG", "exit") == pytest.approx(-10.0)


def test_adverse_slippage_short_entry_received_less_is_adverse():
    # SHORT entry, fill_px < ref_px (received LESS on the short open) -> adverse.
    assert adverse_slippage_bps(49950.0, 50000.0, "SHORT", "entry") == pytest.approx(10.0)


def test_adverse_slippage_short_entry_received_more_is_favorable():
    # SHORT entry, fill_px > ref_px (received MORE on the short open) -> favorable.
    assert adverse_slippage_bps(50050.0, 50000.0, "SHORT", "entry") == pytest.approx(-10.0)


def test_adverse_slippage_short_exit_paid_more_is_adverse():
    # SHORT exit, fill_px > ref_px (paid MORE to cover) -> adverse.
    assert adverse_slippage_bps(50050.0, 50000.0, "SHORT", "exit") == pytest.approx(10.0)


def test_adverse_slippage_short_exit_paid_less_is_favorable():
    # SHORT exit, fill_px < ref_px (paid LESS to cover) -> favorable.
    assert adverse_slippage_bps(49950.0, 50000.0, "SHORT", "exit") == pytest.approx(-10.0)


def test_adverse_slippage_rejects_unknown_direction_leg():
    with pytest.raises(ValueError):
        adverse_slippage_bps(50000.0, 50000.0, "LONG", "unknown_leg")
    with pytest.raises(ValueError):
        adverse_slippage_bps(50000.0, 50000.0, "SIDEWAYS", "entry")


# ---------------------------------------------------------------------------
# WU1 (H3) regression -- a favorable-looking raw signed exit delta (-10bps)
# is ACTUALLY adverse for a LONG position (received less), and must NOT
# cancel against the adverse +10bps entry delta in the pooled percentile.
# Before the fix, `price_delta_bps_p95` pooled RAW signed deltas -- a +10 and
# a -10 average to ~0, hiding the true adverse tail.
# ---------------------------------------------------------------------------

def test_adverse_p95_does_not_cancel_raw_signed_deltas():
    real_fills = [
        _fill("C1e", 1_000_000, "BUY", 50050.0),   # raw entry delta = +10bps
        _fill("C1x", 1_060_000, "SELL", 49950.0),  # raw exit delta = -10bps
    ]
    trades = [_trade(1, "LONG", 1_000_000, 1_060_000, 50000.0, 50000.0)]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)
    assert unmatched == []
    d = diffs[0]

    # Raw signed deltas ARE still exposed (audit) and DO have opposite signs.
    assert d["entry_price_delta_bps"] == pytest.approx(10.0)
    assert d["exit_price_delta_bps"] == pytest.approx(-10.0)

    # But BOTH are adverse for a LONG position (paid more on entry, received
    # less on exit) -- adverse bps are both +10, never cancelling.
    assert d["entry_adverse_bps"] == pytest.approx(10.0)
    assert d["exit_adverse_bps"] == pytest.approx(10.0)

    summary = summarize(diffs, len(unmatched))
    # Pooled adverse p95 must be POSITIVE (both legs are adverse) -- a naive
    # raw-signed pool would have averaged these to ~0.
    assert summary["adverse_slippage_bps_p95"] == pytest.approx(10.0)
    assert summary["adverse_slippage_bps_median"] == pytest.approx(10.0)


# ---------------------------------------------------------------------------
# WU2 (H4) -- leg-aware pairing: a partial-TP1 session (1 entry + TP1 + SL,
# 2 backtest legs sharing the same entry) now pairs fully when real orders
# carry RTB-LEG tags / position_id.
# ---------------------------------------------------------------------------

def test_leg_aware_pairing_partial_tp_session_fully_pairs():
    real_fills = [
        _fill(
            "C1e", 1_000_000, "BUY", 50005.0,
            tags=["RTB-LEG:entry"], position_id="P-1",
        ),
        _fill(
            "C1_tp1", 1_030_000, "SELL", 50105.0,
            tags=["RTB-LEG:take_profit_1"], position_id="P-1",
        ),
        _fill(
            "C1_sl", 1_090_000, "SELL", 49895.0,
            tags=["RTB-LEG:stop_loss"], position_id="P-1",
        ),
    ]
    trades = [
        _trade(
            1, "LONG", 1_000_000, 1_030_000, 50000.0, 50100.0,
            exit_reason="take_profit_1", is_partial=True,
        ),
        _trade(
            2, "LONG", 1_000_000, 1_090_000, 50000.0, 49900.0,
            exit_reason="stop_loss", is_partial=True,
        ),
    ]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)

    assert unmatched == []
    assert len(diffs) == 2
    by_trade_id = {d["trade_id"]: d for d in diffs}

    tp1_diff = by_trade_id[1]
    assert tp1_diff["leg"] == "take_profit_1"
    # entry: (50005-50000)/50000*10000 = 1.0 bps (shared entry, same for both legs)
    assert tp1_diff["entry_price_delta_bps"] == pytest.approx(1.0)
    # exit: (50105-50100)/50100*10000
    assert tp1_diff["exit_price_delta_bps"] == pytest.approx(
        (50105.0 - 50100.0) / 50100.0 * 10_000
    )

    sl_diff = by_trade_id[2]
    assert sl_diff["leg"] == "stop_loss"
    assert sl_diff["entry_price_delta_bps"] == pytest.approx(1.0)
    assert sl_diff["exit_price_delta_bps"] == pytest.approx(
        (49895.0 - 49900.0) / 49900.0 * 10_000
    )


# ---------------------------------------------------------------------------
# FIX 2 (ronda-3) -- a trailing-RAISED SL exit carries the STATIC RTB-LEG:stop_loss
# tag (never rewritten on the trailing modify) but the backtest exit_reason is
# "trailing_stop". The leg matcher must treat stop_loss <-> trailing_stop as
# equivalent so this real exit still pairs with its backtest leg (no spurious
# unmatched_real_exit_no_backtest_leg in this FAIL-LOUD tool).
# ---------------------------------------------------------------------------

def test_leg_matches_stop_loss_tag_matches_trailing_stop():
    """The static stop_loss leg tag matches BOTH terminal-SL exit_reasons."""
    assert _leg_matches("stop_loss", "stop_loss") is True
    assert _leg_matches("stop_loss", "trailing_stop") is True


def test_leg_matches_non_sl_legs_are_exact():
    """Every non-SL leg matches its exit_reason exactly (no widening)."""
    assert _leg_matches("take_profit_1", "take_profit_1") is True
    assert _leg_matches("take_profit_2", "take_profit_2") is True
    assert _leg_matches("take_profit_1", "trailing_stop") is False
    # A TP tag must NOT match a stop_loss exit_reason.
    assert _leg_matches("take_profit_2", "stop_loss") is False


def test_leg_aware_pairing_trailing_raised_sl_pairs():
    """End-to-end: a real SL-tagged exit whose backtest leg reports
    exit_reason="trailing_stop" (a trailing-raised SL) now PAIRS — no unmatched."""
    real_fills = [
        _fill(
            "C1e", 1_000_000, "BUY", 50005.0,
            tags=["RTB-LEG:entry"], position_id="P-1",
        ),
        _fill(
            "C1_tp1", 1_030_000, "SELL", 50105.0,
            tags=["RTB-LEG:take_profit_1"], position_id="P-1",
        ),
        _fill(
            # STATIC stop_loss tag even though the SL was trailing-raised.
            "C1_sl", 1_090_000, "SELL", 50205.0,
            tags=["RTB-LEG:stop_loss"], position_id="P-1",
        ),
    ]
    trades = [
        _trade(
            1, "LONG", 1_000_000, 1_030_000, 50000.0, 50100.0,
            exit_reason="take_profit_1", is_partial=True,
        ),
        _trade(
            # Backtest labels the trailing-raised SL "trailing_stop".
            2, "LONG", 1_000_000, 1_090_000, 50000.0, 50200.0,
            exit_reason="trailing_stop", is_partial=True,
        ),
    ]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)

    assert unmatched == []
    assert len(diffs) == 2
    by_trade_id = {d["trade_id"]: d for d in diffs}
    # The trailing-SL leg paired against the stop_loss-tagged real order.
    assert by_trade_id[2]["leg"] == "stop_loss"


# ---------------------------------------------------------------------------
# WU2 (H4) -- the SAME partial-TP session structure, but WITHOUT leg tags /
# position_id on the real fill rows, must still fall back to the legacy
# strict path and report the explicit `partial_tp_session_unsupported`
# diagnostic (never a confusing pairing cascade).
# ---------------------------------------------------------------------------

def test_leg_aware_pairing_falls_back_when_tags_absent():
    real_fills = [
        _fill("C1e", 1_000_000, "BUY", 50005.0),          # no tags, no position_id
        _fill("C1_tp1", 1_030_000, "SELL", 50105.0),
        _fill("C1_sl", 1_090_000, "SELL", 49895.0),
    ]
    trades = [
        _trade(
            1, "LONG", 1_000_000, 1_030_000, 50000.0, 50100.0,
            exit_reason="take_profit_1", is_partial=True,
        ),
        _trade(
            2, "LONG", 1_000_000, 1_090_000, 50000.0, 49900.0,
            exit_reason="stop_loss", is_partial=True,
        ),
    ]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)

    assert diffs == []
    assert len(unmatched) == 1
    assert unmatched[0]["reason"] == "partial_tp_session_unsupported"


# ---------------------------------------------------------------------------
# R2-002 / R2-003 -- a partial-TP position has ONE physical entry fill but N
# exit legs. The entry-side fields (entry_adverse_bps, entry_latency_ms,
# entry_commission_delta) must be emitted on only the FIRST matched leg, else
# summarize()'s pooled/entry-only percentiles over-count the entry N times,
# and remainder legs raise a spurious commission alarm (backtest attributes
# the FULL entry fee to the first-closed leg and 0 to the remainder leg).
# ---------------------------------------------------------------------------

def test_partial_tp_entry_fields_emitted_once_not_per_leg():
    real_fills = [
        _fill(
            "C1e", 1_000_000, "BUY", 50005.0, commission=0.5,
            tags=["RTB-LEG:entry"], position_id="P-1",
        ),
        _fill(
            "C1_tp1", 1_030_000, "SELL", 50105.0,
            tags=["RTB-LEG:take_profit_1"], position_id="P-1",
        ),
        _fill(
            "C1_sl", 1_090_000, "SELL", 49895.0,
            tags=["RTB-LEG:stop_loss"], position_id="P-1",
        ),
    ]
    trades = [
        # Backtest conserves the entry fee: full fee on the first-closed leg
        # (TP1), 0.0 on the remainder leg (SL) -- see yaml_signal_strategy.py
        # ~2929-2943.
        _trade(
            1, "LONG", 1_000_000, 1_030_000, 50000.0, 50100.0,
            entry_fee=0.5, exit_reason="take_profit_1", is_partial=True,
        ),
        _trade(
            2, "LONG", 1_000_000, 1_090_000, 50000.0, 49900.0,
            entry_fee=0.0, exit_reason="stop_loss", is_partial=True,
        ),
    ]

    diffs, unmatched = pair_and_diff(real_fills, trades, tolerance_ms=1000)

    assert unmatched == []
    assert len(diffs) == 2
    by_trade_id = {d["trade_id"]: d for d in diffs}

    tp1_diff = by_trade_id[1]  # first-closed leg -- carries the entry fields
    assert tp1_diff["entry_adverse_bps"] is not None
    assert tp1_diff["entry_latency_ms"] is not None
    # real entry commission (0.5) == backtest's full entry_fee (0.5) -> ~0 delta.
    assert tp1_diff["entry_commission_delta"] == pytest.approx(0.0)

    sl_diff = by_trade_id[2]  # remainder leg -- entry fields must be None
    assert sl_diff["entry_adverse_bps"] is None
    assert sl_diff["entry_latency_ms"] is None
    assert sl_diff["entry_commission_delta"] is None
    # exit-side fields stay per-leg (never None here -- each exit is a
    # distinct physical fill).
    assert sl_diff["exit_adverse_bps"] is not None
    assert sl_diff["exit_commission_delta"] is not None

    summary = summarize(diffs, unmatched_count=0)
    # The single physical entry fill must be counted exactly ONCE in the
    # entry-only and pooled percentile inputs (not once per exit leg).
    entry_samples = [d["entry_adverse_bps"] for d in diffs if d["entry_adverse_bps"] is not None]
    assert len(entry_samples) == 1
    assert summary["entry_adverse_slippage_bps_median"] == pytest.approx(entry_samples[0])
    # exit-only percentiles are unaffected (2 exit legs -> 2 exit samples).
    exit_samples = [d["exit_adverse_bps"] for d in diffs]
    assert len(exit_samples) == 2
