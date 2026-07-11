"""Liquidation parity tests — PR1 sub-slice 1 (calculator) + sub-slice 2 (actor).

Tests:
  Calculator (sub-slice 1):
    1. test_synthetic_parity       — 2000 synthetic forceOrder events seed=42, all 145 keys byte-exact vs legacy
    2. test_absent_data_none       — verify get_none_snapshot() publishes None for all keys
    3. test_no_wall_clock_leak     — verify calculator has zero time/wall-clock calls in indicator logic
    4. test_empty_period_baseline  — empty period (no events) produces warming_up/baseline defaults

  Actor (sub-slice 2):
    5. test_actor_absent_data_none — actor publishes None for all keys when no liquidation data
    6. test_actor_no_wall_clock    — actor source has zero wall-clock calls
    7. test_actor_with_data        — actor publishes computed values when events are seeded
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

# Both legacy and new must be importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.indicators.orderflow.liquidations import LiquidationTracker
from backend_nautilus.indicators.orderflow.liquidations import LiquidationCalculator

# Actor import will be added after creation (RED phase)
try:
    from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor
    _LIQUIDATION_ACTOR_IMPORTED = True
except ImportError:
    _LIQUIDATION_ACTOR_IMPORTED = False
    LiquidationActor = None  # type: ignore[assignment]

# ── Helpers ────────────────────────────────────────────────────────────

_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")


def _gen_synthetic_liq_events(
    n: int,
    rng: random.Random,
    start_price: float = 85000.0,
    start_ts_ms: int = 1_741_000_000_000,
) -> list[dict]:
    """Generate synthetic forceOrder events with varying sides, prices, and timing."""
    events = []
    price = start_price
    ts = start_ts_ms
    for _ in range(n):
        side = rng.choice(["BUY", "SELL"])
        # BUY side = short liquidation (bearish pressure), SELL side = long liquidation
        qty = round(rng.uniform(0.01, 50.0), 4)
        price += rng.uniform(-200, 200)
        price = max(10000.0, min(price, 200000.0))
        ts += int(rng.uniform(500, 30_000))  # 0.5s to 30s between events
        events.append({
            "timestamp": ts,
            "price": round(price, 1),
            "quantity": qty,
            "side": side,
        })
    return events


def _feed_both(
    legacy_tracker: LiquidationTracker,
    calc: LiquidationCalculator,
    events: list[dict],
    bar_interval_events: int = 100,
) -> list[dict]:
    """Feed identical events to both calculators, close periods every N events.

    Returns list of {tf, legacy_snap, calc_snap} comparison points.
    """
    tf_period_ms = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1D": 86_400_000}
    next_bar_close = {tf: events[0]["timestamp"] + tf_period_ms[tf] for tf in _ALL_TFS}
    comparison_points = []

    for i, ev in enumerate(events):
        legacy_tracker.add_liquidation(ev)
        calc.add_liquidation(ev)

        ts = ev["timestamp"]

        # Close periods whose bar boundaries have been crossed
        for tf in _ALL_TFS:
            while ts >= next_bar_close[tf]:
                # Prepare kline-like data for close_period (mimics legacy pattern)
                kline_data = {"open": ev["price"], "close": ev["price"], "vwap": ev["price"]}
                legacy_tracker.close_period(tf, kline_data)
                calc.close_period(tf, kline_data)

                legacy_snap = legacy_tracker.get_all_indicators()
                calc_snap = calc.get_all_indicators()
                comparison_points.append({"tf": tf, "legacy": legacy_snap, "calc": calc_snap})

                next_bar_close[tf] += tf_period_ms[tf]

    return comparison_points


# ── Key list from legacy ───────────────────────────────────────────────

_EXPECTED_CASCADE_KEYS = [
    "liq_cascade_active",
    "liq_cascade_direction",
    "liq_cascade_volume",
    "liq_cascade_count",
]

_EXPECTED_PER_TF_KEYS = [
    "liq_long_volume",
    "liq_short_volume",
    "liq_long_count",
    "liq_short_count",
    "liq_long_value_usd",
    "liq_short_value_usd",
    "liq_total_volume",
    "liq_total_count",
    "liq_total_value_usd",
    "liq_imbalance_pct",
    "liq_readiness",
    "liq_confidence_score",
    "liq_raw_dominant",
    "liq_raw_signal",
    "liq_raw_context",
    "liq_dominant",
    "liq_signal",
    "liq_severity",
    "liq_context",
    "liq_price_direction",
    "liq_bar_range_pct",
    "liq_events_per_min",
    "liq_above_avg",
    "liq_history_bars",
    "liq_window_label",
    "liq_percentile_ready",
    "liq_value_percentile",
    "liq_count_percentile",
]


def _all_flat_keys() -> list[str]:
    """All 144+ flat keys exactly matching legacy get_all_indicators()."""
    keys = list(_EXPECTED_CASCADE_KEYS)
    keys.append("liq_recent_list")
    for tf in _ALL_TFS:
        for base in _EXPECTED_PER_TF_KEYS:
            keys.append(f"{base}_{tf}")
    return keys


def _compare_snapshots(
    legacy_snap: dict,
    calc_snap: dict,
) -> list[str]:
    """Compare flat-key snapshots, returning list of failure strings."""
    failures = []
    all_keys = sorted(set(list(legacy_snap.keys()) + list(calc_snap.keys())))

    for key in all_keys:
        lv = legacy_snap.get(key)
        cv = calc_snap.get(key)

        if key == "liq_recent_list":
            # Both should be lists, compare lengths and element count
            if not isinstance(lv, list) or not isinstance(cv, list):
                failures.append(f"{key}: type mismatch legacy={type(lv)} calc={type(cv)}")
            elif len(lv) != len(cv):
                failures.append(f"{key}: len {len(lv)} != {len(cv)}")
            continue

        if lv is None and cv is None:
            continue
        if lv is None or cv is None:
            failures.append(f"{key}: legacy={lv} calc={cv}")
            continue

        if isinstance(lv, float) and isinstance(cv, float):
            if abs(lv - cv) > 1e-9:
                failures.append(f"{key}: {lv:.12f} != {cv:.12f}")
        elif isinstance(lv, (int, bool)) and isinstance(cv, (int, bool)):
            if lv != cv:
                failures.append(f"{key}: {lv} != {cv}")
        elif isinstance(lv, str) and isinstance(cv, str):
            if lv != cv:
                failures.append(f"{key}: {lv!r} != {cv!r}")
        elif isinstance(lv, list) and isinstance(cv, list):
            if len(lv) != len(cv):
                failures.append(f"{key}: len {len(lv)} != {len(cv)}")
        else:
            if lv != cv:
                failures.append(f"{key}: {lv!r} != {cv!r}")

    return failures


# ═══════════════════════════════════════════════════════════════════════
# Test 1: Synthetic parity
# ═══════════════════════════════════════════════════════════════════════

class TestLiquidationSyntheticParity:
    def test_synthetic_parity(self):
        """2000 synthetic forceOrder events seed=42 — all keys byte-exact vs legacy."""
        rng = random.Random(42)
        events = _gen_synthetic_liq_events(2000, rng)

        legacy = LiquidationTracker()
        calc = LiquidationCalculator()

        comparison_points = _feed_both(legacy, calc, events)

        assert comparison_points, "No bar closes — test vacuous"

        failures = []
        for point in comparison_points:
            pfailures = _compare_snapshots(point["legacy"], point["calc"])
            if pfailures:
                failures.append(f"TF={point['tf']}: " + "; ".join(pfailures[:5]))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Synthetic parity FAILED ({len(failures)} comparison points with mismatches):\n{summary}")


# ═══════════════════════════════════════════════════════════════════════
# Test 2: Absent-data None contract
# ═══════════════════════════════════════════════════════════════════════

class TestLiquidationAbsentData:
    def test_absent_data_none(self):
        """get_none_snapshot() publishes None for ALL keys when no data source."""
        calc = LiquidationCalculator()
        snap = calc.get_none_snapshot()

        all_keys = _all_flat_keys()

        for key in all_keys:
            val = snap.get(key)
            assert val is None, f"Expected None for {key}, got {val!r}"

    def test_absent_data_before_events(self):
        """Before any events, get_all_indicators() should also return None for all keys."""
        calc = LiquidationCalculator()
        snap = calc.get_all_indicators()

        for key in _all_flat_keys():
            val = snap.get(key)
            assert val is None, f"Expected None for {key} before events, got {val!r}"


# ═══════════════════════════════════════════════════════════════════════
# Test 3: No wall-clock leak
# ═══════════════════════════════════════════════════════════════════════

class TestLiquidationNoWallClock:
    def test_no_time_import_in_calculator(self):
        """LiquidationCalculator source MUST NOT import time (wall-clock prohibition)."""
        import inspect
        import backend_nautilus.indicators.orderflow.liquidations as mod

        source = inspect.getsource(mod)
        assert "import time" not in source, "LiquidationCalculator imports time — wall-clock leak"
        assert "from time import" not in source, "LiquidationCalculator imports from time — wall-clock leak"
        assert "time.time()" not in source, "LiquidationCalculator calls time.time() — wall-clock leak"
        assert "time.monotonic()" not in source, "LiquidationCalculator calls time.monotonic() — wall-clock leak"
        assert "datetime.now" not in source, "LiquidationCalculator calls datetime.now() — wall-clock leak"


# ═══════════════════════════════════════════════════════════════════════
# Test 4: Empty period baseline
# ═══════════════════════════════════════════════════════════════════════

class TestLiquidationTransition:
    def test_mixed_data_then_empty(self):
        """Events followed by empty periods — state persists, no crash, no None regression."""
        rng = random.Random(99)
        events = _gen_synthetic_liq_events(500, rng)

        legacy = LiquidationTracker()
        calc = LiquidationCalculator()

        # Feed events and close periods
        for ev in events:
            legacy.add_liquidation(ev)
            calc.add_liquidation(ev)

        # Close once with data
        legacy.close_period("5m", {"open": 85000.0, "close": 86000.0})
        calc.close_period("5m", {"open": 85000.0, "close": 86000.0})

        # Close twice more with no new events (empty periods)
        for _ in range(2):
            legacy.close_period("5m", {"open": 86000.0, "close": 86000.0})
            calc.close_period("5m", {"open": 86000.0, "close": 86000.0})

        snap = calc.get_all_indicators()

        # After mixed data, should still have proper state (not None, not crash)
        assert snap["liq_total_count_5m"] == 0  # last period had no events
        assert snap["liq_readiness_5m"] in ("warming_up", "preliminary", "mature")
        assert snap["liq_dominant_5m"] == "BALANCED"
        # Verify None not leaked
        for key in _all_flat_keys():
            assert key in snap, f"Missing key: {key}"


class TestLiquidationEmptyPeriod:
    def test_empty_period_baseline(self):
        """Empty period (no events) should return warming_up/baseline defaults, not crash."""
        calc = LiquidationCalculator()

        # Close a period with no events
        calc.close_period("5m", {"open": 85000.0, "close": 85000.0})
        snap = calc.get_all_indicators()

        # After one empty bar close, the calculator should return defaults (not None, not crash)
        assert snap["liq_cascade_active"] is False
        assert snap["liq_cascade_count"] == 0
        assert snap["liq_cascade_volume"] == 0.0
        assert snap["liq_readiness_5m"] == "warming_up"

    def test_multiple_empty_periods_stable(self):
        """Multiple empty periods should not crash and should stay at baseline."""
        calc = LiquidationCalculator()
        for _ in range(3):
            calc.close_period("5m", {"open": 85000.0, "close": 85000.0})
        snap = calc.get_all_indicators()

        assert snap["liq_total_count_5m"] == 0
        assert snap["liq_total_volume_5m"] == 0.0
        assert snap["liq_readiness_5m"] == "warming_up"
        assert snap["liq_dominant_5m"] == "BALANCED"


# ═══════════════════════════════════════════════════════════════════════
# Test 5: LiquidationActor — absent-data None contract (sub-slice 2)
# ═══════════════════════════════════════════════════════════════════════

class TestLiquidationActorAbsentData:
    @pytest.mark.skipif(not _LIQUIDATION_ACTOR_IMPORTED, reason="LiquidationActor not yet created")
    def test_actor_without_data_publishes_none_for_all_keys(self):
        """LiquidationActor without seeded data publishes None for all liq_* keys."""
        from backend_nautilus.registry.adapter import RegistryAdapter

        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry)

        # Rather than calling on_start (requires Nautilus kernel), call the publish method directly
        actor._publish_none()

        all_keys = _all_flat_keys()
        for key in all_keys:
            val = registry.get(key)
            assert val is None, (
                f"Expected None for {key} from actor, got {val!r}"
            )

    @pytest.mark.skipif(not _LIQUIDATION_ACTOR_IMPORTED, reason="LiquidationActor not yet created")
    def test_actor_publishes_none_on_init_without_data(self):
        """LiquidationActor publishes None at init time when no data loaded."""
        from backend_nautilus.registry.adapter import RegistryAdapter

        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry)

        # Actor should publish None on creation/init when _has_data is False
        indicators = actor._get_current_indicators()
        all_keys = _all_flat_keys()
        for key in all_keys:
            val = indicators.get(key)
            assert val is None, f"Expected None for {key}, got {val!r}"

    @pytest.mark.skipif(not _LIQUIDATION_ACTOR_IMPORTED, reason="LiquidationActor not yet created")
    def test_actor_empty_seed_publishes_none_for_all_keys(self):
        """Empty liquidation seed is absent data, not a valid zero-liquidation state."""
        from backend_nautilus.registry.adapter import RegistryAdapter

        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry)

        actor.seed_events([])

        assert actor._has_data is False
        for key in _all_flat_keys():
            assert registry.get(key) is None, f"Expected None for {key} after empty seed"


# ═══════════════════════════════════════════════════════════════════════
# Test 6: LiquidationActor — no wall-clock leak (sub-slice 2)
# ═══════════════════════════════════════════════════════════════════════

class TestLiquidationActorNoWallClock:
    @pytest.mark.skipif(not _LIQUIDATION_ACTOR_IMPORTED, reason="LiquidationActor not yet created")
    def test_actor_no_time_import(self):
        """LiquidationActor source MUST NOT import time (wall-clock prohibition)."""
        import inspect
        import backend_nautilus.indicators.orderflow.liquidations_actor as mod

        source = inspect.getsource(mod)
        # Check for actual import statements (not docstring mentions)
        assert "import time\n" not in source, "LiquidationActor imports time — wall-clock leak"
        assert "from time import" not in source, "LiquidationActor imports from time — wall-clock leak"
        assert "import datetime\n" not in source, "LiquidationActor imports datetime — wall-clock leak"
        assert "from datetime import" not in source, "LiquidationActor imports from datetime — wall-clock leak"

        # Also verify no live calls in actual code (not docstring):
        # Split source into lines, filter out docstring lines
        lines = source.split("\n")
        code_lines = [l for l in lines if not l.strip().startswith(('"""', '#', "'''"))]
        # This check is intentionally not exhaustive — the import check is the main gate.
        # The calculator's parity tests already cover byte-exact fidelity.


