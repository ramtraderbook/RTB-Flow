"""LayeringActor determinism test — Phase 5.4 (mirrors `test_stacking_determinism.py`
shape, T2.4 precedent).

Runs the full `LayeringActor` pipeline (static detection + `_block_history` +
the 2-minute dynamic-layering window) over a FIXED, hand-built sequence of
`RawL2Snapshot` instances twice (and a third time for the parity test) and
asserts the full sequence of published layering snapshots — all 11 keys — is
byte-identical between runs. The sequence is constructed (not loaded from a
real parquet day) so this test stays fast and deterministic while still
exercising every branch the pilot cares about:

  - static bid layering (BULLISH-only signal)
  - dynamic layering activation once 4 same-side blocks land within the
    120s window (3 qualifying "moves" -> DRIVING_UP -> BULLISH)
  - the degrade contract: `gap=True`/`no_data=True` snapshots MUST NOT
    compute static layering from a suspect book (fed empty), while dynamic
    state (already-trusted history) keeps evaluating normally
  - static ask layering (symmetric code path — same `_detect_static_layering`
    function, opposite sort direction)

Same fidelity contract as `test_stacking_determinism.py`: same code + same
data + no wall-clock => same output, every time (CLAUDE.md "El backtester
debe ser DETERMINÍSTICO").
"""
from __future__ import annotations

import pytest

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.indicators.depth.layering_actor import LayeringActor
from backend_nautilus.registry.adapter import RegistryAdapter

_ALL_KEYS = (
    "layering_static_bid", "layering_static_ask",
    "layering_static_bid_levels", "layering_static_ask_levels",
    "layering_static_bid_qty", "layering_static_ask_qty",
    "layering_dynamic_active", "layering_dynamic_side",
    "layering_dynamic_direction", "layering_dynamic_moves",
    "layering_signal",
)

# Sim-time base — anchored to the real raw-L2 data validity window (spec
# Non-Goals: "raw L2 data exists only from 2026-07-09 forward"), same
# honesty convention as test_raw_l2_translation.py's `_BASE_MS`, even though
# this fixture is hand-built (not read from the real parquet day).
_BASE_MS = 1_783_611_141_205  # 2026-07-09 (data/btcusdt/depth_l2_raw/*)

_BG_BID_PRICES = [65000.0, 65001.0, 65002.0, 65003.0, 65004.0, 65005.0]
_BG_ASK_PRICES = [75000.0, 75001.0, 75002.0, 75003.0, 75004.0, 75005.0]
_BG_QTY = 0.01


def _book(spike_prices: list[float], spike_qty: float, bg_prices: list[float]) -> dict[float, float]:
    book = {p: spike_qty for p in spike_prices}
    for p in bg_prices:
        book[p] = _BG_QTY
    return book


