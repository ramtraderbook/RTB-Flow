"""Unit tests for DepthSnapshotActor — single-stream DOM aggregate actor (PR2, Task 4.1).

Covers spec "Single-Stream DOM Actor" + "DOM Registry Publication — 8
Recoverable Keys, 3 None-with-Warning": feeding `BucketedDepthSnapshot`
through `on_data()` publishes the 8 recoverable keys with real values, the 3
unrecoverable keys as `None`, and fires the coverage warning exactly once
across a multi-snapshot run. Also covers the mid-bucket overlap case
(bid_price_0 == ask_price_0), sim-time throttle (no wall-clock), and a
strategy-YAML-style read of `dom_imbalance_pct`/`dom_pressure`.
"""
from __future__ import annotations

import logging
import re

import pytest

from backend_nautilus.data.depth_data import BucketedDepthSnapshot
from backend_nautilus.indicators.depth.depth_actor import (
    DEPTH_INDICATOR_THROTTLE_S,
    DepthSnapshotActor,
)
from backend_nautilus.registry.adapter import RegistryAdapter
from nautilus_trader.model.identifiers import InstrumentId

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

_RECOVERABLE_KEYS = (
    "dom_levels",
    "dom_bid_total",
    "dom_ask_total",
    "dom_ratio",
    "dom_imbalance_pct",
    "dom_pressure",
    "dom_mid_price",
    "dom_best_ask",
)
_UNRECOVERABLE_KEYS = ("dom_best_bid", "dom_spread", "dom_spread_ticks")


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


def _realistic_snapshot(ts_ms: int, mid_overlap: bool = False) -> BucketedDepthSnapshot:
    """Real-shape bucketed fixture: $100 gaps, descending bids, ascending asks.

    mid_overlap=True reproduces the confirmed real-data case (finding Engram
    #2300) where bid_price_0 == ask_price_0 — both sides share the same mid
    bucket.
    """
    if mid_overlap:
        bid_prices = [70200.0, 70100.0, 70000.0, 69900.0, 69800.0]
        ask_prices = [70200.0, 70300.0, 70400.0, 70500.0, 70600.0]
    else:
        bid_prices = [70200.0, 70100.0, 70000.0, 69900.0, 69800.0]
        ask_prices = [70300.0, 70400.0, 70500.0, 70600.0, 70700.0]
    bid_qtys = [1.0, 1.1, 1.2, 1.3, 1.4]
    ask_qtys = [2.0, 2.1, 2.2, 2.3, 2.4]
    return _snapshot(ts_ms, bid_prices, bid_qtys, ask_prices, ask_qtys, mark_price=70250.0)


