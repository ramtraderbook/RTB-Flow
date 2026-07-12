"""Unit tests for StackingActor — single-stream stacking screening actor (PR2, T2.2).

Covers spec "Stacking Detector Port (PR2)": feeding two consecutive
`BucketedDepthSnapshot` through `on_data()` (first seeds the
`BucketDeltaTracker` baseline, second emits deltas) publishes the 11
recoverable keys with real values, the 3 `refreshing_*` keys as `None`, and
fires the coverage warning exactly once across a multi-snapshot run.
"""
from __future__ import annotations

import logging
import re

import pytest

from backend_nautilus.data.depth_data import BucketedDepthSnapshot
from backend_nautilus.indicators.depth.stacking_actor import (
    DEPTH_INDICATOR_THROTTLE_S,
    StackingActor,
)
from backend_nautilus.registry.adapter import RegistryAdapter
from nautilus_trader.model.identifiers import InstrumentId

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

_RECOVERABLE_KEYS = (
    "stacking_bid_volume_5m",
    "stacking_ask_volume_5m",
    "stacking_bid_count_5m",
    "stacking_ask_count_5m",
    "stacking_dominant",
    "stacking_significant_last",
    "stacking_near_price",
    "stacking_zones",
    "stacking_direction_signal",
    "sat_on_bid",
    "sat_on_offer",
)
_UNRECOVERABLE_KEYS = ("refreshing_levels", "refreshing_active", "refreshing_side")


def _snapshot(
    ts_ms: int,
    bid_prices: list[float],
    bid_qtys: list[float],
    ask_prices: list[float],
    ask_qtys: list[float],
    mark_price: float,
) -> BucketedDepthSnapshot:
    ts_ns = ts_ms * 1_000_000
    return BucketedDepthSnapshot(
        instrument_id=INSTRUMENT_ID,
        bid_prices=bid_prices,
        bid_qtys=bid_qtys,
        ask_prices=ask_prices,
        ask_qtys=ask_qtys,
        mark_price=mark_price,
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _snap_a(ts_ms: int) -> BucketedDepthSnapshot:
    return _snapshot(
        ts_ms,
        bid_prices=[70200.0, 70100.0, 70000.0],
        bid_qtys=[1.0, 1.0, 1.0],
        ask_prices=[70300.0, 70400.0, 70500.0],
        ask_qtys=[1.0, 1.0, 1.0],
        mark_price=70250.0,
    )


def _snap_b(ts_ms: int) -> BucketedDepthSnapshot:
    """Grows bid @70200 and ask @70300 -> positive deltas both sides."""
    return _snapshot(
        ts_ms,
        bid_prices=[70200.0, 70100.0, 70000.0],
        bid_qtys=[3.0, 1.0, 1.0],
        ask_prices=[70300.0, 70400.0, 70500.0],
        ask_qtys=[3.0, 1.0, 1.0],
        mark_price=70250.0,
    )


class TestSignificantLastTieBreak:
    """C3: on a ts_event_ns tie (both events come from the SAME snapshot
    publish), `stacking_significant_last` must resolve to the LAST-appended
    event, matching Legacy `_calculate_indicators`
    (backend/indicators/depth/stacking.py, `reversed(list(self._events))`,
    first match = most-recently-appended). `BucketDeltaTracker._diff_side`
    appends bid deltas before ask deltas (see bucket_delta_tracker.py), so a
    snapshot with one significant delta on EACH side always ties on
    ts_event_ns with the bid event appended first and the ask event
    appended last.
    """

    def test_ask_event_wins_tie_when_appended_last(self):
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)

        base_ts = 1_768_000_000_000
        # Seed baseline — single bucket per side, below any significance floor.
        actor.on_data(
            _snapshot(
                base_ts,
                bid_prices=[70000.0], bid_qtys=[1.0],
                ask_prices=[70300.0], ask_qtys=[1.0],
                mark_price=70250.0,
            )
        )

        # Second snapshot: bid delta=0.6, ask delta=0.7 — both >= SIG_FLOOR_BTC
        # (0.5) via the len(side_deltas)<MIN_POPULATION fallback (1 delta per
        # side), so BOTH are significant and share the same ts_event_ns.
        # Insertion order (BucketDeltaTracker.update: bid side, then ask
        # side) makes the ask event the LAST-appended.
        throttle_ms = int(DEPTH_INDICATOR_THROTTLE_S * 1000) + 1
        actor.on_data(
            _snapshot(
                base_ts + throttle_ms,
                bid_prices=[70000.0], bid_qtys=[1.6],
                ask_prices=[70300.0], ask_qtys=[1.7],
                mark_price=70250.0,
            )
        )

        last = registry.get("stacking_significant_last")
        assert last is not None
        assert last["side"] == "ask", (
            f"Expected the LAST-appended (ask) event to win the ts tie, got "
            f"side={last['side']!r} — this is the C3 first-vs-last max() bug "
            f"if it fails."
        )
        assert last["price"] == 70300.0
        assert last["qty"] == pytest.approx(0.7)


