"""Funding parity tests — PR2 (FundingActor).

Tests:
  Calculator:
    1. test_synthetic_parity          — synthetic markPrice events seed=42, all 10 keys byte-exact vs legacy
    2. test_absent_data_none          — verify get_none_snapshot() publishes None for all 10 keys
    3. test_no_wall_clock_leak        — verify calculator has zero time/wall-clock calls in indicator logic
    4. test_empty_history_baseline    — empty history (no events) produces baseline defaults

  Actor:
    5. test_actor_absent_data_none    — actor publishes None for all keys when no funding data
    6. test_actor_no_wall_clock       — actor source has zero wall-clock calls
    7. test_actor_with_data           — actor publishes computed values when events are seeded
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

# Both legacy and new must be importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.indicators.general.funding import FundingTracker

# FundingCalculator will be created in RED→GREEN—import will fail until created
try:
    from backend_nautilus.indicators.general.funding import FundingCalculator
    _FUNDING_CALC_IMPORTED = True
except ImportError:
    _FUNDING_CALC_IMPORTED = False
    FundingCalculator = None  # type: ignore[assignment]

# FundingActor will be created in RED→GREEN—import will fail until created
try:
    from backend_nautilus.indicators.general.funding_actor import FundingActor
    _FUNDING_ACTOR_IMPORTED = True
except ImportError:
    _FUNDING_ACTOR_IMPORTED = False
    FundingActor = None  # type: ignore[assignment]

# ── Constants matching legacy ────────────────────────────────────────────

# Legacy FundingTracker constants (imported for reference, not from backend.config)
_LEGACY_SAMPLE_INTERVAL_S = 1800  # 30min
_LEGACY_HISTORY_SIZE = 48  # 24h

# All 10 funding keys produced by legacy FundingTracker.update()
_FUNDING_KEYS = {
    "funding_rate_current",
    "funding_rate_annualized",
    "next_funding_time",
    "next_funding_countdown_s",
    "funding_direction",
    "funding_trend",
    "funding_hours_in_zone",
    "funding_prev_settlement",
    "funding_avg_recent",
    "funding_history",
}

# ── Helpers ────────────────────────────────────────────────────────────


def _gen_synthetic_mark_events(
    n: int,
    rng: random.Random,
    start_ts_ms: int = 1_741_000_000_000,
    rate_base: float = 0.0001,
) -> list[dict]:
    """Generate synthetic markPrice events simulating funding stream.

    Events arrive every second but carry the same rate for long stretches
    (funding rate changes slowly). Each event has: timestamp (ms),
    funding_rate (float), next_funding_time (ms).
    """
    events = []
    ts = start_ts_ms
    rate = rate_base
    # Funding settles every 8h
    next_funding_base = ((ts // 28_800_000) + 1) * 28_800_000

    for i in range(n):
        # Occasionally shift the rate slightly
        if i % 1800 == 0 and i > 0:
            rate += rng.uniform(-0.00005, 0.00005)
            rate = round(rate, 8)

        # Advance next_funding_time every 8h
        next_funding = next_funding_base
        while ts >= next_funding:
            next_funding_base += 28_800_000
            next_funding = next_funding_base

        events.append({
            "timestamp": ts,
            "funding_rate": rate,
            "next_funding_time": next_funding,
        })
        ts += 1000  # 1 second per event

    return events


def _feed_legacy(
    tracker: FundingTracker,
    events: list[dict],
) -> dict:
    """Feed all events to legacy tracker, return final indicator dict."""
    result = {}
    for ev in events:
        result = tracker.update(ev)
    return result


def _feed_calculator(
    calc: "FundingCalculator",
    events: list[dict],
) -> dict:
    """Feed all events to calculator, return final indicator dict."""
    for ev in events:
        calc.update(ev)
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


class TestFundingCalculatorParity:
    """Parity tests: FundingCalculator vs legacy FundingTracker."""

    def test_synthetic_parity(self):
        """All 10 funding keys match byte-exact on synthetic events (seed=42)."""
        if FundingCalculator is None:
            pytest.skip("FundingCalculator not yet created (RED phase)")

        rng = random.Random(42)
        events = _gen_synthetic_mark_events(n=30_000, rng=rng)

        legacy = FundingTracker()
        calc = FundingCalculator()

        legacy_result = _feed_legacy(legacy, events)
        calc_result = _feed_calculator(calc, events)

        diffs = _diff_keys(legacy_result, calc_result, _FUNDING_KEYS)
        if diffs:
            pytest.fail(
                f"Funding parity failed — {len(diffs)} key(s) differ:\n  "
                + "\n  ".join(diffs[:10])
            )

    def test_absent_data_none(self):
        """get_none_snapshot() publishes None for ALL 10 funding keys."""
        if FundingCalculator is None:
            pytest.skip("FundingCalculator not yet created (RED phase)")

        calc = FundingCalculator()
        none_snap = calc.get_none_snapshot()

        assert set(none_snap.keys()) == _FUNDING_KEYS, (
            f"Expected {len(_FUNDING_KEYS)} keys, got {len(none_snap)}. "
            f"Missing: {_FUNDING_KEYS - set(none_snap.keys())}"
        )
        for key in _FUNDING_KEYS:
            assert none_snap[key] is None, (
                f"Key {key!r} should be None for absent data, "
                f"got {none_snap[key]!r}"
            )

    def test_no_wall_clock_leak(self):
        """FundingCalculator source code contains zero wall-clock calls."""
        if FundingCalculator is None:
            pytest.skip("FundingCalculator not yet created (RED phase)")

        import inspect
        source_path = Path(inspect.getfile(FundingCalculator))

        forbidden = ["time.time()", "time.monotonic()", "datetime.now()"]
        source = source_path.read_text()

        for pattern in forbidden:
            # Allow pattern in comments/docstrings only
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
        if FundingCalculator is None:
            pytest.skip("FundingCalculator not yet created (RED phase)")

        calc = FundingCalculator()
        result = calc.get_all_indicators()

        # Baseline defaults when no events have been fed
        assert result["funding_rate_current"] == 0.0
        assert result["funding_rate_annualized"] == 0.0
        assert result["funding_direction"] == "neutral"
        assert result["funding_trend"] == "flat"
        assert result["funding_hours_in_zone"] == 0.0
        assert result["funding_prev_settlement"] is None
        assert result["funding_avg_recent"] == 0.0
        assert result["funding_history"] == []

    def test_direction_and_trend(self):
        """Direction/tracked keys respond correctly to rate changes."""
        if FundingCalculator is None:
            pytest.skip("FundingCalculator not yet created (RED phase)")

        rng = random.Random(7)
        # Generate events with clearly positive rates only
        events_pos = _gen_synthetic_mark_events(
            n=10_000, rng=rng, rate_base=0.0005,
        )
        calc = FundingCalculator()
        _feed_calculator(calc, events_pos)
        result_pos = calc.get_all_indicators()
        assert result_pos["funding_direction"] == "long_pays"
        assert result_pos["funding_rate_current"] > 0.0
        assert result_pos["funding_avg_recent"] > 0.0

        # Generate events with clearly negative rates only
        rng2 = random.Random(7)
        events_neg = _gen_synthetic_mark_events(
            n=10_000, rng=rng2, rate_base=-0.0005,
        )
        calc2 = FundingCalculator()
        _feed_calculator(calc2, events_neg)
        result_neg = calc2.get_all_indicators()
        assert result_neg["funding_direction"] == "short_pays"
        assert result_neg["funding_rate_current"] < 0.0
        assert result_neg["funding_avg_recent"] < 0.0

    def test_countdown_computed(self):
        """Countdown is computed from next_funding_time and event timestamp."""
        if FundingCalculator is None:
            pytest.skip("FundingCalculator not yet created (RED phase)")

        calc = FundingCalculator()
        # Feed one event with known timestamp and next_funding_time
        ev = {
            "timestamp": 1_741_000_000_000,
            "funding_rate": 0.0003,
            "next_funding_time": 1_741_008_000_000,  # 8000s later
        }
        calc.update(ev)
        result = calc.get_all_indicators()
        assert result["next_funding_time"] == 1_741_008_000_000
        assert result["next_funding_countdown_s"] == pytest.approx(8000.0, rel=0.01)


# ── Actor Tests ─────────────────────────────────────────────────────────


class TestFundingActor:
    """Actor-level tests: absent-data, wall-clock, seeded data."""

    def test_actor_absent_data_none(self):
        """Actor publishes None for all 10 funding keys when no data loaded."""
        if FundingActor is None:
            pytest.skip("FundingActor not yet created (RED phase)")

        from backend_nautilus.registry.adapter import RegistryAdapter

        registry = RegistryAdapter()
        actor = FundingActor(registry=registry)

        # Simulate on_start() issuing _publish_none()
        actor._publish_none()

        for key in _FUNDING_KEYS:
            val = registry.get(key)
            assert val is None, (
                f"Key {key!r} should be None in registry for absent data, "
                f"got {val!r}"
            )

    def test_actor_no_wall_clock_imports(self):
        """FundingActor source has zero wall-clock calls."""
        if FundingActor is None:
            pytest.skip("FundingActor not yet created (RED phase)")

        import inspect
        source_path = Path(inspect.getfile(FundingActor))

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
        """Actor publishes computed values when mark events are seeded."""
        if FundingActor is None:
            pytest.skip("FundingActor not yet created (RED phase)")

        from backend_nautilus.registry.adapter import RegistryAdapter

        rng = random.Random(42)
        events = _gen_synthetic_mark_events(n=15_000, rng=rng)

        registry = RegistryAdapter()
        actor = FundingActor(registry=registry)

        # Seed with mark events
        actor.seed_mark_events(events)

        # Verify registry has been populated with non-None values
        for key in _FUNDING_KEYS:
            val = registry.get(key)
            # funding_history is a list that should NOT be None when seeded
            # funding_prev_settlement may be None if not enough history
            if key in ("funding_prev_settlement",):
                # May be None with insufficient history
                pass
            else:
                assert val is not None, (
                    f"Key {key!r} should have computed value after seeding, "
                    f"got None"
                )

        # Specific checks on computed values
        assert isinstance(registry.get("funding_direction"), str)
        assert registry.get("funding_direction") in (
            "long_pays", "short_pays", "neutral",
        )
        assert isinstance(registry.get("funding_trend"), str)
        assert registry.get("funding_trend") in ("rising", "falling", "flat")
        assert isinstance(registry.get("funding_rate_current"), (int, float))
        assert isinstance(registry.get("funding_hours_in_zone"), (int, float))
        assert isinstance(registry.get("funding_history"), list)

    def test_actor_empty_seed_publishes_none(self):
        """Empty seed keeps funding actor in absent-data mode and publishes None."""
        if FundingActor is None:
            pytest.skip("FundingActor not yet created (RED phase)")

        from backend_nautilus.registry.adapter import RegistryAdapter

        registry = RegistryAdapter()
        actor = FundingActor(registry=registry)

        actor.seed_mark_events([])

        assert actor._has_data is False
        assert actor._get_current_indicators() == actor._calc.get_none_snapshot()
        for key in _FUNDING_KEYS:
            assert registry.get(key) is None, (
                f"Key {key!r} should remain None after empty seed, "
                f"got {registry.get(key)!r}"
            )

    def test_actor_registry_publication_after_seed(self):
        """After seeding, registry holds computed values matching calculator."""
        if FundingActor is None:
            pytest.skip("FundingActor not yet created (RED phase)")

        from backend_nautilus.registry.adapter import RegistryAdapter

        rng = random.Random(42)
        events = _gen_synthetic_mark_events(n=15_000, rng=rng)

        # Run through calculator directly
        if FundingCalculator is None:
            pytest.skip("FundingCalculator not yet created (RED phase)")
        calc = FundingCalculator()
        calc_result = _feed_calculator(calc, events)

        # Run through actor + registry
        registry = RegistryAdapter()
        actor = FundingActor(registry=registry)
        actor.seed_mark_events(events)

        for key in _FUNDING_KEYS:
            calc_val = calc_result[key]
            registry_val = registry.get(key)
            assert calc_val == registry_val, (
                f"Key {key!r}: calculator={calc_val!r} != registry={registry_val!r}"
            )
