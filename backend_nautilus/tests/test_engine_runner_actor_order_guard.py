"""Guard: engine_runner build paths must match actor_planner.FULL_ACTOR_ORDER.

change: jd-followups-hygiene (fix H2).

`FULL_ACTOR_ORDER` (backend_nautilus/backtest/actor_planner.py, 25 entries) is
the single source of truth for the canonical actor set. Both
`build_registry_and_actors` and `build_raw_actors_and_strategy`
(backend_nautilus/backtest/engine_runner.py) manually construct/list actors —
a lightweight runtime assertion catches future drift between the two build
paths and the planner (e.g. an actor silently dropped from one list but not
the other, or not updated in FULL_ACTOR_ORDER).

These tests exercise the guard helper directly (fast, no Nautilus kernel, no
data dir) — they prove the guard actually fires on a dropped/added actor, and
passes on the real canonical set.
"""
from __future__ import annotations

import pytest

from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER
from backend_nautilus.backtest.engine_runner import (
    _assert_canonical_actor_set,
)


def _baseline_routing_sets():
    """Build correct (bar_names, tick_names) sets from the routing table
    itself — used as the "everything correctly routed" baseline for the
    per-actor routing guard tests below."""
    from backend_nautilus.backtest.engine_runner import (
        _EXPECTED_ACTOR_ROUTING,
        _ROUTING_BAR_ONLY,
        _ROUTING_BOTH,
        _ROUTING_TICK_ONLY,
    )

    bar_names = set()
    tick_names = set()
    for name, routing in _EXPECTED_ACTOR_ROUTING.items():
        if routing == _ROUTING_BOTH:
            bar_names.add(name)
            tick_names.add(name)
        elif routing == _ROUTING_BAR_ONLY:
            bar_names.add(name)
        elif routing == _ROUTING_TICK_ONLY:
            tick_names.add(name)
        # _ROUTING_NONE (e.g. FlowEmaActor) → in neither set.
    return bar_names, tick_names


class TestAssertCanonicalActorSet:
    def test_passes_on_exact_full_actor_order(self) -> None:
        """No false positive: the real canonical set must not raise."""
        _assert_canonical_actor_set(list(FULL_ACTOR_ORDER), context="test-exact")

    def test_raises_when_an_actor_is_missing(self) -> None:
        """Dropping one actor from the constructed set must fail loudly."""
        dropped = list(FULL_ACTOR_ORDER)[:-1]  # drop TechnicalIndicatorsActor
        with pytest.raises(AssertionError, match="missing"):
            _assert_canonical_actor_set(dropped, context="test-missing")

    def test_raises_when_an_extra_actor_is_present(self) -> None:
        """An unexpected extra actor (not in FULL_ACTOR_ORDER) must fail loudly."""
        extra = list(FULL_ACTOR_ORDER) + ["NotACanonicalActor"]
        with pytest.raises(AssertionError, match="extra"):
            _assert_canonical_actor_set(extra, context="test-extra")

    def test_error_message_includes_context(self) -> None:
        dropped = list(FULL_ACTOR_ORDER)[:-1]
        with pytest.raises(AssertionError, match="build_registry_and_actors"):
            _assert_canonical_actor_set(dropped, context="build_registry_and_actors")


class TestBuildRawActorFactoriesMatchFullOrder:
    """build_raw_actors_and_strategy's actor_factories source list (before any
    actor_plan filtering) must be exactly FULL_ACTOR_ORDER, in order."""

    def test_actor_factory_names_equal_full_actor_order(self) -> None:
        from backend_nautilus.backtest.engine_runner import _RAW_ACTOR_FACTORY_NAMES

        assert list(_RAW_ACTOR_FACTORY_NAMES) == list(FULL_ACTOR_ORDER)


