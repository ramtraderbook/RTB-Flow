"""
Tests for D1 (audit finding): TRAPPED dead-key leak into the persisted catalog
snapshot — RTB-Flow v1.0.

TRAPPED snapshot history (OrderFlowModule, backend/indicators/orderflow/trapped.py)
only accumulates on {5m, 15m, 1h}. On {4h, 1D} the pct/severity family below is
therefore PERMANENTLY None:
  trapped_longs_count_pct_{4h,1D}
  trapped_shorts_count_pct_{4h,1D}
  trapped_volume_pct_{4h,1D}
  trapped_severity_{4h,1D}

These 8 keys are correctly ABSENT from semantic_catalog.yaml, but before this
fix `build_allowed_catalog_from_registry()` had no availability gate for them:
_should_skip_key() only filters by type/suffix/substring, so a None float value
for one of these keys survived into catalog_snapshot["allowed_catalog"] — with
semantic_catalog.yaml membership as the ONLY thing standing between the LLM and
a dead indicator.

This suite locks the fix: `_is_computable_in_mode()` now short-circuits these
8 keys to non-computable, regardless of what value is present in the registry
(even a non-None float, to prove the gate is unconditional and doesn't depend
on the value happening to be None at build time).

Do NOT confuse with trapped_longs_active_{tf} / trapped_shorts_active_{tf} —
those are computed every bar on ALL timeframes and must remain untouched/live.
"""
from __future__ import annotations

import os
from typing import Any

# build_allowed_catalog_from_registry() warms up the orderflow module, which
# lazily imports backend.config (pydantic-settings, requires BINANCE_API_KEY/
# SECRET). Seed dummy values if unset (does not clobber a real configured env).
os.environ.setdefault("BINANCE_API_KEY", "test_dummy_key")
os.environ.setdefault("BINANCE_API_SECRET", "test_dummy_secret")

import pytest

from backend.generator.llm_designer.indicator_catalog import (
    build_allowed_catalog_from_registry,
)
from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry

DEAD_TFS = ("4h", "1D")
DEAD_BASES = (
    "trapped_longs_count_pct",
    "trapped_shorts_count_pct",
    "trapped_volume_pct",
    "trapped_severity",
)
DEAD_KEYS = [f"{base}_{tf}" for base in DEAD_BASES for tf in DEAD_TFS]

LIVE_KEYS = [
    "trapped_longs_active_4h",
    "trapped_shorts_active_1D",
    "trapped_longs_active_5m",
    # pct/severity family IS live on the TFs snapshot history actually covers
    "trapped_longs_count_pct_5m",
    "trapped_shorts_count_pct_15m",
    "trapped_volume_pct_1h",
    "trapped_severity_5m",
]


class StubModule(BaseIndicatorModule):
    """Stub module with pre-loaded indicators — mirrors the VPIN bridge test
    fixture pattern (tests/test_vpin_llm_bridge.py)."""

    def __init__(self, module_name: str, indicators: dict[str, Any] | None = None) -> None:
        super().__init__(module_name)
        for name, value in (indicators or {}).items():
            self._set(name, value)

    async def initialize(self) -> None:
        pass

    def get_metadata(self) -> dict[str, dict]:
        return {}


def _registry_with_trapped_keys(dead_value: Any = None) -> IndicatorRegistry:
    """Registry with all 8 dead keys present (as `dead_value`) plus the live
    counterparts on {5m, 15m, 1h} and the ACTIVE flags on all TFs."""
    registry = IndicatorRegistry()

    indicators: dict[str, Any] = {
        "delta_5m": 100.0,
        "cvd_5m": 1200.0,
    }
    for key in DEAD_KEYS:
        indicators[key] = dead_value
    for key in LIVE_KEYS:
        indicators.setdefault(key, True if "active" in key else 12.5)

    of_mod = StubModule("orderflow", indicators)
    registry.register_module(of_mod)
    return registry


