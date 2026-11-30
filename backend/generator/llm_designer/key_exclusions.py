"""Enforce `indicator_filters.exclude`: excluded registry keys never reach the
prompt catalog and a generated strategy that references one is rejected.

Patterns are exact registry keys or `fnmatch` globs (e.g. `value_area_state_*`),
matched case-sensitively against the resolved key (`indicator` plus
`_{timeframe}` when present; dot-notation subfields use the base key).
"""
from __future__ import annotations

from fnmatch import fnmatchcase


def _resolved_key(condition: dict) -> str | None:
    indicator = condition.get("indicator")
    if not isinstance(indicator, str) or not indicator:
        return None
    base = indicator.split(".", 1)[0]
    timeframe = condition.get("timeframe")
    return f"{base}_{timeframe}" if timeframe else base


def _conditions(strategy: dict):
    for section in ("required_conditions", "exit_conditions"):
        for cond in strategy.get(section) or []:
            if isinstance(cond, dict):
                yield section, cond
    optional = strategy.get("optional_conditions") or {}
    if isinstance(optional, dict):
        for cond in optional.get("conditions") or []:
            if isinstance(cond, dict):
                yield "optional_conditions", cond
    # Structure-anchored stops/targets reference a raw key (no timeframe),
    # top-level or under exit_config, mirroring the strategy loader.
    exit_config = strategy.get("exit_config") or {}
    for name in ("stop_loss", "take_profit", "take_profit_2"):
        for label, holder in ((name, strategy), (f"exit_config.{name}", exit_config)):
            level = holder.get(name) if isinstance(holder, dict) else None
            if isinstance(level, dict) and level.get("indicator"):
                yield label, {"indicator": level["indicator"]}


def is_excluded(key: str, patterns) -> bool:
    return any(fnmatchcase(key, pattern) for pattern in (patterns or ()))


def validate_excluded_keys(strategy: dict, patterns) -> list[str]:
    """Return one error per condition whose resolved key matches an exclusion."""
    if not patterns:
        return []
    errors = []
    for section, cond in _conditions(strategy):
        key = _resolved_key(cond)
        if key and is_excluded(key, patterns):
            errors.append(f"{section}: indicator '{key}' is excluded by indicator_filters.exclude")
    return errors


def filter_catalog(catalog: dict, patterns) -> dict:
    """Drop excluded entries from a {module: [entry]} catalog view."""
    if not patterns:
        return catalog
    return {module: [e for e in entries if not is_excluded(str(e.get("name", "")), patterns)]
            for module, entries in catalog.items()}
