"""
Gate: detect indicators unsupported by Nautilus Cribado (screening cache).

Nautilus Cribado runs 22 actors covering Module 3.0 (General) + 3.1 (OrderFlow)
+ 3.3 (Technical). It does NOT include:
  - Module 3.2 Depth indicators (dom_*, pulling_*, stacking_*, walls_*, lthttf_*,
    spoofing_*, layering_*, flipping_*, etc.)

  - liq_* liquidation indicators: LiquidationActor is ported, but its forceOrder
    feed seam is NOT wired in Nautilus (seed_events() has no production caller —
    only tests), so all 145 liq_* keys publish None in every backtest. Wiring the
    real feed with sim-time as-of ordering is a validated follow-up (finding #3).

Strategies referencing unsupported indicators would produce empty/zero signals
silently and mislead the user. This gate names them explicitly.

Usage:
    from backend.generator.nautilus_indicator_gate import find_unsupported_nautilus_indicators
    issues = find_unsupported_nautilus_indicators(yaml_content)
    if issues:
        raise ValueError(f"Unsupported indicators for Nautilus screening: {issues}")
"""

from __future__ import annotations

import yaml as _yaml

# Module 3.2 Depth: not published by any Nautilus Cribado actor (Tier 3 — deuda técnica).
# All conditions with module="depth" are blocked.
_UNSUPPORTED_MODULE: str = "depth"

# liq_* re-gated: LiquidationActor is ported but its forceOrder feed seam is not
# wired (seed_events never called in production) -> publishes None in Nautilus
# screening. Mirror the NetPositionsActor honesty (finding #3).
_UNSUPPORTED_INDICATOR_PREFIXES: tuple[str, ...] = ("liq_",)


def _is_unsupported(module: str, indicator: str) -> bool:
    """Return True when module+indicator is not supported by Nautilus Cribado actors."""
    module_lower = (module or "").strip().lower()
    if module_lower == _UNSUPPORTED_MODULE:
        return True
    for prefix in _UNSUPPORTED_INDICATOR_PREFIXES:
        if (indicator or "").startswith(prefix):
            return True
    return False


def _iter_condition_refs(yaml_dict: dict) -> list[tuple[str, str]]:
    """Yield (module, indicator) pairs from all condition blocks in a strategy dict."""
    refs: list[tuple[str, str]] = []

    def _add(block: dict) -> None:
        mod = (block.get("module") or "").strip()
        ind = (block.get("indicator") or "").strip()
        if mod or ind:
            refs.append((mod, ind))

    # required_conditions (list)
    for cond in yaml_dict.get("required_conditions") or []:
        if isinstance(cond, dict):
            _add(cond)

    # optional_conditions.conditions (list)
    opt = yaml_dict.get("optional_conditions") or {}
    if isinstance(opt, dict):
        for cond in opt.get("conditions") or []:
            if isinstance(cond, dict):
                _add(cond)

    # exit_conditions (list)
    for cond in yaml_dict.get("exit_conditions") or []:
        if isinstance(cond, dict):
            _add(cond)

    # stop_loss (single dict with optional module+indicator)
    sl = yaml_dict.get("stop_loss")
    if isinstance(sl, dict) and sl.get("module"):
        _add(sl)

    # take_profit / take_profit_2 (single dicts, rarely have module+indicator but check anyway)
    for tp_key in ("take_profit", "take_profit_2"):
        tp = yaml_dict.get(tp_key)
        if isinstance(tp, dict) and tp.get("module"):
            _add(tp)

    return refs


def find_unsupported_nautilus_indicators(yaml_content: str) -> list[str]:
    """Parse strategy YAML and return "module.indicator" strings unsupported by Nautilus Cribado.

    Returns an empty list when all referenced indicators are supported.
    Returns a non-empty list when any unsupported indicator is found; each entry has the form
    "module.indicator" for unsupported depth conditions.

    Args:
        yaml_content: Raw YAML text of a strategy file.

    Returns:
        Sorted list of unsupported "module.indicator" strings; empty means OK.
    """
    try:
        yaml_dict = _yaml.safe_load(yaml_content) or {}
    except Exception:
        # Malformed YAML — let the YAML validator catch it; gate passes.
        return []

    if not isinstance(yaml_dict, dict):
        return []

    seen: set[str] = set()
    for module, indicator in _iter_condition_refs(yaml_dict):
        if _is_unsupported(module, indicator):
            key = f"{module}.{indicator}" if indicator else module
            seen.add(key)

    return sorted(seen)


def build_unsupported_error_message(unsupported: list[str]) -> str:
    """Build a human-readable error message for unsupported Nautilus screening indicators.

    Args:
        unsupported: Non-empty list of "module.indicator" strings.

    Returns:
        Multi-line message naming the offenders and explaining the fix.
    """
    indicator_lines = "\n".join(f"  - {s}" for s in unsupported)
    return (
        "This strategy references indicators not supported by Nautilus Cribado (screening cache):\n"
        f"{indicator_lines}\n"
        "Depth indicators (Tier 3) are not published by the Nautilus Cribado actors.\n"
        "Results would be empty/misleading.\n"
        "Remove the unsupported conditions from the strategy.\n"
        "See docs/BACKTEST_INDICATOR_TIERS.md for the full tier list."
    )
