"""Tests for the poi_* / unfinished_auction_* LLM bridge (Módulo 3.1,
AggTradeOrderFlowExtrasActor) — change: indicator-debt (Group A, finding #6).

The actor computes and publishes 8 SCALAR footprint keys per timeframe plus two
zone-LIST keys. Only the scalars are reachable by strategies; the zone lists
(poi_buy_zones_{tf} / poi_sell_zones_{tf}) are deliberately NOT bridged because
each zone dict carries a `ratio` field that uses the finite sentinel
POI_PURE_SIDE_RATIO = 999.0 for a fully one-sided zone. 999.0 is NOT an upper
bound on real ratios, so `ratio` is DISPLAY-ONLY and must never be sorted or
thresholded (see aggtrade_extras.py). Bridging the lists would let an LLM write
`ratio > 3` and fire on a fabricated value — the regression guard below is the
load-bearing check.
"""
from __future__ import annotations

import os

# build_allowed_catalog_from_registry() warms up the orderflow module which
# lazily imports backend.config (pydantic-settings → needs BINANCE_*). Seed
# dummies for this isolated worktree (does not clobber a real env).
os.environ.setdefault("BINANCE_API_KEY", "test_dummy_key")
os.environ.setdefault("BINANCE_API_SECRET", "test_dummy_secret")

import pytest

from backend.generator.llm_designer.indicator_catalog import (
    _NAUTILUS_ONLY_BRIDGE_NAMES,
    build_allowed_catalog_from_registry,
)
from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry
from backend.signals.semantic_validator import load_semantic_catalog

TFS = ["5m", "15m", "1h", "4h", "1D"]

POI_SCALAR_BASES = [
    "poi_buy_count",
    "poi_sell_count",
    "poi_nearest_buy",
    "poi_nearest_sell",
    "unfinished_auction_high",
    "unfinished_auction_low",
    "unfinished_auction_high_price",
    "unfinished_auction_low_price",
]

POI_SCALAR_KEYS = [f"{base}_{tf}" for tf in TFS for base in POI_SCALAR_BASES]

# The sentinel-bearing LIST keys that must NEVER be bridged.
ZONE_LIST_KEYS = [f"poi_{side}_zones_{tf}" for tf in TFS for side in ("buy", "sell")]


class StubModule(BaseIndicatorModule):
    def __init__(self, module_name: str, indicators: dict | None = None) -> None:
        super().__init__(module_name)
        for name, value in (indicators or {}).items():
            self._set(name, value)

    async def initialize(self) -> None:
        pass

    def get_metadata(self) -> dict:
        return {}


@pytest.fixture
def registry_without_poi() -> IndicatorRegistry:
    registry = IndicatorRegistry()
    registry.register_module(StubModule("orderflow", {"delta_5m": 100.0}))
    registry.register_module(StubModule("general", {"vwap_session": 84000.0}))
    return registry


def _built_catalog(registry, **kwargs):
    return build_allowed_catalog_from_registry(
        registry,
        modules=kwargs.pop("modules", ["orderflow", "general"]),
        backtest_mode=kwargs.pop("backtest_mode", "precise"),
        **kwargs,
    )


# ── Bridge membership: all 40 scalar keys are declared ──────────────────────

@pytest.mark.parametrize("key", POI_SCALAR_KEYS)
def test_scalar_key_in_bridge(key: str) -> None:
    assert _NAUTILUS_ONLY_BRIDGE_NAMES.get(key) == "orderflow", (
        f"'{key}' must be in _NAUTILUS_ONLY_BRIDGE_NAMES under module 'orderflow'."
    )


@pytest.mark.parametrize("key", ZONE_LIST_KEYS)
def test_zone_list_key_not_in_bridge(key: str) -> None:
    assert key not in _NAUTILUS_ONLY_BRIDGE_NAMES, (
        f"'{key}' is a sentinel-bearing LIST (POI_PURE_SIDE_RATIO 999.0 is "
        f"DISPLAY-ONLY) and must NEVER be bridged."
    )


