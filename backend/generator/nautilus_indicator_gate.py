"""
Gate: detect indicators unsupported by Nautilus Cribado (screening cache).

Cribado has no depth feed. Depth actors, including ported SCREENING-only
actors, require fresh Replay and are not promotable by virtue of that Replay.
Reject depth keys even when their declared module is incorrect. This screening
gate does not govern independent Replay or live catalogs.

Also blocked (always-None even though their actor is ported):
  - refreshing_*  (ADR-0011: StackingActor publishes these as None forever)
  - funding_* / next_funding_*  (FundingActor seed seam never called in Cribado;
    module=="general" so a module-only gate never caught them — the silent-dead
    footgun that re-entered via the runtime catalog).

liq_* stays SUPPORTED (LiquidationActor feeds recorded forceOrder via a sim-time
as-of cursor — no longer always-None).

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

# Cribado has no depth feed, including for ported actors.
_DEPTH_MODULE: str = "depth"

# Ported depth families are also blocked when their module is mislabeled.
# NOTE: wall keys are bid_walls/ask_walls/bid_wall_count/nearest_*_wall — matched
# by the substring "wall", not a prefix.
_PORTED_DEPTH_PREFIXES: tuple[str, ...] = ("dom_", "stacking_", "sat_on", "exhaustion_")

# Indicator-name prefixes that are ALWAYS unsupported/dead in Cribado, blocked
# REGARDLESS of the declared module (closes the module-mislabel bypass). Covers
# the unported 3.2 families + always-None keys (refreshing_/funding_).
_DEAD_INDICATOR_PREFIXES: tuple[str, ...] = (
    "pulling_", "spoofing_", "layering_", "flipping_", "channeling_",
    "lthttf_", "ob_depth_", "passive_absorption_", "pay_up", "pay_down",
    "pay_movement_", "refreshing_", "funding_", "next_funding_",
    # Legacy wall-persistence keys: NO Nautilus producer (backend/indicators/depth/
    # module.py publishes persistent_*/nearest_persistent_*; no backend_nautilus
    # counterpart). Blocked module-agnostically so a mislabel="general" can't slip
    # them past. Safe as global prefixes — no live key starts with either (the live
    # wall keys are nearest_bid_wall/nearest_ask_wall, which don't match).
    "persistent_", "nearest_persistent",
    # Módulo 3.2 sin actor Nautilus (coverage_matrix.py "unsupported"). Faltaban en
    # el dead-list: bajo module=="depth" ya caían fail-closed, pero un mislabel
    # module="general" (ej. heatmap_data) los bypasseaba (L-2).
    "heatmap_", "passive_levels_",
)

# Keys that live INSIDE an otherwise-PORTED depth family but are always-None in
# Cribado (the Nautilus actor publishes None, or does not publish them at all).
# Without these, the broad ported-family allowlist below (dom_/sat_on/"wall")
# would wrongly ADMIT them, re-opening the silent-dead footgun. Blocked
# module-agnostically (a dead key mislabeled module="general" is still caught).
#   - dom_best_bid/dom_spread/dom_spread_ticks: DepthSnapshotActor _UNRECOVERABLE_KEYS
#     (raw top-of-book not recoverable from $100 buckets) — depth_actor.py:43.
#     NOTE: dom_best_ask/dom_mid_price are only CONDITIONALLY None (empty book /
#     no mark tick) and generally live, so they are NOT blocked.
#   - sat_on_bid_price/sat_on_offer_price: StackingActor publishes only the boolean
#     sat_on_bid/sat_on_offer, never the *_price legacy variants — stacking_actor.py:335.
# (persistent_*_walls_count are handled by the "persistent_" dead prefix above.)
_ALWAYS_NONE_DEPTH_EXACT: frozenset[str] = frozenset({
    "dom_best_bid",
    "sat_on_bid_price",
    "sat_on_offer_price",
})
_ALWAYS_NONE_DEPTH_PREFIXES: tuple[str, ...] = ("dom_spread",)  # dom_spread, dom_spread_ticks

# Módulo 3.3 Technical: high-TF recursive keys MASKED por el gate de convergencia
# ADR-0012 — always-None en el cache Cribado de 60d (ema_200=600 barras=100d@4h,
# ema_50=150=150d@1D, macd/adx=78-87 barras@1D exceden el warmup). coverage_matrix.py
# las lista MASKED; una estrategia que las use valida pero muere signal-dead. Se
# bloquean acá para el path manual/AUTO además de sacarlas del bridge del LLM (H-1).
# NOTA: en minúscula — _is_unsupported hace .lower() sobre el indicador, y el
# sufijo TF "1D" pasa a "1d". (Comparado con _ADR0012_MASKED_KEYS de
# indicator_catalog.py, que matchea las keys del bridge SIN lowercasear → allá van
# en mayúscula "1D".)
_ALWAYS_NONE_TECHNICAL_EXACT: frozenset[str] = frozenset({
    "ema_4h_200", "ema_1d_50", "ema_1d_200", "macd_1d",
    "macd_signal_1d", "macd_hist_1d", "adx_1d",
})

# ChangepointActor (BOCPD): las keys se gatean a None hasta CHANGEPOINT_CONVERGE_BARS
# (=250) barras del TF (changepoint.py). En 1D eso es 250 días — muy por encima del
# warmup de 60d del cache Cribado → changepoint_*_1D quedan MASKED (always-None). Los
# TFs bajos convergen dentro del cache (4h≈42d < 60d), así que solo se bloquean las 1D.
# Están en semantic_catalog (alcanzables por manual) pero NO en el bridge del LLM, así
# que este gate cubre el path manual/AUTO/CLI. Minúscula (el gate hace .lower()).
_ALWAYS_NONE_CHANGEPOINT_EXACT: frozenset[str] = frozenset({
    "changepoint_prob_1d", "changepoint_detected_1d", "changepoint_run_length_1d",
})


def _is_ported_depth(indicator: str) -> bool:
    """True when a depth-family indicator is one of the ported SCREENING families."""
    ind = (indicator or "").strip().lower()
    if any(ind.startswith(p) for p in _PORTED_DEPTH_PREFIXES):
        return True
    # Wall family: bid_walls / ask_walls / bid_wall_count / nearest_bid_wall / walls_*
    if "wall" in ind:
        return True
    return False


def _is_unsupported(module: str, indicator: str) -> bool:
    """Return True when module+indicator is not supported by Nautilus Cribado actors.

    Key-name based (not module-only) so a dead depth key mislabeled module="general"
    is still caught, as is a ported depth key under module="depth".
    """
    ind = (indicator or "").strip().lower()

    # 1. Known-dead families: block by NAME regardless of the declared module.
    if any(ind.startswith(p) for p in _DEAD_INDICATOR_PREFIXES):
        return True

    # 1b. Always-None keys INSIDE a ported depth family (must be checked before the
    # ported-family allowlist, and module-agnostically to catch mislabels).
    if ind in _ALWAYS_NONE_DEPTH_EXACT or any(
        ind.startswith(p) for p in _ALWAYS_NONE_DEPTH_PREFIXES
    ):
        return True

    # 1c. Módulo 3.3 technical keys MASKED por ADR-0012 (always-None en cache 60d).
    if ind in _ALWAYS_NONE_TECHNICAL_EXACT:
        return True

    # 1d. ChangepointActor 1D MASKED por convergencia BOCPD (250 barras=250d@1D > 60d).
    if ind in _ALWAYS_NONE_CHANGEPOINT_EXACT:
        return True

    # Cribado has no depth feed, including for the ported bucketed families.
    return (module or "").strip().lower() == _DEPTH_MODULE or _is_ported_depth(indicator)


def is_cribado_supported(module: str, indicator: str) -> bool:
    """Public helper: True when (module, indicator) IS supported by Nautilus Cribado.

    Inverse of the internal `_is_unsupported`. Single source of truth so callers
    (e.g. the combinator pool filter) decide depth availability the SAME way the
    YAML gate does — depth families and always-None keys are not supported.
    """
    return not _is_unsupported(module, indicator)


def _iter_condition_refs(yaml_dict: dict) -> list[tuple[str, str]]:
    """Yield (module, indicator) pairs from all condition blocks in a strategy dict."""
    refs: list[tuple[str, str]] = []

    def _add(block: dict, *, literal: bool = False) -> None:
        mod = (block.get("module") or "").strip()
        ind = block.get("indicator") or ""
        if not isinstance(ind, str):
            ind = ""
        if not literal:
            ind = ind.split(".", 1)[0]
            tf = block.get("timeframe")
            if ind and tf:
                ind = f"{ind}_{tf}"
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

    # stop_loss (single dict with optional module+indicator). L-4: gatear también
    # cuando trae 'indicator' sin 'module' — los checks dead-prefix son
    # name-based, así que un exit con indicador muerto sin module ya no bypassea.
    sl = yaml_dict.get("stop_loss")
    if isinstance(sl, dict) and (sl.get("module") or sl.get("indicator")):
        _add(sl, literal=True)

    exit_config = yaml_dict.get("exit_config")
    if isinstance(exit_config, dict):
        for key in ("stop_loss", "take_profit", "take_profit_2"):
            nested = exit_config.get(key)
            if isinstance(nested, dict) and (nested.get("module") or nested.get("indicator")):
                _add(nested, literal=True)

    # take_profit / take_profit_2 (single dicts, rarely have module+indicator but check anyway)
    for tp_key in ("take_profit", "take_profit_2"):
        tp = yaml_dict.get(tp_key)
        if isinstance(tp, dict) and (tp.get("module") or tp.get("indicator")):
            _add(tp, literal=True)

    return refs


def find_unsupported_nautilus_indicators(yaml_content: str, max_warmup_days: float | None = None) -> list[str]:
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
        days = None
        if max_warmup_days is not None:
            from backend.generator.indicator_warmup import required_warmup_days
            days = required_warmup_days(indicator)
        if _is_unsupported(module, indicator) or (days is not None and days > max_warmup_days):
            key = f"{module}.{indicator}" if indicator else module
            seen.add(key)

    return sorted(seen)


def build_unsupported_error_message(unsupported: list[str], max_warmup_days: float | None = None) -> str:
    """Build a human-readable error message for unsupported Nautilus screening indicators.

    Args:
        unsupported: Non-empty list of "module.indicator" strings.

    Returns:
        Multi-line message naming the offenders and explaining the fix.
    """
    if max_warmup_days is not None:
        from backend.generator.indicator_warmup import required_warmup_days
        details = []
        for item in unsupported:
            key = item.split('.', 1)[-1]
            days = required_warmup_days(key)
            if days is not None and days > max_warmup_days:
                details.append(f"{key} requiere {days:g} días; hay {max_warmup_days:g} días disponibles.")
        if details:
            return "\n".join(details) + "\n" + build_unsupported_error_message(unsupported)
    indicator_lines = "\n".join(f"  - {s}" for s in unsupported)
    return (
        "This strategy references indicators not supported by Nautilus Cribado (screening cache):\n"
        f"{indicator_lines}\n"
        "Cribado has no depth feed. Ported depth keys require fresh Replay and "
        "remain SCREENING-only, non-promotable. Other keys are unsupported or "
        "masked (including funding and high-timeframe convergence masks).\n"
        "Remove the unsupported conditions from the strategy.\n"
        "See docs/BACKTEST_INDICATOR_TIERS.md for the full tier list."
    )