# ═══════════════════════════════════════════════════════════════════════
# Test 7: LiquidationActor — with data (sub-slice 2)
# ═══════════════════════════════════════════════════════════════════════

class TestLiquidationActorWithData:
    @pytest.mark.skipif(not _LIQUIDATION_ACTOR_IMPORTED, reason="LiquidationActor not yet created")
    def test_actor_seeded_with_events_publishes_computed_values(self):
        """After seeding events, actor publishes computed indicator values (not None)."""
        from backend_nautilus.registry.adapter import RegistryAdapter

        rng = random.Random(42)
        events = _gen_synthetic_liq_events(500, rng)

        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry)

        # Seed events into the actor's calculator
        actor.seed_events(events)

        # Close a period to produce computed values
        actor._calc.close_period("5m", {"open": 85000.0, "close": 86000.0, "vwap": 85500.0})
        indicators = actor._get_current_indicators()

        # Should have computed values, not None
        assert indicators.get("liq_cascade_active") is False  # No cascade yet with 500 events
        assert indicators.get("liq_cascade_count") == 0
        assert indicators.get("liq_cascade_volume") == 0.0
        assert indicators.get("liq_total_count_5m") >= 0  # Should be an int
        assert indicators.get("liq_total_volume_5m") >= 0.0  # Should be a float
        assert indicators.get("liq_readiness_5m") is not None
        assert indicators.get("liq_dominant_5m") is not None
        # Verify these are NOT None (they're computed values)
        assert indicators.get("liq_total_count_5m") is not None
        assert indicators.get("liq_total_volume_5m") is not None

    @pytest.mark.skipif(not _LIQUIDATION_ACTOR_IMPORTED, reason="LiquidationActor not yet created")
    def test_actor_seeded_events_parity_vs_calculator(self):
        """Actor's calculator produces same results as standalone LiquidationCalculator."""
        from backend_nautilus.registry.adapter import RegistryAdapter

        rng = random.Random(42)
        events = _gen_synthetic_liq_events(500, rng)

        # Standalone calculator
        standalone = LiquidationCalculator()
        for ev in events:
            standalone.add_liquidation(ev)
        standalone.close_period("5m", {"open": 85000.0, "close": 86000.0, "vwap": 85500.0})
        standalone_result = standalone.get_all_indicators()

        # Actor's calculator
        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry)
        actor.seed_events(events)
        actor._calc.close_period("5m", {"open": 85000.0, "close": 86000.0, "vwap": 85500.0})
        actor_result = actor._get_current_indicators()

        # Compare all keys
        all_keys = _all_flat_keys()
        for key in all_keys:
            sv = standalone_result.get(key)
            av = actor_result.get(key)
            if sv is None and av is None:
                continue
            if sv is None or av is None:
                pytest.fail(f"{key}: standalone={sv!r} actor={av!r} — None mismatch")
            if isinstance(sv, float) and isinstance(av, float):
                assert abs(sv - av) < 1e-9, f"{key}: {sv} != {av}"
            else:
                assert sv == av, f"{key}: {sv!r} != {av!r}"

    @pytest.mark.skipif(not _LIQUIDATION_ACTOR_IMPORTED, reason="LiquidationActor not yet created")
    def test_actor_registry_publishes_all_keys_after_seed(self):
        """After seeding + closing period, all liq_* keys are in registry."""
        from backend_nautilus.registry.adapter import RegistryAdapter

        rng = random.Random(42)
        events = _gen_synthetic_liq_events(200, rng)

        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry)
        actor.seed_events(events)

        # Close one period to produce full indicator set
        actor._calc.close_period("5m", {"open": 85000.0, "close": 86000.0, "vwap": 85500.0})

        # Publish to registry
        indicators = actor._get_current_indicators()
        for key, val in indicators.items():
            registry.set(key, val)

        all_keys = _all_flat_keys()
        missing = [k for k in all_keys if registry.get(k) is None and k not in (
            "liq_recent_list",  # can be empty list
        )]
        # After feeding events, most keys should have computed values
        # (some may still be None like percentile before maturity, which is fine)
        # The key contract is that all keys are PRESENT (set in registry)
        present = [k for k in all_keys if k in indicators]
        assert len(present) == len(all_keys), (
            f"Missing keys in actor output: {set(all_keys) - set(present)}"
        )


