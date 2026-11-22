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
from backend_nautilus.indicators.depth import stacking_actor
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


_REGROUPING_VIEW = [
    stacking_actor.StackingEvent(1000.0, "bid", 1.0, 1, True),
    stacking_actor.StackingEvent(1001.0, "bid", 1e16, 2, True),
    stacking_actor.StackingEvent(1000.0, "bid", 1.0, 2, False),
    stacking_actor.StackingEvent(1000.0, "ask", 2.0, 2, True),
    stacking_actor.StackingEvent(1100.0, "ask", 4.0, 1, True),
]


def test_publish_recomputes_price_flags_when_mark_changes():
    registry = RegistryAdapter()
    actor = StackingActor(registry=registry)
    flags = ("stacking_near_price", "sat_on_bid", "sat_on_offer")
    # 1000: all bids and the 2.0 ask are within 50; 1500: nothing within 200.
    for mark, expected in ((1000.0, True), (1500.0, False), (1000.0, True)):
        actor._publish(_REGROUPING_VIEW, mark)
        assert [registry.get(key) for key in flags] == [expected] * 3, mark


@pytest.mark.parametrize("publish_refreshing", [False, True])
def test_publish_preserves_baseline_values_at_boundaries(publish_refreshing, caplog):
    registry = RegistryAdapter()
    actor = StackingActor(registry=registry, publish_unavailable_refreshing=publish_refreshing)
    for key in _UNRECOVERABLE_KEYS:
        registry.set(key, "other producer")
    # A side other than bid/ask counts in zones and significance, not in side totals.
    view = [*_REGROUPING_VIEW, stacking_actor.StackingEvent(1200.0, "unknown", 9.0, 2, True)]
    expected = {
        "stacking_bid_volume_5m": sum([1.0, 1e16, 1.0]),
        "stacking_ask_volume_5m": 6.0,
        "stacking_bid_count_5m": 3,
        "stacking_ask_count_5m": 2,
        "stacking_dominant": "BID",
        "stacking_significant_last": {"price": 1200.0, "side": "unknown", "qty": 9.0, "timestamp": 2},
        "stacking_zones": [
            {"price": 1200, "bid_qty": 0.0, "ask_qty": 9.0},
            {"price": 1100, "bid_qty": 0.0, "ask_qty": 4.0},
            {"price": 1000, "bid_qty": 1e16, "ask_qty": 2.0},
        ],
        "stacking_direction_signal": "BULLISH",
    }
    # Inclusive 50 sat-on and 200 near-price distances; nonpositive mark means no data.
    marks = (
        (950.0, (True, True, True)),
        (949.9999999999999, (True, False, False)),
        (1250.0, (True, False, False)),
        (1400.0, (True, False, False)),
        (1400.0000000000002, (False, False, False)),
        (0.0, (False, False, False)),
        (-1.0, (False, False, False)),
        (950.0, (True, True, True)),
    )
    with caplog.at_level(logging.WARNING, logger=stacking_actor.__name__):
        for mark, flags in marks:
            actor._publish(view, mark)
            assert {key: registry.get(key) for key in _RECOVERABLE_KEYS} == {
                **expected,
                "stacking_near_price": flags[0],
                "sat_on_bid": flags[1],
                "sat_on_offer": flags[2],
            }, mark
            assert [registry.get(key) for key in _UNRECOVERABLE_KEYS] == [
                None if publish_refreshing else "other producer"
            ] * 3
    warnings = [r.message for r in caplog.records if r.name == stacking_actor.__name__]
    assert warnings == (
        ([stacking_actor._COVERAGE_WARNING] if publish_refreshing else [])
        + [stacking_actor._NO_MARK_PRICE_WARNING]
    )


def test_publish_buckets_repeated_prices_once_without_combining_zone_additions(monkeypatch):
    registry = RegistryAdapter()
    actor = StackingActor(registry=registry)
    bucket = stacking_actor._bucket
    calls = []

    def track_bucket(price):
        calls.append(price)
        return bucket(price)

    monkeypatch.setattr(stacking_actor, "_bucket", track_bucket)
    # Event-order addition in the 1000 zone gives 1 + 1e16 + 1 == 1e16;
    # subtotalling by price first would give (1 + 1) + 1e16 == 1e16 + 2.
    actor._publish(_REGROUPING_VIEW, 1000.0)
    key, upper = bucket(1000.0), bucket(1100.0)
    assert registry.get("stacking_zones") == [
        {"price": upper, "bid_qty": 0.0, "ask_qty": 4.0},
        {"price": key, "bid_qty": 1e16, "ask_qty": 2.0},
    ]
    assert registry.get("stacking_bid_volume_5m") == sum([1.0, 1e16, 1.0])
    assert registry.get("stacking_ask_volume_5m") == 6.0
    assert registry.get("stacking_bid_count_5m") == 3
    assert registry.get("stacking_ask_count_5m") == 2
    assert registry.get("stacking_significant_last") == {
        "side": "ask", "price": 1000.0, "qty": 2.0, "timestamp": 2,
    }
    assert calls == [1000.0, 1001.0, 1100.0]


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