class TestAssertActorRouting:
    """L1: per-actor bar/tick routing guard.

    _assert_canonical_actor_set only checks the UNION of actors_with_bar and
    actors_tick against FULL_ACTOR_ORDER — an actor dual-registered in BOTH
    lists (e.g. CVDActor) that gets silently dropped from ONLY ONE of them
    (e.g. removed from actors_with_bar, killing its bar-close publication)
    still passes that set-level check because its name survives via the
    other list. _assert_actor_routing closes that gap with a per-actor
    expected-routing map (both/bar_only/tick_only/none).
    """

    def test_passes_on_correct_routing(self) -> None:
        """No false positive: the real canonical routing must not raise."""
        from backend_nautilus.backtest.engine_runner import _assert_actor_routing

        bar_names, tick_names = _baseline_routing_sets()
        _assert_actor_routing(bar_names, tick_names, context="test-correct-routing")

    def test_raises_when_dual_registered_actor_dropped_from_bar_only(self) -> None:
        """CVDActor dropped from actors_with_bar (but still in actors_tick)
        must fail loudly — this is exactly the case the UNION-only guard
        (_assert_canonical_actor_set) cannot detect."""
        from backend_nautilus.backtest.engine_runner import _assert_actor_routing

        bar_names, tick_names = _baseline_routing_sets()
        bar_names.discard("CVDActor")  # simulate silent drop from actors_with_bar only

        # The set-level guard must NOT catch this (union is still complete —
        # FlowEmaActor is added explicitly by the real caller since it is
        # routing "none", same as build_registry_and_actors does).
        _assert_canonical_actor_set(
            list(bar_names | tick_names | {"FlowEmaActor"}), context="union-blind-spot"
        )

        # The per-list routing guard MUST catch it.
        with pytest.raises(RuntimeError, match="CVDActor"):
            _assert_actor_routing(bar_names, tick_names, context="test-dropped-from-bar")

    def test_raises_when_dual_registered_actor_dropped_from_tick_only(self) -> None:
        """Symmetric case: dropped from actors_tick only, still in actors_with_bar."""
        from backend_nautilus.backtest.engine_runner import _assert_actor_routing

        bar_names, tick_names = _baseline_routing_sets()
        tick_names.discard("DeltaActor")

        with pytest.raises(RuntimeError, match="DeltaActor"):
            _assert_actor_routing(bar_names, tick_names, context="test-dropped-from-tick")

    def test_raises_when_bar_only_actor_leaks_into_tick(self) -> None:
        """TechnicalIndicatorsActor is bar_only by design (no on_trade_tick
        handler) — if it leaks into actors_tick, that is also a routing
        divergence worth catching."""
        from backend_nautilus.backtest.engine_runner import _assert_actor_routing

        bar_names, tick_names = _baseline_routing_sets()
        tick_names.add("TechnicalIndicatorsActor")

        with pytest.raises(RuntimeError, match="TechnicalIndicatorsActor"):
            _assert_actor_routing(bar_names, tick_names, context="test-bar-only-leak")


class TestRawFactoryOrderGuardSurvivesDashO:
    """L2: the actor_factories order self-check in build_raw_actors_and_strategy
    must be an explicit raise, not a bare `assert` (which `python -O` strips).
    """

    def test_order_check_is_not_a_bare_assert_in_source(self) -> None:
        """Static guard: the order self-check must not be a bare `assert` that
        `python -O` would silently remove."""
        from pathlib import Path

        engine_runner_path = Path(
            __file__
        ).resolve().parents[2] / "backend_nautilus" / "backtest" / "engine_runner.py"
        source = engine_runner_path.read_text(encoding="utf-8")
        assert "_RAW_ACTOR_FACTORY_NAMES" in source
        assert "assert _factory_names == list(_RAW_ACTOR_FACTORY_NAMES), (" not in source, (
            "the actor_factories order self-check must use an explicit raise "
            "(e.g. _assert_raw_factory_order), not a bare `assert`, so it "
            "survives `python -O`"
        )

    def test_raises_runtime_error_on_order_mismatch(self) -> None:
        from backend_nautilus.backtest.engine_runner import _assert_raw_factory_order

        with pytest.raises(RuntimeError, match="order diverged"):
            _assert_raw_factory_order(["A", "B"], expected=["B", "A"], context="test-order")

    def test_passes_on_matching_order(self) -> None:
        from backend_nautilus.backtest.engine_runner import _assert_raw_factory_order

        _assert_raw_factory_order(["A", "B", "C"], expected=["A", "B", "C"], context="test-order-ok")