class TestEightRecoverableKeysPublished:
    def test_recoverable_keys_present_and_non_none_after_one_snapshot(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        actor.on_data(_realistic_snapshot(1_768_000_000_000))

        for key in _RECOVERABLE_KEYS:
            assert registry.get(key) is not None, f"{key} should be non-None"

    def test_dom_mid_price_equals_mark_price_not_bucket_floor(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        snap = _realistic_snapshot(1_768_000_000_000)
        actor.on_data(snap)

        assert registry.get("dom_mid_price") == pytest.approx(snap.mark_price)

    def test_dom_best_ask_is_nearest_ask_bucket_price_and_qty(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        actor.on_data(_realistic_snapshot(1_768_000_000_000))

        best_ask = registry.get("dom_best_ask")
        assert best_ask == {"price": 70300.0, "qty": pytest.approx(2.0)}

    def test_dom_bid_ask_totals_and_ratio(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        actor.on_data(_realistic_snapshot(1_768_000_000_000))

        bid_total = registry.get("dom_bid_total")
        ask_total = registry.get("dom_ask_total")
        assert bid_total == pytest.approx(1.0 + 1.1 + 1.2 + 1.3 + 1.4)
        assert ask_total == pytest.approx(2.0 + 2.1 + 2.2 + 2.3 + 2.4)
        assert registry.get("dom_ratio") == pytest.approx(bid_total / ask_total)


class TestMidBucketOverlap:
    """Real-data case: bid_price_0 == ask_price_0 (finding Engram #2300)."""

    def test_overlapping_mid_bucket_merges_bid_and_ask_qty_in_same_level(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        actor.on_data(_realistic_snapshot(1_768_000_000_000, mid_overlap=True))

        levels = registry.get("dom_levels")
        mid_level = next(lvl for lvl in levels if lvl["price"] == 70200.0)
        assert mid_level["bid_qty"] == pytest.approx(1.0)
        assert mid_level["ask_qty"] == pytest.approx(2.0)

    def test_overlapping_mid_bucket_does_not_crash_or_corrupt_totals(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        actor.on_data(_realistic_snapshot(1_768_000_000_000, mid_overlap=True))

        assert registry.get("dom_bid_total") == pytest.approx(1.0 + 1.1 + 1.2 + 1.3 + 1.4)
        assert registry.get("dom_ask_total") == pytest.approx(2.0 + 2.1 + 2.2 + 2.3 + 2.4)

    def test_overlapping_mid_bucket_best_ask_price_equals_best_bid_bucket(self):
        """dom_best_ask.price collapses to the same mid bucket a raw best-bid
        would occupy — documented asymmetry (design D2), not a bug."""
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        actor.on_data(_realistic_snapshot(1_768_000_000_000, mid_overlap=True))

        assert registry.get("dom_best_ask")["price"] == 70200.0


class TestThreeUnrecoverableKeysNone:
    def test_unrecoverable_keys_are_none(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        actor.on_data(_realistic_snapshot(1_768_000_000_000))

        for key in _UNRECOVERABLE_KEYS:
            assert registry.get(key) is None, f"{key} should be None (unrecoverable)"

    def test_coverage_warning_fires_exactly_once_across_multi_snapshot_run(self, caplog):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        with caplog.at_level(logging.WARNING, logger="backend_nautilus.indicators.depth.depth_actor"):
            base_ts = 1_768_000_000_000
            for i in range(5):
                actor.on_data(_realistic_snapshot(base_ts + i * 1000))

        warnings = [r for r in caplog.records if "unavailable from" in r.message]
        assert len(warnings) == 1, f"Expected exactly one coverage warning, got {len(warnings)}"


class TestEmptyAskBookDoesNotFabricateBestAsk:
    """B2: an empty-asks snapshot must publish `dom_best_ask=None`, never a
    phantom `{price: 0.0, qty: 0.0}` bucket-floor value (design D2's
    None-key + one-time-warning idiom, extended to this degenerate case)."""

    def test_empty_asks_publishes_dom_best_ask_as_none(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        snap = _snapshot(
            1_768_000_000_000,
            bid_prices=[70200.0, 70100.0],
            bid_qtys=[1.0, 1.1],
            ask_prices=[],
            ask_qtys=[],
            mark_price=70250.0,
        )
        actor.on_data(snap)

        assert registry.get("dom_best_ask") is None

    def test_empty_asks_coverage_warning_fires_exactly_once(self, caplog):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        with caplog.at_level(logging.WARNING, logger="backend_nautilus.indicators.depth.depth_actor"):
            base_ts = 1_768_000_000_000
            for i in range(5):
                snap = _snapshot(
                    base_ts + i * 1000,
                    bid_prices=[70200.0, 70100.0],
                    bid_qtys=[1.0, 1.1],
                    ask_prices=[],
                    ask_qtys=[],
                    mark_price=70250.0,
                )
                actor.on_data(snap)

        warnings = [r for r in caplog.records if "dom_best_ask" in r.message and "empty" in r.message]
        assert len(warnings) == 1, f"Expected exactly one empty-ask coverage warning, got {len(warnings)}"

    def test_non_empty_asks_behavior_unchanged(self):
        """Real bucket value still published when asks are non-empty — no
        regression on the recoverable-key path."""
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        actor.on_data(_realistic_snapshot(1_768_000_000_000))

        best_ask = registry.get("dom_best_ask")
        assert best_ask == {"price": 70300.0, "qty": pytest.approx(2.0)}


class TestNoMarkPriceIsNoDataNotPhantomZero:
    """G7: mark_price<=0 (before first mark tick) must publish
    dom_mid_price=None, never a phantom 0.0 mid — consistency with
    ExhaustionActor, which already suppresses via `if not mid_price`."""

    def test_zero_mark_price_publishes_dom_mid_price_as_none(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        snap = _snapshot(
            1_768_000_000_000,
            bid_prices=[70200.0, 70100.0],
            bid_qtys=[1.0, 1.1],
            ask_prices=[70300.0, 70400.0],
            ask_qtys=[2.0, 2.1],
            mark_price=0.0,
        )
        actor.on_data(snap)

        assert registry.get("dom_mid_price") is None

    def test_zero_mark_price_no_mark_price_warning_fires_exactly_once(self, caplog):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        with caplog.at_level(logging.WARNING, logger="backend_nautilus.indicators.depth.depth_actor"):
            base_ts = 1_768_000_000_000
            for i in range(5):
                snap = _snapshot(
                    base_ts + i * 1000,
                    bid_prices=[70200.0, 70100.0],
                    bid_qtys=[1.0, 1.1],
                    ask_prices=[70300.0, 70400.0],
                    ask_qtys=[2.0, 2.1],
                    mark_price=0.0,
                )
                actor.on_data(snap)

        warnings = [r for r in caplog.records if "dom_mid_price unavailable" in r.message]
        assert len(warnings) == 1, f"Expected exactly one no-mark-price warning, got {len(warnings)}"

    def test_positive_mark_price_still_publishes_real_dom_mid_price(self):
        """No regression on the healthy path — mark_price>0 unaffected."""
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        actor.on_data(_realistic_snapshot(1_768_000_000_000))

        assert registry.get("dom_mid_price") == pytest.approx(70250.0)


class TestStrategyYamlStyleRegistryRead:
    def test_dom_imbalance_pct_and_pressure_resolve_without_quarantine(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        actor.on_data(_realistic_snapshot(1_768_000_000_000))

        imbalance = registry.get("dom_imbalance_pct")
        pressure = registry.get("dom_pressure")
        assert isinstance(imbalance, float)
        assert pressure in {"STRONG_BID", "BID", "NEUTRAL", "ASK", "STRONG_ASK"}


class TestSimTimeThrottle:
    def test_second_snapshot_within_throttle_window_does_not_republish(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        base_ts = 1_768_000_000_000
        actor.on_data(_realistic_snapshot(base_ts))
        registry.set("dom_bid_total", "SENTINEL")

        # 100ms later — well under the 500ms throttle window.
        actor.on_data(_realistic_snapshot(base_ts + 100))

        assert registry.get("dom_bid_total") == "SENTINEL"

    def test_snapshot_after_throttle_window_republishes(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        base_ts = 1_768_000_000_000
        actor.on_data(_realistic_snapshot(base_ts))
        registry.set("dom_bid_total", "SENTINEL")

        throttle_ms = int(DEPTH_INDICATOR_THROTTLE_S * 1000) + 1
        actor.on_data(_realistic_snapshot(base_ts + throttle_ms))

        assert registry.get("dom_bid_total") != "SENTINEL"


class TestDuplicatePriceSumsInsteadOfLastWins:
    """C4: `_build_dom_aggregate` must SUM qty for duplicate prices in the
    input arrays, matching the sibling actors' `_build_population`/loop idiom
    (wall_actor.py/stacking_actor.py) — a plain `dict(zip(prices, qtys))`
    would silently drop all but the LAST qty for a repeated price instead of
    aggregating it. Immaterial today (bucketed $100 prices are unique per
    snapshot) but latent — this locks the aggregation contract regardless."""

    def test_duplicate_bid_price_sums_qty_not_last_wins(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        snap = _snapshot(
            1_768_000_000_000,
            bid_prices=[70200.0, 70200.0, 70100.0],
            bid_qtys=[1.0, 2.0, 0.5],
            ask_prices=[70300.0],
            ask_qtys=[2.0],
            mark_price=70250.0,
        )
        actor.on_data(snap)

        levels = registry.get("dom_levels")
        level_70200 = next(lvl for lvl in levels if lvl["price"] == 70200.0)
        assert level_70200["bid_qty"] == pytest.approx(3.0), (
            "duplicate bid price 70200.0 (qtys 1.0 + 2.0) must SUM to 3.0, "
            "not last-wins to 2.0"
        )
        assert registry.get("dom_bid_total") == pytest.approx(1.0 + 2.0 + 0.5)

    def test_duplicate_ask_price_sums_qty_not_last_wins(self):
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        snap = _snapshot(
            1_768_000_000_000,
            bid_prices=[70200.0],
            bid_qtys=[1.0],
            ask_prices=[70300.0, 70300.0, 70400.0],
            ask_qtys=[2.0, 1.5, 1.0],
            mark_price=70250.0,
        )
        actor.on_data(snap)

        levels = registry.get("dom_levels")
        level_70300 = next(lvl for lvl in levels if lvl["price"] == 70300.0)
        assert level_70300["ask_qty"] == pytest.approx(3.5), (
            "duplicate ask price 70300.0 (qtys 2.0 + 1.5) must SUM to 3.5, "
            "not last-wins to 1.5"
        )
        assert registry.get("dom_ask_total") == pytest.approx(2.0 + 1.5 + 1.0)
        # dom_best_ask qty must reflect the SUMMED qty at the best ask price.
        assert registry.get("dom_best_ask") == {"price": 70300.0, "qty": pytest.approx(3.5)}


class TestNoWallClock:
    def test_no_wall_clock_calls_in_depth_actor_source(self):
        import backend_nautilus.indicators.depth.depth_actor as mod

        with open(mod.__file__, "r", encoding="utf-8") as f:
            source = f.read()

        assert not re.search(r"time\.monotonic|time\.time\(\)|datetime\.now", source)
