"""Binance USD-M futures raw-L2 continuity across every replay lane function.

Official futures local-book procedure: drop events already folded into the
seeding snapshot (``u <= lastUpdateId``); afterwards each event must satisfy
``pu == previous u``. ``U == previous u + 1`` is the Spot rule: on futures ``U``
may jump, and real recorder data (2026-11-18) does so on ~99.8% of diffs.
"""
from __future__ import annotations

from backend_nautilus.backtest import l2_runner
from backend_nautilus.backtest.l2_manifest import iter_continuous_bound_cycles
from backend_nautilus.backtest.l2_replay import L2Segment, index_segments, translate_l2_rows
from backend_nautilus.data.catalog_helpers import BoundBarAccumulator


def _cp(ts, last_u, bid=100.0):
    return {"kind": "checkpoint", "timestamp": ts, "last_u": last_u,
            "bids": [[bid, 1.0]], "asks": [[bid + 1, 1.0]], "source_order": 0, "row_order": ts}


def _diff(ts, U, u, pu, bid=100.0, qty=2.0):
    return {"kind": "diff", "timestamp": ts, "U": U, "u": u, "pu": pu,
            "bids": [[bid, qty]], "asks": [], "source_order": 1, "row_order": ts}


# Recorder pattern: checkpoint with last_u=10, two diffs already folded into it
# (u <= 10, recorded at the same millisecond), then continuous futures diffs
# whose U jumps past previous u + 1 while pu chains exactly.
FUTURES_ROWS = [
    _cp(100, 10),
    _diff(100, 8, 9, 7),
    _diff(100, 10, 10, 9),
    _diff(110, 15, 20, 10, qty=3.0),
    _diff(120, 25, 30, 20, qty=4.0),
]
GAP_ROWS = FUTURES_ROWS + [_diff(130, 41, 45, 35, qty=5.0), _diff(140, 46, 50, 45, qty=6.0)]


def _cycles(rows):
    bars = BoundBarAccumulator(start_ms=0, end_ms=1_000_000, timeframes=("5m",))
    return [[event["kind"] for event in cycle] for cycle in iter_continuous_bound_cycles(rows, [], accumulator=bars)]


def test_bound_cycles_drop_folded_events_and_accept_futures_u_jumps():
    assert _cycles(FUTURES_ROWS) == [["checkpoint"], ["diff"], ["diff"]]


def test_bound_cycles_still_clear_on_pu_discontinuity():
    assert _cycles(GAP_ROWS) == [["checkpoint"], ["diff"], ["diff"], ["clear"]]


def test_translate_keeps_book_across_futures_u_jumps():
    events = list(translate_l2_rows(FUTURES_ROWS))
    actions = [event.action for event in events]
    assert actions.count("CLEAR") == 1  # only the checkpoint seed
    assert [(e.action, e.price, e.quantity) for e in events if e.action != "CLEAR"][-2:] == [
        ("UPDATE", 100.0, 3.0), ("UPDATE", 100.0, 4.0)]


def test_translate_still_clears_on_pu_discontinuity():
    events = list(translate_l2_rows(GAP_ROWS))
    assert [event.action for event in events].count("CLEAR") == 2
    assert all(event.quantity != 6.0 for event in events)  # suppressed until a reseed


def test_index_segments_span_futures_diffs():
    assert list(index_segments(FUTURES_ROWS, warmup_ms=0, safety_margin_ms=0)) == [L2Segment(100, 120, True)]


def test_runner_continuity_counts_only_real_gaps(monkeypatch):
    monkeypatch.setattr(l2_runner, "iter_manifest_rows", lambda manifest: iter(FUTURES_ROWS))
    assert l2_runner._continuity(object()) == {"gaps": 0, "reseeds": 0}
    monkeypatch.setattr(l2_runner, "iter_manifest_rows", lambda manifest: iter(GAP_ROWS))
    assert l2_runner._continuity(object()) == {"gaps": 1, "reseeds": 0}


def test_index_segments_do_not_split_at_healthy_periodic_checkpoints():
    """Recorder writes a checkpoint every ~5 s; a healthy stream must stay one segment."""
    # Checkpoint at 125 folds the diff recorded in the same millisecond (u=35).
    rows = FUTURES_ROWS + [_cp(125, 35), _diff(125, 31, 35, 30), _diff(130, 36, 40, 35)]
    assert list(index_segments(rows, warmup_ms=0, safety_margin_ms=0)) == [L2Segment(100, 130, True)]
    gap = rows + [_diff(140, 46, 50, 44), _cp(150, 60), _diff(160, 61, 65, 60)]
    assert list(index_segments(gap, warmup_ms=0, safety_margin_ms=0)) == [
        L2Segment(100, 130, True), L2Segment(150, 160, True)]
