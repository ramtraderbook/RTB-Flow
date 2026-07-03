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
