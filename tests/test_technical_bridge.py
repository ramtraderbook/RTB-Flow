"""Tests for the Módulo 3.3 (TechnicalIndicatorsActor) LLM bridge —
change: module-33-technical-audit-hardening (finding #10, HIGH-2).

Advertising the technical keys in semantic_catalog.yaml is NOT sufficient: the
LLM Generator's prompt catalog is built by build_allowed_catalog_from_registry()
EXCLUSIVELY from the legacy IndicatorRegistry. The technical keys are Nautilus-
only (never registered there), so without a bridge entry in
_NAUTILUS_ONLY_BRIDGE_NAMES + a `technical` mode entry in _MODULE_MODES the LLM
never offers them — the same mechanism used for VPIN / flow_ema / trade_velocity.

This is the load-bearing reachability check the dual-blind JD flagged as missing.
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
    _ADR0012_MASKED_KEYS,
    _MODULE_MODES,
    _NAUTILUS_ONLY_BRIDGE_NAMES,
    build_allowed_catalog_from_registry,
)
from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry
from backend.signals.semantic_validator import load_semantic_catalog

# Representative bridge keys spanning every technical family. ADR-0012 masked
# keys remain bridged but intentionally stay off the standard Generator menu.
REPRESENTATIVE_KEYS = ["rsi_5m", "atr_1h", "macd_5m", "ema_5m_20", "wma_5m_20",
                       "dmi_plus_4h", "roc_1D", "bb_5m_width", "keltner_4h_lower",
                       # change: indicator-debt — newly-bridged Módulo 3.3.1 keys
                       "adx_5m", "adx_1D", "macd_signal_5m", "macd_hist_1h"]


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
def registry_without_technical() -> IndicatorRegistry:
    registry = IndicatorRegistry()
    registry.register_module(StubModule("orderflow", {"delta_5m": 100.0}))
    registry.register_module(StubModule("general", {"vwap_session": 84000.0}))
    return registry


def test_module_modes_has_technical() -> None:
    assert "technical" in _MODULE_MODES, (
        "_MODULE_MODES must include 'technical' or the bridge merge skips every "
        "technical key (backtest_mode gate)."
    )


def test_bridge_has_representative_technical_keys() -> None:
    for key in REPRESENTATIVE_KEYS:
        assert _NAUTILUS_ONLY_BRIDGE_NAMES.get(key) == "technical", (
            f"'{key}' must be in _NAUTILUS_ONLY_BRIDGE_NAMES under module 'technical'."
        )


def test_technical_keys_present_in_prompt_catalog(
    registry_without_technical: IndicatorRegistry,
) -> None:
    result = build_allowed_catalog_from_registry(
        registry_without_technical,
        modules=["orderflow", "general", "technical"],
        backtest_mode="precise",
    )
    names = {e["name"] for e in result.get("technical", [])}
    for key in REPRESENTATIVE_KEYS:
        if key in _ADR0012_MASKED_KEYS:
            assert key not in names, (
                f"'{key}' is bridged for long-warmup runs but must stay off the "
                "standard 60-day Generator prompt because ADR-0012 masks it."
            )
            continue
        assert key in names, (
            f"'{key}' must appear in the LLM prompt catalog (technical bucket) "
            f"even though the legacy registry never registers it. Present: {sorted(names)}"
        )


def test_technical_keys_absent_when_module_not_requested(
    registry_without_technical: IndicatorRegistry,
) -> None:
    result = build_allowed_catalog_from_registry(
        registry_without_technical,
        modules=["orderflow", "general"],
        backtest_mode="precise",
    )
    all_names = {e["name"] for bucket in result.values() for e in bucket}
    for key in REPRESENTATIVE_KEYS:
        assert key not in all_names, (
            f"'{key}' must not appear when 'technical' is not in modules."
        )


def test_technical_keys_absent_when_legacy_engine(
    registry_without_technical: IndicatorRegistry,
) -> None:
    result = build_allowed_catalog_from_registry(
        registry_without_technical,
        modules=["orderflow", "general", "technical"],
        backtest_mode="fast",
        use_nautilus=False,
    )
    all_names = {e["name"] for bucket in result.values() for e in bucket}
    for key in REPRESENTATIVE_KEYS:
        assert key not in all_names, (
            f"'{key}' must NOT be offered when use_nautilus=False (Legacy engine "
            f"never computes technical keys)."
        )


def test_bridged_technical_names_are_subset_of_semantic_catalog() -> None:
    """Guardrail: every technical bridge name must exist in semantic_catalog.yaml
    (catalog↔bridge parity — no invented entries, and ema_1D_200 stays omitted)."""
    catalog_names = set(load_semantic_catalog().keys())
    technical_bridge = {
        n for n, m in _NAUTILUS_ONLY_BRIDGE_NAMES.items() if m == "technical"
    }
    assert technical_bridge, "expected technical entries in the bridge"
    missing = sorted(technical_bridge - catalog_names)
    assert not missing, f"bridge names absent from semantic_catalog.yaml: {missing}"
    assert "ema_1D_200" not in technical_bridge, (
        "ema_1D_200 is genuinely never-init (finding #7) — must not be bridged."
    )
