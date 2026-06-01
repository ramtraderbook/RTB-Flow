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