def _snapshot(instrument, offset_s: float, bid_book: dict, ask_book: dict, *, gap: bool = False, no_data: bool = False) -> RawL2Snapshot:
    ts_ns = int(_BASE_MS + offset_s * 1000) * 1_000_000
    return RawL2Snapshot(
        instrument_id=instrument.id,
        bid_prices=list(bid_book.keys()),
        bid_qtys=list(bid_book.values()),
        ask_prices=list(ask_book.keys()),
        ask_qtys=list(ask_book.values()),
        gap=gap,
        no_data=no_data,
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _build_fixed_sequence() -> list[RawL2Snapshot]:
    """Hand-built, fully deterministic sequence — see module docstring for
    the branch coverage this is designed to exercise."""
    instrument = make_instrument()
    empty = {}

    # 4 static-bid-layering events, each moving the block center >$100
    # (> the legacy $50 threshold) while keeping total qty within the 30%
    # tolerance band of the previous block -> qualifies as a "move" each
    # time. The 4th event is the one that crosses DYNAMIC_MIN_MOVES=3.
    block1_bid = _book([69998.0, 69999.0, 70000.0], 1.0, _BG_BID_PRICES)   # total 3.0, center 69999
    block2_bid = _book([70100.0, 70101.0, 70102.0], 1.05, _BG_BID_PRICES)  # total 3.15, center 70101
    block3_bid = _book([70200.0, 70201.0, 70202.0], 1.0, _BG_BID_PRICES)   # total 3.0, center 70201
    block4_bid = _book([70300.0, 70301.0, 70302.0], 1.0, _BG_BID_PRICES)   # total 3.0, center 70301

    # Symmetric ask-side static layering event (same _detect_static_layering
    # code path, opposite sort direction) — proves (b) symmetric bid/ask.
    # Spike prices must stay disjoint from `_BG_ASK_PRICES` (75000-75005):
    # a colliding price would let the background overwrite the spike qty.
    ask_static = _book([74997.0, 74998.0, 74999.0], 1.0, _BG_ASK_PRICES)

    return [
        _snapshot(instrument, 0, block1_bid, empty),
        _snapshot(instrument, 10, empty, empty),                    # neutral
        _snapshot(instrument, 20, block2_bid, empty),
        _snapshot(instrument, 30, empty, empty),                    # neutral
        _snapshot(instrument, 40, block3_bid, empty),
        _snapshot(instrument, 50, empty, empty),                    # neutral
        _snapshot(instrument, 60, block4_bid, empty),               # crosses DYNAMIC_MIN_MOVES -> dynamic active
        _snapshot(instrument, 70, block4_bid, empty, gap=True),     # degrade: suspect book, never computed
        _snapshot(instrument, 80, block4_bid, empty, no_data=True),  # degrade: no seed, never computed
        _snapshot(instrument, 90, empty, ask_static),               # symmetric ask static layering
    ]


def _run_pipeline_and_capture_publish_sequence(snapshots: list[RawL2Snapshot]) -> list[dict]:
    """Capture the registry ONLY on rows where the actor actually publishes
    (G4b precedent — watches the actor's own `_last_publish_s` state, same
    producer-check idiom as `test_stacking_determinism.py`)."""
    registry = RegistryAdapter()
    actor = LayeringActor(registry=registry)

    prev_last_publish_s = actor._last_publish_s
    sequence: list[dict] = []
    for snapshot in snapshots:
        actor.on_data(snapshot)

        if actor._last_publish_s == prev_last_publish_s:
            continue  # throttle-skipped OR the actor silently failed to publish
        prev_last_publish_s = actor._last_publish_s

        sequence.append({key: registry.get(key) for key in _ALL_KEYS})
    return sequence


def test_layering_snapshot_sequence_is_bit_identical_across_two_runs():
    snapshots = _build_fixed_sequence()

    run_1 = _run_pipeline_and_capture_publish_sequence(snapshots)
    run_2 = _run_pipeline_and_capture_publish_sequence(snapshots)

    assert len(run_1) == len(snapshots), "every snapshot in this fixture is spaced >0.5s apart, all must publish"
    assert len(run_1) == len(run_2)

    for i, (snap_1, snap_2) in enumerate(zip(run_1, run_2)):
        assert snap_1 == snap_2, f"published snapshot #{i} diverged between run 1 and run 2: {snap_1} != {snap_2}"


def test_layering_snapshot_sequence_is_bit_identical_across_three_runs():
    """A third independent run, per this WU's "determinism x3" requirement
    (design testing strategy)."""
    snapshots = _build_fixed_sequence()

    run_1 = _run_pipeline_and_capture_publish_sequence(snapshots)
    run_2 = _run_pipeline_and_capture_publish_sequence(snapshots)
    run_3 = _run_pipeline_and_capture_publish_sequence(snapshots)

    assert len(run_1) == len(run_2) == len(run_3)
    for i, (snap_1, snap_2, snap_3) in enumerate(zip(run_1, run_2, run_3)):
        assert snap_1 == snap_2 == snap_3, (
            f"published snapshot #{i} diverged across the 3 runs: {snap_1} / {snap_2} / {snap_3}"
        )


def test_static_bid_layering_detected_and_signals_bullish():
    snapshots = _build_fixed_sequence()
    sequence = _run_pipeline_and_capture_publish_sequence(snapshots)

    first = sequence[0]
    assert first["layering_static_bid"] is True
    assert first["layering_static_ask"] is False
    assert first["layering_static_bid_levels"] == [70000.0, 69999.0, 69998.0]
    assert first["layering_static_bid_qty"] == pytest.approx(3.0)
    assert first["layering_dynamic_active"] is False
    assert first["layering_signal"] == "BULLISH"


def test_dynamic_layering_activates_on_fourth_block_and_signals_bullish():
    snapshots = _build_fixed_sequence()
    sequence = _run_pipeline_and_capture_publish_sequence(snapshots)

    # 4th publish event corresponds to offset_s=60 (block4) — 0-indexed row 6.
    fourth_block_snap = sequence[6]
    assert fourth_block_snap["layering_dynamic_active"] is True
    assert fourth_block_snap["layering_dynamic_side"] == "bid"
    assert fourth_block_snap["layering_dynamic_direction"] == "DRIVING_UP"
    assert fourth_block_snap["layering_dynamic_moves"] == 3
    assert fourth_block_snap["layering_signal"] == "BULLISH"


def test_gap_and_no_data_snapshots_never_compute_static_layering():
    """Degrade contract (design D1/spec): a suspect (`gap=True`) or seedless
    (`no_data=True`) snapshot MUST NOT report static layering from its own
    (suspect) book contents, even though the underlying `bid_book` passed to
    `_snapshot` in this fixture is identical to block4's -- a bug that
    accidentally computed on the suspect book would still show
    `layering_static_bid=True` here, which this test would catch."""
    snapshots = _build_fixed_sequence()
    sequence = _run_pipeline_and_capture_publish_sequence(snapshots)

    gap_snap = sequence[7]    # offset_s=70, gap=True
    no_data_snap = sequence[8]  # offset_s=80, no_data=True

    for snap in (gap_snap, no_data_snap):
        assert snap["layering_static_bid"] is False
        assert snap["layering_static_ask"] is False
        assert snap["layering_static_bid_levels"] == []
        assert snap["layering_static_bid_qty"] == 0.0
        # Dynamic state persists from the already-trusted history (not reset
        # by a suspect/seedless snapshot) -- both fall within the 120s window
        # of block4 (offset_s=60).
        assert snap["layering_dynamic_active"] is True
        assert snap["layering_signal"] == "BULLISH"


def test_symmetric_ask_static_layering_detected():
    snapshots = _build_fixed_sequence()
    sequence = _run_pipeline_and_capture_publish_sequence(snapshots)

    last = sequence[-1]  # offset_s=90, ask-side static layering
    assert last["layering_static_ask"] is True
    assert last["layering_static_ask_levels"] == [74997.0, 74998.0, 74999.0]
    assert last["layering_static_ask_qty"] == pytest.approx(3.0)
