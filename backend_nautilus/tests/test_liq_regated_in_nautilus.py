"""liq_* un-gated as supported in Nautilus screening (liq-backtest-seeding).

BACKGROUND: `LiquidationActor.seed_events()` had no production caller (only
tests) -> all 145 liq_* keys published None in every Nautilus backtest, yet
`nautilus_indicator_gate.py` advertised liq_* as supported. That gap was
temporarily closed by re-gating liq_* as unsupported (finding #3).

FIX (this change): `LiquidationActor` now feeds recorded forceOrder events
via a sim-time as-of cursor (`_drain_up_to()`, called on every
`on_trade_tick` before publish — no lookahead). liq_* is genuinely wired now,
so it is un-gated again: the generator MUST accept liq_* strategies for
Nautilus screening.
"""
from __future__ import annotations

from backend.generator.nautilus_indicator_gate import (
    find_unsupported_nautilus_indicators,
)

_LIQ_YAML = """
name: liq_cascade_probe
required_conditions:
  - module: orderflow
    indicator: liq_cascade_active
    operator: "=="
    value: true
"""

_CVD_YAML = """
name: cvd_probe
required_conditions:
  - module: orderflow
    indicator: cvd_5m
    operator: ">"
    value: 0
"""


def test_liq_indicator_is_not_flagged_unsupported() -> None:
    unsupported = find_unsupported_nautilus_indicators(_LIQ_YAML)
    assert not any("liq_cascade_active" in u for u in unsupported), (
        f"liq_* is fed via the as-of cursor and must be un-gated in Nautilus, "
        f"got flagged as unsupported: {unsupported}"
    )


def test_supported_indicator_is_not_flagged() -> None:
    # Positive control: a genuinely supported OrderFlow key is NOT flagged.
    assert find_unsupported_nautilus_indicators(_CVD_YAML) == []
