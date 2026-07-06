"""Absorption forensic-audit finding #1 (regression lock).

`absorption_fade_long/short` require `depth.passive_absorption_active`, which is
NOT ported to canonical Nautilus (PassiveAbsorptionDetector is Legacy-only and
wall-clock-driven). Running them in Nautilus screening must FAIL LOUD, not
silently produce 0 trades.

This locks the behavior of the Nautilus indicator gate: it must flag the depth
passive-absorption condition so the Generator/screening path rejects the strategy
with a clear message.
"""
from __future__ import annotations

from pathlib import Path

from backend.generator.nautilus_indicator_gate import find_unsupported_nautilus_indicators

_STRATEGIES = Path(__file__).resolve().parents[1] / "backend" / "signals" / "strategies"


def _load(name: str) -> str:
    return (_STRATEGIES / name).read_text(encoding="utf-8")


def test_absorption_fade_long_flagged_unsupported() -> None:
    unsupported = find_unsupported_nautilus_indicators(_load("absorption_fade_long.yaml"))
    assert any("passive_absorption_active" in u for u in unsupported), (
        f"absorption_fade_long must be flagged for depth.passive_absorption_active; got {unsupported}"
    )


def test_absorption_fade_short_flagged_unsupported() -> None:
    unsupported = find_unsupported_nautilus_indicators(_load("absorption_fade_short.yaml"))
    assert any("passive_absorption_active" in u for u in unsupported), (
        f"absorption_fade_short must be flagged for depth.passive_absorption_active; got {unsupported}"
    )


def test_pure_aggressive_absorption_condition_is_supported() -> None:
    # A trade-based absorption condition (module=orderflow) must NOT be flagged.
    yaml_ok = (
        "required_conditions:\n"
        "  - module: orderflow\n"
        "    indicator: absorption_buy_5m\n"
        "    operator: '=='\n"
        "    value: true\n"
    )
    assert find_unsupported_nautilus_indicators(yaml_ok) == []
