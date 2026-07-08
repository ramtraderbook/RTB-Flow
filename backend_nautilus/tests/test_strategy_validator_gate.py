"""FIX 1 + FIX 5 — canonical validator: entry-gate + module-name guards.

FIX 1 (always-fire hole): a strategy with NO effective entry gate —
``required_conditions`` empty AND (no ``optional_conditions`` OR
``min_required == 0``) — is vacuously true on BOTH gates and would fire every
cycle with zero signal basis. The canonical validator must REJECT it at the
source (guards both /validate-yaml AND the CLI loader). The two legit cases must
stay valid:
  (a) empty required + min_required >= 1 (a real N-of-M gate)
  (b) NON-empty required + min_required 0 (required IS the gate; a booster).

FIX 5 (typo masking): an unknown/typo'd module NAME (e.g. "geenral") is
indistinguishable from a genuinely-inactive module — an OPTIONAL condition on it
silently degrades to False (A-LOW2). The validator must reject an unknown module
NAME loudly at load. This is module-NAME validity, NOT module ACTIVE-for-this-run.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend_nautilus.signals.strategy_loader import (
    load_strategies,
    parse_strategy_dict,
)
from backend_nautilus.signals.strategy_validator import (
    KNOWN_MODULES,
    StrategyValidationError,
    validate_and_normalize_strategy,
)


_PROJECT_ROOT = Path(__file__).parent.parent.parent
_REAL_STRATEGIES_DIR = _PROJECT_ROOT / "backend" / "signals" / "strategies"


def _validate(d: dict) -> None:
    """Parse + validate a raw strategy dict. Raises StrategyValidationError on
    a structural config error (the loader's exact fail-closed path)."""
    parsed = parse_strategy_dict(d, source=d.get("name", "?"))
    validate_and_normalize_strategy(parsed, d, source=d.get("name", "?"))


def _cond(module: str = "general", indicator: str = "ohlcv_close") -> dict:
    return {
        "module": module,
        "indicator": indicator,
        "operator": ">",
        "value": 1.0,
        "description": "d",
    }


_STOP_LOSS = {"type": "fixed_pct", "value": 0.5}


# ── FIX 1: entry-gate ────────────────────────────────────────────────────────

def test_fix1_empty_required_min0_optional_rejected():
    """always-fire hole: empty required + optional min_required=0 → REJECTED."""
    d = {
        "name": "always_fire",
        "direction": "LONG",
        "required_conditions": [],
        "optional_conditions": {"min_required": 0, "conditions": [_cond()]},
        "stop_loss": _STOP_LOSS,
    }
    with pytest.raises(StrategyValidationError, match="gate de entrada"):
        _validate(d)


def test_fix1_empty_required_no_optional_rejected():
    """empty required + no optional → REJECTED (sin condiciones)."""
    d = {
        "name": "no_conditions",
        "direction": "LONG",
        "required_conditions": [],
        "stop_loss": _STOP_LOSS,
    }
    with pytest.raises(StrategyValidationError, match="sin condiciones"):
        _validate(d)


def test_fix1_empty_required_min1_optional_is_valid():
    """LEGIT (a): empty required + min_required>=1 → VALID (real N-of-M gate)."""
    d = {
        "name": "n_of_m",
        "direction": "LONG",
        "required_conditions": [],
        "optional_conditions": {"min_required": 1, "conditions": [_cond()]},
        "stop_loss": _STOP_LOSS,
    }
    _validate(d)  # must not raise


def test_fix1_nonempty_required_min0_is_valid():
    """LEGIT (b): NON-empty required + min_required 0 → VALID (required is gate)."""
    d = {
        "name": "booster",
        "direction": "LONG",
        "required_conditions": [_cond()],
        "optional_conditions": {"min_required": 0, "conditions": [_cond(indicator="vwap_session")]},
        "stop_loss": _STOP_LOSS,
    }
    _validate(d)  # must not raise


# ── FIX 5: module-name typo guard ────────────────────────────────────────────

def test_fix5_typo_module_name_rejected():
    """A condition on a typo'd module NAME ('geenral') → REJECTED."""
    d = {
        "name": "typo_mod",
        "direction": "LONG",
        "required_conditions": [_cond(module="geenral")],
        "stop_loss": _STOP_LOSS,
    }
    with pytest.raises(StrategyValidationError, match="desconocido"):
        _validate(d)


def test_fix5_typo_module_name_in_optional_rejected():
    """A typo'd module on an OPTIONAL condition is also rejected (the exact case
    A-LOW2 would otherwise mask as a silent False)."""
    d = {
        "name": "typo_opt",
        "direction": "LONG",
        "required_conditions": [_cond()],
        "optional_conditions": {
            "min_required": 1,
            "conditions": [_cond(module="orderfow")],  # typo of orderflow
        },
        "stop_loss": _STOP_LOSS,
    }
    with pytest.raises(StrategyValidationError, match="desconocido"):
        _validate(d)


@pytest.mark.parametrize("module", sorted(KNOWN_MODULES))
def test_fix5_valid_module_names_pass(module):
    """Every KNOWN module name (general/orderflow/technical/depth) passes the
    NAME check — including 'depth' (name-valid regardless of per-run activity)."""
    d = {
        "name": f"mod_{module}",
        "direction": "LONG",
        "required_conditions": [_cond(module=module)],
        "stop_loss": _STOP_LOSS,
    }
    _validate(d)  # must not raise


def test_fix5_known_modules_are_the_canonical_set():
    assert KNOWN_MODULES == frozenset({"general", "orderflow", "technical", "depth"})


# ── Regression: every real YAML still loads (FIX 1 & FIX 5 must not reject one) ─

def test_all_real_yamls_still_load():
    """CRITICAL: all real strategy YAMLs must load with zero rejections after
    FIX 1 and FIX 5 (no real strategy is an always-fire or has a typo'd module)."""
    if not _REAL_STRATEGIES_DIR.is_dir():
        pytest.skip("real strategies dir not present in this checkout")
    yaml_files = sorted(_REAL_STRATEGIES_DIR.glob("*.yaml")) + sorted(
        _REAL_STRATEGIES_DIR.glob("*.yml")
    )
    assert yaml_files, "expected real strategy YAMLs on disk"
    loaded = load_strategies(str(_REAL_STRATEGIES_DIR))
    assert len(loaded) == len(yaml_files), (
        f"expected all {len(yaml_files)} real YAMLs to load, got {len(loaded)}: "
        f"{sorted(loaded)}"
    )
