"""Tests for the PROMPT 9 audit RONDA 2 fixes.

Covers:
  H-1  ADR-0012 masked technical keys are silent-dead (blocked + off the LLM menu)
  L-2  heatmap_/passive_levels_ blocked module-agnostically
  M-3  combinator sweep_direction emits BOTH the directional condition AND its
       sweep_detected prerequisite (was dropping the direction)
  M-2  positioning_squeeze_continuation archetype no longer coaches dead-by-value
       (ALIGNED_LONG) nor a gate-blocked key (pulling_dominant)
"""
from __future__ import annotations

from backend.generator.nautilus_indicator_gate import is_cribado_supported
from backend.generator.llm_designer.indicator_catalog import (
    _ADR0012_MASKED_KEYS,
    _NAUTILUS_ONLY_BRIDGE_NAMES,
)


# ── H-1: ADR-0012 masked technical keys ──────────────────────────────────────

_ADR0012_KEYS = ["ema_4h_200", "ema_1D_50", "ema_1D_200", "macd_1D",
                 "macd_signal_1D", "macd_hist_1D", "adx_1D"]


def test_adr0012_masked_keys_blocked_by_gate():
    for k in _ADR0012_KEYS:
        assert is_cribado_supported("technical", k) is False, f"{k} must be blocked"
        # module-agnostic: a mislabel doesn't slip them past
        assert is_cribado_supported("general", k) is False, f"{k} mislabeled must be blocked"


def test_convergent_lowtf_technical_keys_still_allowed():
    # Low-TF long-period MAs converge within the 60d warmup — must stay usable.
    for k in ["ema_5m_200", "ema_1h_200", "ema_1h_50", "macd_5m", "macd_15m",
              "adx_5m", "adx_4h", "rsi_1D", "stoch_1D_k"]:
        assert is_cribado_supported("technical", k) is True, f"{k} must stay allowed"


def test_masked_keys_excluded_from_llm_bridge_menu():
    # The 6 (+ema_1D_200 already out) masked keys stay documented in the dict but
    # are skipped at bridge-merge time, so they never reach the LLM prompt menu.
    assert _ADR0012_MASKED_KEYS <= set(_NAUTILUS_ONLY_BRIDGE_NAMES)
    assert "ema_1D_200" not in _NAUTILUS_ONLY_BRIDGE_NAMES  # never was


# ── L-2: heatmap_/passive_levels_ mislabel gap ───────────────────────────────

def test_unported_families_blocked_regardless_of_module():
    for k in ["heatmap_data", "passive_levels_bid", "passive_levels_ask"]:
        assert is_cribado_supported("depth", k) is False
        assert is_cribado_supported("general", k) is False  # mislabel caught


# ── M-3: combinator sweep emits both conditions ──────────────────────────────

def test_condition_from_ind_emits_primary_and_paired():
    from backend.generator.combinator import StrategyCombinator
    combinator = StrategyCombinator()
    sweep = next(e for e in combinator._catalog if e["name"] == "sweep_direction")
    conds = combinator._condition_from_ind(sweep, "LONG")
    inds = {c["indicator"]: c for c in conds}
    assert "sweep_direction" in inds, "primary directional condition must be emitted"
    assert "sweep_detected" in inds, "paired prerequisite must be emitted"
    # LONG resolves the direction to UP
    assert inds["sweep_direction"]["value"] == "UP"


def test_condition_from_ind_plain_indicator_returns_single():
    from backend.generator.combinator import StrategyCombinator
    combinator = StrategyCombinator()
    plain = next(e for e in combinator._catalog
                 if e["name"] != "sweep_direction" and not e.get("paired_conditions"))
    conds = combinator._condition_from_ind(plain, "LONG")
    assert isinstance(conds, list) and len(conds) == 1


# ── M-2: archetype no longer coaches dead keys/values ────────────────────────

def test_squeeze_archetype_examples_are_live():
    from backend.generator.llm_designer.archetypes import get_archetype
    arch = get_archetype("positioning_squeeze_continuation")
    examples = list(arch.example_required_indicators or []) + list(
        arch.example_optional_indicators or [])
    for ex in examples:
        # no gate-blocked indicators coached
        assert is_cribado_supported(ex.get("module", ""), ex.get("indicator", "")), (
            f"archetype coaches gate-blocked {ex.get('indicator')}"
        )
        # the fixed dead-by-value must be gone
        assert ex.get("value") != "ALIGNED_LONG"
        assert ex.get("indicator") != "pulling_dominant"