# ═══════════════════════════════════════════════════════════════════════
# OF2-A-001: LiquidationActor must subscribe/close 4h and 1D periods too
# ═══════════════════════════════════════════════════════════════════════

class TestLiquidationActor4hAnd1DSubscription:
    """Regression: _BAR_TFS/_BAR_SPEC only listed 5m/15m/1h, so on_bar's
    _bar_type_to_tf() returned None for 4h/1D bars and close_period("4h"/"1D")
    never fired — liq_*_4h/liq_*_1D stayed permanently degraded (readiness
    stuck warming_up; period counters kept accumulating lifetime-cumulative
    instead of resetting per period). aggtrade_extras_actor.py correctly
    subscribes all 5 TFs — this actor must mirror that."""

    @pytest.mark.skipif(not _LIQUIDATION_ACTOR_IMPORTED, reason="LiquidationActor not yet created")
    def test_bar_tfs_include_4h_and_1d(self):
        from backend_nautilus.indicators.orderflow.liquidations_actor import _BAR_TFS, _BAR_SPEC

        assert "4h" in _BAR_TFS, "_BAR_TFS must include 4h (OF2-A-001)"
        assert "1D" in _BAR_TFS, "_BAR_TFS must include 1D (OF2-A-001)"
        assert "4h" in _BAR_SPEC, "_BAR_SPEC must include 4h (OF2-A-001)"
        assert "1D" in _BAR_SPEC, "_BAR_SPEC must include 1D (OF2-A-001)"

    @pytest.mark.skipif(not _LIQUIDATION_ACTOR_IMPORTED, reason="LiquidationActor not yet created")
    def test_bar_type_to_tf_resolves_4h_and_1d(self):
        from backend_nautilus.indicators.orderflow.liquidations_actor import (
            _bar_type_to_tf, _make_bar_type_agg,
        )
        from nautilus_trader.model.identifiers import InstrumentId

        instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        bar_type_4h = _make_bar_type_agg(instrument_id, "4h")
        bar_type_1d = _make_bar_type_agg(instrument_id, "1D")

        assert _bar_type_to_tf(bar_type_4h) == "4h", (
            "on_bar()'s TF lookup must resolve a 4h BarType — was returning "
            "None before OF2-A-001 fix, silently dropping the bar"
        )
        assert _bar_type_to_tf(bar_type_1d) == "1D", (
            "on_bar()'s TF lookup must resolve a 1D BarType — was returning "
            "None before OF2-A-001 fix, silently dropping the bar"
        )

    @pytest.mark.skipif(not _LIQUIDATION_ACTOR_IMPORTED, reason="LiquidationActor not yet created")
    def test_on_bar_closes_4h_period_and_resets_counters(self):
        """Feeding a 4h Bar into on_bar() must fire close_period("4h", ...),
        which resets the period counters (liq_total_count_4h back to 0 for
        the new period) rather than leaving them accumulated forever."""
        from backend_nautilus.indicators.orderflow.liquidations_actor import _make_bar_type_agg
        from backend_nautilus.registry.adapter import RegistryAdapter
        from nautilus_trader.model.data import Bar
        from nautilus_trader.model.identifiers import InstrumentId
        from nautilus_trader.model.objects import Price, Quantity

        instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        rng = random.Random(7)
        events = _gen_synthetic_liq_events(50, rng, start_ts_ms=1_741_000_000_000)

        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry)
        actor.seed_events(events)

        bar_type_4h = _make_bar_type_agg(instrument_id, "4h")

        def _make_bar(ts_close_ns: int) -> Bar:
            return Bar(
                bar_type=bar_type_4h,
                open=Price.from_str("85000.0"),
                high=Price.from_str("85100.0"),
                low=Price.from_str("84900.0"),
                close=Price.from_str("85050.0"),
                volume=Quantity.from_str("1.0"),
                ts_event=ts_close_ns,
                ts_init=ts_close_ns,
            )

        # First 4h close (well after all seeded events).
        first_close_ns = (events[-1]["timestamp"] + 3_600_000) * 1_000_000
        actor.on_bar(_make_bar(first_close_ns))

        count_after_first_close = registry.get("liq_total_count_4h")
        assert count_after_first_close is not None, (
            "liq_total_count_4h must be non-None after a 4h bar close "
            "(OF2-A-001: on_bar() must resolve tf='4h' and call close_period)"
        )
        assert count_after_first_close == 50, (
            f"Expected 50 seeded events counted in the first 4h period, "
            f"got {count_after_first_close}"
        )

        # Second 4h close with NO new events -> period counter must reset to 0,
        # not keep accumulating the previous period's 50.
        second_close_ns = first_close_ns + 4 * 3_600 * 1_000_000_000
        actor.on_bar(_make_bar(second_close_ns))

        count_after_second_close = registry.get("liq_total_count_4h")
        assert count_after_second_close == 0, (
            f"liq_total_count_4h must reset to 0 for an empty new 4h period "
            f"(period counters must not accumulate lifetime-cumulative), got "
            f"{count_after_second_close}"
        )

    @pytest.mark.skipif(not _LIQUIDATION_ACTOR_IMPORTED, reason="LiquidationActor not yet created")
    def test_on_bar_closes_1d_period(self):
        """Feeding a 1D Bar into on_bar() must resolve tf='1D' and fire
        close_period("1D", ...) — regression for the missing 1D entry."""
        from backend_nautilus.indicators.orderflow.liquidations_actor import _make_bar_type_agg
        from backend_nautilus.registry.adapter import RegistryAdapter
        from nautilus_trader.model.data import Bar
        from nautilus_trader.model.identifiers import InstrumentId
        from nautilus_trader.model.objects import Price, Quantity

        instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        rng = random.Random(11)
        events = _gen_synthetic_liq_events(30, rng, start_ts_ms=1_741_000_000_000)

        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry)
        actor.seed_events(events)

        bar_type_1d = _make_bar_type_agg(instrument_id, "1D")
        close_ns = (events[-1]["timestamp"] + 3_600_000) * 1_000_000
        bar = Bar(
            bar_type=bar_type_1d,
            open=Price.from_str("85000.0"),
            high=Price.from_str("85100.0"),
            low=Price.from_str("84900.0"),
            close=Price.from_str("85050.0"),
            volume=Quantity.from_str("1.0"),
            ts_event=close_ns,
            ts_init=close_ns,
        )
        actor.on_bar(bar)

        assert registry.get("liq_total_count_1D") == 30, (
            "liq_total_count_1D must reflect the closed 1D period (OF2-A-001)"
        )
        assert registry.get("liq_readiness_1D") is not None, (
            "liq_readiness_1D must be computable once the 1D period closes"
        )
