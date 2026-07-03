"""Tests for RegistryBridge — Phase A gate.

All 5 tests must pass before Phase B proceeds.
Covers: FR-RB-1 (get ignores module prefix), FR-RB-2 (get_module precise/full).
"""
from __future__ import annotations

import pytest

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge


# ── Fixtures ──────────────────────────────────────────────────────────────────

def make_bridge(mode: str = "precise") -> tuple[RegistryBridge, RegistryAdapter]:
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode=mode)
    return bridge, adapter


# ── FR-RB-1: get ignores module prefix ────────────────────────────────────────

def test_get_ignores_module_prefix():
    """bridge.get(module, key) returns adapter value regardless of module arg."""
    bridge, adapter = make_bridge("precise")
    adapter.set("vwap_session_tap", True)

    assert bridge.get("general", "vwap_session_tap") is True
    # Same key, different (wrong) module prefix → same result
    assert bridge.get("orderflow", "vwap_session_tap") is True
    assert bridge.get("depth", "vwap_session_tap") is True


def test_get_missing_returns_none():
    """bridge.get for absent key returns None without raising."""
    bridge, adapter = make_bridge("precise")
    result = bridge.get("general", "nonexistent_key")
    assert result is None


# ── FR-RB-2: get_module precise depth is None ─────────────────────────────────

def test_get_module_precise_depth_is_none():
    """get_module('depth') in precise mode returns None."""
    bridge, _ = make_bridge("precise")
    assert bridge.get_module("depth") is None


def test_get_module_general_orderflow_technical_truthy():
    """get_module('general'), 'orderflow', and 'technical' are truthy in precise."""
    bridge, _ = make_bridge("precise")
    general = bridge.get_module("general")
    orderflow = bridge.get_module("orderflow")
    technical = bridge.get_module("technical")
    assert general is not None, "general must be truthy (not None)"
    assert orderflow is not None, "orderflow must be truthy (not None)"
    assert technical is not None, "technical must be truthy (not None)"
    # Explicit truthiness check
    assert bool(general)
    assert bool(orderflow)
    assert bool(technical)


def test_get_module_full_depth_truthy():
    """get_module('depth') in full mode returns non-None truthy stub."""
    bridge, _ = make_bridge("full")
    depth = bridge.get_module("depth")
    assert depth is not None, "depth must be active (truthy) in full mode"
    assert bool(depth)


# ── PR1 Task 1.2 (A1): depth_active plan-derived activation ───────────────────
# `depth_active` mirrors what production threads from the ActorPlan:
# `depth_active = bool(plan.actor_trust_tiers)`. A depth-active signal is a
# real depth actor (DepthSnapshotActor/WallActor/StackingActor/
# ExhaustionActor) actually being planned for the strategy — the caller never
# hardcodes this flag.

def test_get_module_depth_active_true_makes_depth_truthy_in_precise():
    """A depth-active signal (a SCREENING depth actor was planned) makes
    get_module('depth') truthy even in 'precise' mode — the only mode used in
    production backtests. This is the load-bearing fix for the C4 gap: a
    `module: depth` YAML condition must be able to evaluate end-to-end."""
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode="precise", depth_active=True)

    depth = bridge.get_module("depth")
    assert depth is not None, "depth must be active (truthy) when depth_active=True"
    assert bool(depth)
    # Non-depth modules unaffected.
    assert bridge.get_module("general") is not None
    assert bridge.get_module("orderflow") is not None
    assert bridge.get_module("technical") is not None


def test_get_module_depth_active_false_default_is_byte_identical_to_today():
    """Default (no depth actor planned) must be EXACTLY today's behavior:
    get_module('depth') is None, and the active set is precisely
    {general, orderflow, technical} — no more, no less. This is the
    non-negotiable regression guard (task 1.5 also asserts this)."""
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode="precise")  # depth_active omitted

    assert bridge.depth_active is False
    assert bridge.get_module("depth") is None
    assert bridge.get_module("general") is not None
    assert bridge.get_module("orderflow") is not None
    assert bridge.get_module("technical") is not None


def test_get_module_depth_active_explicit_false_is_same_as_default():
    """Explicit depth_active=False (e.g. a non-depth plan threading its
    computed False through) must behave identically to omitting the kwarg."""
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode="precise", depth_active=False)

    assert bridge.get_module("depth") is None


# ── PR1 Task 1.5 (A1, REGRESSION): non-depth byte-identity ────────────────────
# Non-negotiable safety property: any backtest whose plan never pulled in a
# depth actor must see EXACTLY the same RegistryBridge active-module set and
# get_module() behavior as before this PR — verified against both the old
# no-kwarg constructor call AND the new depth_active-threaded call collapsing
# to the same result.

def test_non_depth_bridge_is_byte_identical_old_vs_new_constructor_call():
    """The exact call signature master used (no depth_active kwarg) and the
    new plan-derived call with depth_active=False must produce indistinguishable
    bridges: same active set (verified via get_module for all 4 module names)."""
    adapter_old = RegistryAdapter()
    bridge_old = RegistryBridge(adapter_old, mode="precise")

    adapter_new = RegistryAdapter()
    bridge_new = RegistryBridge(adapter_new, mode="precise", depth_active=False)

    for module_name in ("general", "orderflow", "technical", "depth"):
        old_result = bridge_old.get_module(module_name)
        new_result = bridge_new.get_module(module_name)
        assert (old_result is None) == (new_result is None), (
            f"get_module({module_name!r}) diverged: old={old_result!r} new={new_result!r}"
        )


def test_non_depth_bridge_get_ignores_module_prefix_unaffected_by_depth_active_param():
    """FR-RB-1 (get() ignores module prefix) must be completely unaffected by
    the new depth_active parameter — orthogonal concerns."""
    adapter = RegistryAdapter()
    bridge = RegistryBridge(adapter, mode="precise", depth_active=False)
    adapter.set("vwap_session_tap", True)

    assert bridge.get("general", "vwap_session_tap") is True
    assert bridge.get("depth", "vwap_session_tap") is True
