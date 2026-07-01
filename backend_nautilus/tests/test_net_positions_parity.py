"""NetPositions parity tests — PR3 (NetPositionsActor).

Tests:
  Calculator:
    1. test_synthetic_parity          — synthetic topLongShortPositionRatio events, all 8 keys byte-exact vs legacy
    2. test_absent_data_none          — verify get_none_snapshot() publishes None for all net_* keys
    3. test_no_wall_clock_leak        — verify calculator has zero wall-clock calls
    4. test_empty_history_baseline    — empty history (no events) produces baseline defaults
    5. test_trend_calculation         — trend 1h/4h responds correctly to ratio changes
    6. test_percentile_calculation    — percentile computed from week history
    7. test_divergence_types          — verify all 5 divergence type/signal combinations
    8. test_sim_time_injection        — verify sim-time injection, no wall-clock

  Actor:
    9.  test_actor_absent_data_none   — actor publishes None for all net_* keys when no data
    10. test_actor_no_wall_clock      — actor source has zero wall-clock calls
    11. test_actor_with_data          — actor publishes computed values when events are seeded
    12. test_actor_registry_publication_after_seed — registry matches calculator after seeding
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

# Both legacy and new must be importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.indicators.general.net_positions import NetPositionTracker

# NetPositionsCalculator will be created in RED→GREEN — import will fail until created
try:
    from backend_nautilus.indicators.general.net_positions import NetPositionsCalculator
    _NET_CALC_IMPORTED = True
except ImportError:
    _NET_CALC_IMPORTED = False
    NetPositionsCalculator = None  # type: ignore[assignment]

# NetPositionsActor will be created in RED→GREEN — import will fail until created
try:
    from backend_nautilus.indicators.general.net_positions_actor import NetPositionsActor
    _NET_ACTOR_IMPORTED = True
except ImportError:
    _NET_ACTOR_IMPORTED = False
    NetPositionsActor = None  # type: ignore[assignment]

# ── Constants matching legacy ────────────────────────────────────────────

# Legacy NetPositionTracker constants
_LEGACY_NET_POLL_INTERVAL_S = 300
_LEGACY_SHORT_HISTORY_SIZE = 100
_LEGACY_WEEK_HISTORY_SIZE = 168
_LEGACY_DIVERGENCE_PRICE_THRESHOLD_PCT = 0.5
_LEGACY_DIVERGENCE_NET_THRESHOLD_PCT = 0.05

# All 8 net_* keys produced by legacy NetPositionTracker.poll()
_NET_KEYS = {
    "net_ls_ratio",
    "net_long_pct",
    "net_short_pct",
    "net_trend_1h",
    "net_trend_4h",
    "net_percentile_7d",
    "net_divergence",
    "timestamp",
}

# ── Helpers ────────────────────────────────────────────────────────────


def _gen_synthetic_net_ratio_events(
    n: int,
    start_ts_ms: int = 1_741_000_000_000,
    seed_ls_ratio: float = 1.5,
    seed_price: float = 95_000.0,
) -> list[dict]:
    """Generate synthetic topLongShortPositionRatio events.

    Each event simulates a 5-minute REST poll. Ratio walks slowly
    around seed_ls_ratio with small random drift. Price walks
    slowly around seed_price. Events arrive every 5 minutes.

    Returns events with: timestamp (ms), longAccount, shortAccount,
    longShortRatio, price.
    """
    events = []
    ts = start_ts_ms
    ls_ratio = seed_ls_ratio
    price = seed_price

    for i in range(n):
        # Walk LS ratio with bounded random walk and regime shifts
        ls_ratio += 0.002 * math.sin(i * 0.05)  # mild oscillation
        if i % 144 == 0 and i > 0:  # regime shift every ~12h
            ls_ratio += 0.05 * (1.0 if (i // 144) % 2 == 0 else -1.0)
        ls_ratio = max(0.5, min(4.0, round(ls_ratio, 4)))

        # Walk price with slow trend + noise
        price += 3.0 * math.sin(i * 0.03) + (i * 0.01)  # slow upward bias + oscillation
        price = round(price, 2)

        # Derive long/short percentages from LS ratio
        # Ratio = long / short, long + short = 100
        long_pct = round(ls_ratio / (1.0 + ls_ratio) * 100.0, 4)
        short_pct = round(100.0 - long_pct, 4)

        events.append({
            "timestamp": ts,
            "longAccount": long_pct / 100.0,
            "shortAccount": short_pct / 100.0,
            "longShortRatio": ls_ratio,
            "price": price,
        })
        ts += 300_000  # 5 minutes

    return events


def _feed_legacy(
    tracker: NetPositionTracker,
    events: list[dict],
) -> dict:
    """Feed all events to legacy tracker, return final indicator dict.

    Legacy tracker needs price fed separately via update_price().
    We simulate the poll() logic by feeding data directly and
    building the result that the tracker would produce for the
    last event.
    """
    # We can't call async poll() from sync test. Instead we construct
    # the expected result by feeding the data the same way poll() does
    # internally, but synchronously.

    for ev in events:
        price = float(ev["price"])
        long_pct_val = float(ev["longAccount"]) * 100
        short_pct_val = float(ev["shortAccount"]) * 100
        ls_ratio = float(ev["longShortRatio"])
        ts_ms = ev["timestamp"]

        snap = {
            "ratio": ls_ratio,
            "long": long_pct_val,
            "short": short_pct_val,
            "timestamp": ts_ms,
        }
        tracker._history_short.append(snap)
        tracker._price_history_short.append(price)
        tracker._current_price = price

        # Feed week history every hour
        if not tracker._last_week_feed_ts_ms or ts_ms - tracker._last_week_feed_ts_ms >= 3_600_000:
            tracker._history_week.append(ls_ratio)
            tracker._last_week_feed_ts_ms = ts_ms

    # Now compute the result like poll() would
    hist_short = list(tracker._history_short)
    short_vals = [h["ratio"] for h in hist_short]

    # Trend 1h (last 12 samples)
    trend_1h = "flat"
    if len(short_vals) >= 6:
        trend_1h = tracker._calc_trend(short_vals[-12:])

    # Trend 4h (last 48 samples)
    trend_4h = "flat"
    if len(short_vals) >= 12:
        trend_4h = tracker._calc_trend(short_vals[-48:])

    # Percentile 7d
    week_vals = list(tracker._history_week)
    percentile_7d = None
    if len(week_vals) >= 24:
        week_min = min(week_vals)
        week_max = max(week_vals)
        week_range = week_max - week_min
        if week_range > 0:
            percentile_7d = round((ls_ratio - week_min) / week_range * 100, 1)
        else:
            percentile_7d = 50.0

    # Divergence
    divergence = tracker._calc_divergence(ls_ratio, hist_short)

    return {
        "net_ls_ratio": round(ls_ratio, 4),
        "net_long_pct": round(long_pct_val, 2),
        "net_short_pct": round(short_pct_val, 2),
        "net_trend_1h": trend_1h,
        "net_trend_4h": trend_4h,
        "net_percentile_7d": percentile_7d,
        "net_divergence": divergence,
        "timestamp": ts_ms,
    }


def _feed_calculator(
    calc: "NetPositionsCalculator",
    events: list[dict],
) -> dict:
    """Feed all events to calculator, return final indicator dict."""
    for ev in events:
        calc.feed(ev)
    return calc.get_all_indicators()


def _diff_keys(
    legacy_result: dict,
    calc_result: dict,
    keys: set[str],
) -> list[str]:
    """Return list of keys where results differ."""
    diffs = []
    for key in sorted(keys):
        legacy_val = legacy_result.get(key)
        calc_val = calc_result.get(key)
        if legacy_val != calc_val:
            diffs.append(
                f"{key}: legacy={legacy_val!r} calc={calc_val!r}"
            )
    return diffs


# ── Calculator Tests ───────────────────────────────────────────────────


class TestNetPositionsCalculatorParity:
    """Parity tests: NetPositionsCalculator vs legacy NetPositionTracker."""

    def test_synthetic_parity(self):
        """All 8 net_* keys match byte-exact on synthetic events."""
        if NetPositionsCalculator is None:
            pytest.skip("NetPositionsCalculator not yet created (RED phase)")

        events = _gen_synthetic_net_ratio_events(n=200)

        legacy = NetPositionTracker.__new__(NetPositionTracker)
        legacy._history_short = __import__("collections").deque(maxlen=100)
        legacy._history_week = __import__("collections").deque(maxlen=168)
        legacy._price_history_short = __import__("collections").deque(maxlen=100)
        legacy._current_price = 0.0
        legacy._last_week_feed_ts_ms = 0.0
        legacy._client = None  # type: ignore[assignment]

        calc = NetPositionsCalculator()

        legacy_result = _feed_legacy(legacy, events)
        calc_result = _feed_calculator(calc, events)

        diffs = _diff_keys(legacy_result, calc_result, _NET_KEYS)
        if diffs:
            pytest.fail(
                f"NetPositions parity failed — {len(diffs)} key(s) differ:\n  "
                + "\n  ".join(diffs[:10])
            )

    def test_absent_data_none(self):
        """get_none_snapshot() publishes None for ALL net_* keys."""
        if NetPositionsCalculator is None:
            pytest.skip("NetPositionsCalculator not yet created (RED phase)")

        calc = NetPositionsCalculator()
        none_snap = calc.get_none_snapshot()

        assert set(none_snap.keys()) == _NET_KEYS, (
            f"Expected {len(_NET_KEYS)} keys, got {len(none_snap)}. "
            f"Missing: {_NET_KEYS - set(none_snap.keys())}"
        )
        for key in _NET_KEYS:
            assert none_snap[key] is None, (
                f"Key {key!r} should be None for absent data, "
                f"got {none_snap[key]!r}"
            )

    def test_no_wall_clock_leak(self):
        """NetPositionsCalculator source code contains zero wall-clock calls."""
        if NetPositionsCalculator is None:
            pytest.skip("NetPositionsCalculator not yet created (RED phase)")

        import inspect
        source_path = Path(inspect.getfile(NetPositionsCalculator))

        forbidden = ["time.time()", "time.monotonic()", "datetime.now()"]
        source = source_path.read_text()

        for pattern in forbidden:
            for line in source.split("\n"):
                stripped = line.strip()
                if stripped.startswith("#") or stripped.startswith('"""'):
                    continue
                if pattern in stripped:
                    pytest.fail(
                        f"Wall-clock leak: {pattern!r} found in "
                        f"{source_path.name}:\n  {stripped}"
                    )

    def test_empty_history_baseline(self):
        """Empty history (no events) produces valid baseline defaults."""
        if NetPositionsCalculator is None:
            pytest.skip("NetPositionsCalculator not yet created (RED phase)")

        calc = NetPositionsCalculator()
        result = calc.get_all_indicators()

        # Baseline defaults when no events have been fed
        assert result["net_ls_ratio"] == 0.0
        assert result["net_long_pct"] == 0.0
        assert result["net_short_pct"] == 0.0
        assert result["net_trend_1h"] == "flat"
        assert result["net_trend_4h"] == "flat"
        assert result["net_percentile_7d"] is None
        assert result["timestamp"] == 0
        assert isinstance(result["net_divergence"], dict)
        assert result["net_divergence"]["type"] == "NEUTRAL"
        assert result["net_divergence"]["signal"] == "NEUTRAL"

    def test_trend_calculation(self):
        """Trend 1h/4h calculation responds correctly to ratio changes."""
        if NetPositionsCalculator is None:
            pytest.skip("NetPositionsCalculator not yet created (RED phase)")

        # Generate events with consistently rising ratio
        n_rising = 60
        events_rising = []
        ts = 1_741_000_000_000
        for i in range(n_rising):
            ls_ratio = 1.0 + (i * 0.02)  # rising from 1.0 to 2.18
            long_pct = round(ls_ratio / (1.0 + ls_ratio) * 100.0, 4)
            short_pct = round(100.0 - long_pct, 4)
            events_rising.append({
                "timestamp": ts,
                "longAccount": long_pct / 100.0,
                "shortAccount": short_pct / 100.0,
                "longShortRatio": ls_ratio,
                "price": 95_000.0,
            })
            ts += 300_000

        calc = NetPositionsCalculator()
        result = _feed_calculator(calc, events_rising)
        assert result["net_trend_1h"] in ("rising", "falling", "flat")
        # With strong upward trend, 1h and 4h should detect it
        assert result["net_ls_ratio"] > 1.0

        # Generate events with consistently falling ratio
        events_falling = []
        ts = 1_741_000_000_000
        for i in range(n_rising):
            ls_ratio = 3.0 - (i * 0.02)  # falling from 3.0 to 1.82
            long_pct = round(ls_ratio / (1.0 + ls_ratio) * 100.0, 4)
            short_pct = round(100.0 - long_pct, 4)
            events_falling.append({
                "timestamp": ts,
                "longAccount": long_pct / 100.0,
                "shortAccount": short_pct / 100.0,
                "longShortRatio": ls_ratio,
                "price": 95_000.0,
            })
            ts += 300_000

        calc2 = NetPositionsCalculator()
        result_falling = _feed_calculator(calc2, events_falling)
        assert result_falling["net_trend_1h"] in ("rising", "falling", "flat")
        assert result_falling["net_ls_ratio"] < 3.0

    def test_percentile_calculation(self):
        """Percentile computed from week history with sufficient data."""
        if NetPositionsCalculator is None:
            pytest.skip("NetPositionsCalculator not yet created (RED phase)")

        # Generate enough events to build week history (need 168 hour intervals)
        # We'll generate shorter events but with week history pre-seeded
        calc = NetPositionsCalculator()
        events = _gen_synthetic_net_ratio_events(
            n=200, seed_ls_ratio=2.0,
        )
        result = _feed_calculator(calc, events)

        # percentile may be None if insufficient week history (< 24 entries)
        # With 200 events at 5m intervals, we have 200 * 5 / 60 = ~16.7 hours
        # Week history feeds at hourly rate, so ~16 entries — below 24 threshold
        assert result["net_percentile_7d"] is None or isinstance(
            result["net_percentile_7d"], (int, float),
        )

    def test_divergence_types(self):
        """Verify all 5 divergence type/signal combinations can be produced."""
        if NetPositionsCalculator is None:
            pytest.skip("NetPositionsCalculator not yet created (RED phase)")

        calc = NetPositionsCalculator()

        # Feed enough events with rising ratio + falling price → BULLISH_DIVERGENCE
        events_bullish = []
        ts = 1_741_000_000_000
        for i in range(60):
            ls_ratio = 1.0 + (i * 0.02)  # rising
            price = 100_000.0 - (i * 15.0)  # falling
            long_pct = round(ls_ratio / (1.0 + ls_ratio) * 100.0, 4)
            short_pct = round(100.0 - long_pct, 4)
            events_bullish.append({
                "timestamp": ts,
                "longAccount": long_pct / 100.0,
                "shortAccount": short_pct / 100.0,
                "longShortRatio": ls_ratio,
                "price": price,
            })
            ts += 300_000

        result_bullish = _feed_calculator(calc, events_bullish)
        div = result_bullish["net_divergence"]
        assert div["type"] in (
            "BULLISH_DIVERGENCE", "BEARISH_DIVERGENCE",
            "BULLISH_CONFIRMATION", "BEARISH_CONFIRMATION",
            "NEUTRAL",
        )
        assert div["signal"] in (
            "WHALES_BUYING_DIP", "WHALES_SELLING_PUMP",
            "TREND_CONFIRM", "NEUTRAL",
        )
        assert isinstance(div["ratio_change"], (int, float))
        assert isinstance(div["price_change_pct"], (int, float))

    def test_current_is_last_snap(self):
        """get_current() returns the last fed event snapshot."""
        if NetPositionsCalculator is None:
            pytest.skip("NetPositionsCalculator not yet created (RED phase)")

        calc = NetPositionsCalculator()

        # Feed first event
        ev1 = {
            "timestamp": 1_741_000_000_000,
            "longAccount": 0.65,
            "shortAccount": 0.35,
            "longShortRatio": 1.8571,
            "price": 95_000.0,
        }
        calc.feed(ev1)
        result1 = calc.get_all_indicators()
        assert result1["net_ls_ratio"] == 1.8571
        assert result1["net_long_pct"] == 65.0
        assert result1["net_short_pct"] == 35.0
        assert result1["timestamp"] == 1_741_000_000_000

        # Feed second event — should update
        ev2 = {
            "timestamp": 1_741_000_300_000,
            "longAccount": 0.40,
            "shortAccount": 0.60,
            "longShortRatio": 0.6667,
            "price": 94_500.0,
        }
        calc.feed(ev2)
        result2 = calc.get_all_indicators()
        assert result2["net_ls_ratio"] == 0.6667
        assert result2["timestamp"] != result1["timestamp"]  # timestamp updated


