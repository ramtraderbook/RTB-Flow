"""Pure helpers for interpreting the mandatory roles of strategy conditions."""
from __future__ import annotations


def effectively_required_conditions(strategy_dict: object) -> list[dict] | None:
    """Return mandatory conditions in source order, or None for malformed structure.

    An optional condition is individually mandatory only if every selection of at
    least min_required optional slots includes that slot. Missing sections are empty.
    This function does not validate indicator names or mutate the supplied strategy.
    """
    if not isinstance(strategy_dict, dict):
        return None
    required = strategy_dict.get('required_conditions', [])
    optional = strategy_dict.get('optional_conditions', {})
    if not isinstance(required, list) or not all(isinstance(c, dict) for c in required):
        return None
    if not isinstance(optional, dict):
        return None
    conditions = optional.get('conditions', [])
    minimum = optional.get('min_required', 0)
    if (not isinstance(conditions, list) or not all(isinstance(c, dict) for c in conditions)
            or type(minimum) is not int or minimum < 0 or minimum > len(conditions)):
        return None
    return list(required) + (list(conditions) if minimum > len(conditions) - 1 else [])