class TestSeedThenDeltaPublishesElevenKeys:
    def test_recoverable_keys_present_after_two_snapshots(self):
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)

        base_ts = 1_768_000_000_000
        actor.on_data(_snap_a(base_ts))
        throttle_ms = int(DEPTH_INDICATOR_THROTTLE_S * 1000) + 1
        actor.on_data(_snap_b(base_ts + throttle_ms))

        for key in _RECOVERABLE_KEYS:
            assert registry.get(key) is not None, f"{key} should be non-None"

    def test_bid_and_ask_volume_reflect_positive_deltas(self):
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)

        base_ts = 1_768_000_000_000
        actor.on_data(_snap_a(base_ts))
        throttle_ms = int(DEPTH_INDICATOR_THROTTLE_S * 1000) + 1
        actor.on_data(_snap_b(base_ts + throttle_ms))

        assert registry.get("stacking_bid_volume_5m") == 2.0
        assert registry.get("stacking_ask_volume_5m") == 2.0
        assert registry.get("stacking_bid_count_5m") == 1
        assert registry.get("stacking_ask_count_5m") == 1


class TestThreeUnrecoverableKeysNone:
    def test_unrecoverable_keys_are_none(self):
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)

        actor.on_data(_snap_a(1_768_000_000_000))

        for key in _UNRECOVERABLE_KEYS:
            assert registry.get(key) is None, f"{key} should be None (unrecoverable)"

    def test_coverage_warning_fires_exactly_once_across_multi_snapshot_run(self, caplog):
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)

        with caplog.at_level(
            logging.WARNING, logger="backend_nautilus.indicators.depth.stacking_actor"
        ):
            base_ts = 1_768_000_000_000
            throttle_ms = int(DEPTH_INDICATOR_THROTTLE_S * 1000) + 1
            actor.on_data(_snap_a(base_ts))
            actor.on_data(_snap_b(base_ts + throttle_ms))
            actor.on_data(_snap_a(base_ts + 2 * throttle_ms))

        warnings = [r for r in caplog.records if "unavailable" in r.message]
        assert len(warnings) == 1, f"Expected exactly one coverage warning, got {len(warnings)}"


def _snap_zero_mark_price(ts_ms: int) -> BucketedDepthSnapshot:
    """Reproduces a pre-first-mark-tick snapshot — mark_price=0.0, no-data."""
    return _snapshot(
        ts_ms,
        bid_prices=[70200.0, 70100.0, 70000.0],
        bid_qtys=[3.0, 1.0, 1.0],
        ask_prices=[70300.0, 70400.0, 70500.0],
        ask_qtys=[3.0, 1.0, 1.0],
        mark_price=0.0,
    )


class TestNoMarkPriceIsNoDataNotPhantomZero:
    """G7: mark_price<=0 must never distance-gate near-price/sat_on keys
    against a phantom 0.0 mid — treated as no-data (False), consistent with
    DepthSnapshotActor/ExhaustionActor."""

    def test_zero_mark_price_stacking_near_price_is_false_not_computed_against_zero(self):
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)

        base_ts = 1_768_000_000_000
        actor.on_data(_snap_a(base_ts))
        throttle_ms = int(DEPTH_INDICATOR_THROTTLE_S * 1000) + 1
        actor.on_data(_snap_zero_mark_price(base_ts + throttle_ms))

        assert registry.get("stacking_near_price") is False
        assert registry.get("sat_on_bid") is False
        assert registry.get("sat_on_offer") is False

    def test_zero_mark_price_no_mark_price_warning_fires_exactly_once(self, caplog):
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)

        with caplog.at_level(
            logging.WARNING, logger="backend_nautilus.indicators.depth.stacking_actor"
        ):
            base_ts = 1_768_000_000_000
            throttle_ms = int(DEPTH_INDICATOR_THROTTLE_S * 1000) + 1
            actor.on_data(_snap_a(base_ts))
            actor.on_data(_snap_zero_mark_price(base_ts + throttle_ms))
            actor.on_data(_snap_zero_mark_price(base_ts + 2 * throttle_ms))

        warnings = [r for r in caplog.records if "no-data" in r.message]
        assert len(warnings) == 1, f"Expected exactly one no-mark-price warning, got {len(warnings)}"


class TestSimTimeThrottle:
    def test_second_snapshot_within_throttle_window_does_not_republish(self):
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)

        base_ts = 1_768_000_000_000
        actor.on_data(_snap_a(base_ts))
        registry.set("stacking_bid_volume_5m", "SENTINEL")

        actor.on_data(_snap_b(base_ts + 100))

        assert registry.get("stacking_bid_volume_5m") == "SENTINEL"


class TestNoTradeTickSubscription:
    def test_no_trade_tick_reference_in_stacking_actor_source(self):
        import backend_nautilus.indicators.depth.stacking_actor as mod

        with open(mod.__file__, "r", encoding="utf-8") as f:
            source = f.read()

        assert "TradeTick" not in source


class TestNoWallClock:
    def test_no_wall_clock_calls_in_stacking_actor_source(self):
        import backend_nautilus.indicators.depth.stacking_actor as mod

        with open(mod.__file__, "r", encoding="utf-8") as f:
            source = f.read()

        assert not re.search(r"time\.monotonic|time\.time\(\)|datetime\.now", source)