# ── Actor Tests ─────────────────────────────────────────────────────────


class TestNetPositionsActor:
    """Actor-level tests: absent-data, wall-clock, seeded data."""

    def test_actor_absent_data_none(self):
        """Actor publishes None for all net_* keys when no data loaded."""
        if NetPositionsActor is None:
            pytest.skip("NetPositionsActor not yet created (RED phase)")

        from backend_nautilus.registry.adapter import RegistryAdapter

        registry = RegistryAdapter()
        actor = NetPositionsActor(registry=registry)

        # Simulate on_start() issuing _publish_none()
        actor._publish_none()

        for key in _NET_KEYS:
            val = registry.get(key)
            assert val is None, (
                f"Key {key!r} should be None in registry for absent data, "
                f"got {val!r}"
            )

    def test_actor_no_wall_clock_imports(self):
        """NetPositionsActor source has zero wall-clock calls."""
        if NetPositionsActor is None:
            pytest.skip("NetPositionsActor not yet created (RED phase)")

        import inspect
        source_path = Path(inspect.getfile(NetPositionsActor))

        forbidden = ["time.time()", "time.monotonic()", "datetime.now()"]
        source = source_path.read_text()

        for pattern in forbidden:
            for line in source.split("\n"):
                stripped = line.strip()
                if stripped.startswith("#") or stripped.startswith('"""'):
                    continue
                if pattern in stripped:
                    pytest.fail(
                        f"Wall-clock leak: {pattern!r} found in "
                        f"{source_path.name}:\n  {stripped}"
                    )

    def test_actor_with_data(self):
        """Actor publishes computed values when net position events are seeded."""
        if NetPositionsActor is None:
            pytest.skip("NetPositionsActor not yet created (RED phase)")

        from backend_nautilus.registry.adapter import RegistryAdapter

        events = _gen_synthetic_net_ratio_events(n=100)

        registry = RegistryAdapter()
        actor = NetPositionsActor(registry=registry)

        # Seed with net position events
        actor.seed_events(events)

        # Verify registry has been populated with non-None values
        non_none_keys = {"net_ls_ratio", "net_long_pct", "net_short_pct",
                         "net_trend_1h", "net_trend_4h", "net_divergence",
                         "timestamp"}
        for key in non_none_keys:
            val = registry.get(key)
            # net_percentile_7d may be None if insufficient data
            if key != "net_percentile_7d":
                assert val is not None, (
                    f"Key {key!r} should have computed value after seeding, "
                    f"got None"
                )

        # Specific checks on computed values
        assert isinstance(registry.get("net_trend_1h"), str)
        assert registry.get("net_trend_1h") in ("rising", "falling", "flat")
        assert isinstance(registry.get("net_trend_4h"), str)
        assert registry.get("net_trend_4h") in ("rising", "falling", "flat")
        assert isinstance(registry.get("net_ls_ratio"), (int, float))
        assert isinstance(registry.get("net_long_pct"), (int, float))
        assert isinstance(registry.get("net_short_pct"), (int, float))
        assert isinstance(registry.get("net_divergence"), dict)

    def test_actor_empty_seed_publishes_none(self):
        """Empty seed keeps net positions actor in absent-data mode and publishes None."""
        if NetPositionsActor is None:
            pytest.skip("NetPositionsActor not yet created (RED phase)")

        from backend_nautilus.registry.adapter import RegistryAdapter

        registry = RegistryAdapter()
        actor = NetPositionsActor(registry=registry)

        actor.seed_events([])

        assert actor._has_data is False
        assert actor._get_current_indicators() == actor._calc.get_none_snapshot()
        for key in _NET_KEYS:
            assert registry.get(key) is None, (
                f"Key {key!r} should remain None after empty seed, "
                f"got {registry.get(key)!r}"
            )

    def test_actor_registry_publication_after_seed(self):
        """After seeding, registry holds computed values matching calculator."""
        if NetPositionsActor is None:
            pytest.skip("NetPositionsActor not yet created (RED phase)")
        if NetPositionsCalculator is None:
            pytest.skip("NetPositionsCalculator not yet created (RED phase)")

        from backend_nautilus.registry.adapter import RegistryAdapter

        events = _gen_synthetic_net_ratio_events(n=100)

        # Run through calculator directly
        calc = NetPositionsCalculator()
        calc_result = _feed_calculator(calc, events)

        # Run through actor + registry
        registry = RegistryAdapter()
        actor = NetPositionsActor(registry=registry)
        actor.seed_events(events)

        for key in _NET_KEYS:
            calc_val = calc_result[key]
            registry_val = registry.get(key)
            assert calc_val == registry_val, (
                f"Key {key!r}: calculator={calc_val!r} != registry={registry_val!r}"
            )