class TestTrappedSnapshotGapExcluded:
    """The 8 dead pct/severity keys on {4h, 1D} must never reach the catalog."""

    def test_dead_keys_absent_when_value_is_none(self) -> None:
        registry = _registry_with_trapped_keys(dead_value=None)
        result = build_allowed_catalog_from_registry(
            registry, modules=["orderflow"], backtest_mode="precise",
        )
        names = {e["name"] for e in result.get("orderflow", [])}
        leaked = [k for k in DEAD_KEYS if k in names]
        assert not leaked, f"Dead TRAPPED keys leaked into catalog: {leaked}"

    def test_dead_keys_absent_even_when_value_is_not_none(self) -> None:
        """Gate must be unconditional — not merely a None-value skip. Proves
        this is a structural availability gate, not an accidental side effect
        of _should_skip_key's type filtering."""
        registry = _registry_with_trapped_keys(dead_value=42.0)
        result = build_allowed_catalog_from_registry(
            registry, modules=["orderflow"], backtest_mode="precise",
        )
        names = {e["name"] for e in result.get("orderflow", [])}
        leaked = [k for k in DEAD_KEYS if k in names]
        assert not leaked, f"Dead TRAPPED keys leaked into catalog despite non-None value: {leaked}"

    @pytest.mark.parametrize("key", DEAD_KEYS)
    def test_each_dead_key_individually_excluded(self, key: str) -> None:
        registry = _registry_with_trapped_keys(dead_value=None)
        result = build_allowed_catalog_from_registry(
            registry, modules=["orderflow"], backtest_mode="precise",
        )
        names = {e["name"] for e in result.get("orderflow", [])}
        assert key not in names

    def test_live_active_flags_untouched(self) -> None:
        """Regression guard: trapped_*_active_* on ALL TFs must remain live —
        the fix must not over-gate the ACTIVE family."""
        registry = _registry_with_trapped_keys(dead_value=None)
        result = build_allowed_catalog_from_registry(
            registry, modules=["orderflow"], backtest_mode="precise",
        )
        names = {e["name"] for e in result.get("orderflow", [])}
        assert "trapped_longs_active_4h" in names
        assert "trapped_shorts_active_1D" in names
        assert "trapped_longs_active_5m" in names

    def test_live_pct_severity_on_covered_tfs_untouched(self) -> None:
        """Regression guard: pct/severity on {5m, 15m, 1h} (TFs the snapshot
        history actually covers) must remain live — the fix is TF-scoped."""
        registry = _registry_with_trapped_keys(dead_value=None)
        result = build_allowed_catalog_from_registry(
            registry, modules=["orderflow"], backtest_mode="precise",
        )
        names = {e["name"] for e in result.get("orderflow", [])}
        assert "trapped_longs_count_pct_5m" in names
        assert "trapped_shorts_count_pct_15m" in names
        assert "trapped_volume_pct_1h" in names
        assert "trapped_severity_5m" in names


class TestTrappedSnapshotGapHelper:
    """Unit-level coverage of the gate helper itself."""

    def test_is_trapped_snapshot_gap_matches_dead_keys(self) -> None:
        from backend.generator.llm_designer.indicator_catalog import (
            _is_trapped_snapshot_gap,
        )

        for key in DEAD_KEYS:
            assert _is_trapped_snapshot_gap(key) is True, key

    def test_is_trapped_snapshot_gap_rejects_live_keys(self) -> None:
        from backend.generator.llm_designer.indicator_catalog import (
            _is_trapped_snapshot_gap,
        )

        for key in LIVE_KEYS:
            assert _is_trapped_snapshot_gap(key) is False, key

    def test_is_trapped_snapshot_gap_rejects_unrelated_keys(self) -> None:
        from backend.generator.llm_designer.indicator_catalog import (
            _is_trapped_snapshot_gap,
        )

        for key in ("delta_4h", "cvd_1D", "vwap_4h", "trapped_severity"):
            assert _is_trapped_snapshot_gap(key) is False, key
