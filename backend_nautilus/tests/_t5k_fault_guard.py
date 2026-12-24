"""Shared assertion that live intrabar protection tests end without a fault.

Every protection harness registers the strategies it builds here.  Unless a
test deliberately injects a defect (marked ``allows_protection_fault``), an
autouse fixture fails the test when the protection owner recorded any swallowed
fault, so a regression cannot hide behind the fault guard.
"""
from __future__ import annotations

from typing import Any

import pytest

_TRACKED_STRATEGIES: list[Any] = []


def track_strategy(strategy: Any) -> None:
    if strategy is not None and strategy not in _TRACKED_STRATEGIES:
        _TRACKED_STRATEGIES.append(strategy)


def forget_strategy(strategy: Any) -> None:
    try:
        _TRACKED_STRATEGIES.remove(strategy)
    except ValueError:
        pass


def clear_tracked() -> None:
    _TRACKED_STRATEGIES.clear()


def assert_no_swallowed_fault(target: Any) -> None:
    """Fail when a strategy/owner recorded a protection fault."""
    if target is None:
        return
    owner = target
    if not hasattr(owner, "classification"):
        owner = getattr(target, "__dict__", {}).get("_intrabar_protection_owner")
    if owner is None:
        return
    faults = list(getattr(owner, "faults", []) or [])
    count = int(getattr(owner, "fault_count", len(faults)) or 0)
    detail = [(type(f).__name__, str(f)[:120]) for f in faults]
    assert count == 0 and not faults, (
        f"protection test ended with {max(count, len(faults))} swallowed "
        f"protection fault(s): {detail or getattr(owner, 'last_fault', None)}"
    )


@pytest.fixture(autouse=True)
def _t5k_no_swallowed_protection_faults(request):
    clear_tracked()
    yield
    try:
        if request.node.get_closest_marker("allows_protection_fault"):
            return
        for strategy in list(_TRACKED_STRATEGIES):
            assert_no_swallowed_fault(strategy)
    finally:
        clear_tracked()