# ── Reachability: scalars resolve through the catalog builder ───────────────

def test_scalar_keys_present_in_prompt_catalog(registry_without_poi) -> None:
    result = _built_catalog(registry_without_poi)
    names = {e["name"] for e in result.get("orderflow", [])}
    missing = [k for k in POI_SCALAR_KEYS if k not in names]
    assert not missing, (
        f"these poi_*/unfinished_auction_* scalars must appear in the LLM prompt "
        f"catalog (orderflow bucket) even though the legacy registry never "
        f"registers them. Missing: {missing}"
    )


def test_scalar_key_data_types_are_correct(registry_without_poi) -> None:
    """Counts=int, prices/nearest=float, unfinished high/low=bool — as published."""
    result = _built_catalog(registry_without_poi)
    by_name = {e["name"]: e for e in result.get("orderflow", [])}
    expected_type = {}
    for tf in TFS:
        expected_type[f"poi_buy_count_{tf}"] = "int"
        expected_type[f"poi_sell_count_{tf}"] = "int"
        expected_type[f"poi_nearest_buy_{tf}"] = "float"
        expected_type[f"poi_nearest_sell_{tf}"] = "float"
        expected_type[f"unfinished_auction_high_{tf}"] = "bool"
        expected_type[f"unfinished_auction_low_{tf}"] = "bool"
        expected_type[f"unfinished_auction_high_price_{tf}"] = "float"
        expected_type[f"unfinished_auction_low_price_{tf}"] = "float"
    for key, want in expected_type.items():
        assert by_name[key]["type"] == want, (
            f"'{key}' should have data_type {want!r}, got {by_name[key]['type']!r}"
        )


# ── THE load-bearing guard: zone LISTS never surface in the catalog ─────────

def test_zone_lists_absent_from_entire_catalog(registry_without_poi) -> None:
    """Regression guard (most important): the sentinel-bearing zone LIST keys
    must NOT appear anywhere in the built catalog. If a future edit bridges them,
    an LLM could threshold/sort on the fabricated DISPLAY-ONLY `ratio` (999.0)."""
    result = _built_catalog(
        registry_without_poi, modules=["orderflow", "general", "technical"],
    )
    all_names = {e["name"] for bucket in result.values() for e in bucket}
    leaked = [k for k in ZONE_LIST_KEYS if k in all_names]
    assert not leaked, (
        f"poi_*_zones_* LIST keys leaked into the catalog: {leaked}. They carry "
        f"the POI_PURE_SIDE_RATIO=999.0 sentinel and must stay unbridged."
    )


# ── Engine-aware: Nautilus-only keys absent on the Legacy engine ────────────

def test_scalar_keys_absent_when_legacy_engine(registry_without_poi) -> None:
    result = _built_catalog(
        registry_without_poi, backtest_mode="fast", use_nautilus=False,
    )
    all_names = {e["name"] for bucket in result.values() for e in bucket}
    present = [k for k in POI_SCALAR_KEYS if k in all_names]
    assert not present, (
        f"poi_*/unfinished_auction_* are Nautilus-only; with use_nautilus=False "
        f"the Legacy engine never computes them, so they must not be offered. "
        f"Present: {present}"
    )


# ── Silent-skip guard: every bridge name has a semantic_catalog.yaml entry ──

def test_every_bridge_name_has_semantic_catalog_entry() -> None:
    """If a bridged key is missing from semantic_catalog.yaml,
    _merge_nautilus_only_bridge_entries logs a warning and SILENTLY skips it.
    This guards the WHOLE bridge (VPIN, flow_ema, technical, poi_*, ...), so it
    fails loudly the moment a bridge key lacks its yaml metadata."""
    catalog_names = set(load_semantic_catalog().keys())
    missing = sorted(set(_NAUTILUS_ONLY_BRIDGE_NAMES) - catalog_names)
    assert not missing, (
        f"these _NAUTILUS_ONLY_BRIDGE_NAMES keys have no semantic_catalog.yaml "
        f"entry and would be silently skipped by the bridge merge: {missing}"
    )
