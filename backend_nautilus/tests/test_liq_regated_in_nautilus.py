"""RED->GREEN: liq_* re-gated as unsupported in Nautilus screening (finding #3).

BUG: LiquidationActor.seed_events() has NO production caller (only tests) -> all
145 liq_* keys publish None in every Nautilus backtest, yet the generator gate
advertised liq_* as supported (_UNSUPPORTED_INDICATOR_PREFIXES = ()). This is the
same dead feed-seam that was honestly handled for NetPositionsActor.

FIX: restore "liq_" to the unsupported prefixes so the generator rejects liq_*
strategies in Nautilus screening.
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


def test_liq_indicator_is_flagged_unsupported() -> None:
    unsupported = find_unsupported_nautilus_indicators(_LIQ_YAML)
    assert any("liq_cascade_active" in u for u in unsupported), (
        f"liq_* must be gated as unsupported in Nautilus, got: {unsupported}"
    )


def test_supported_indicator_is_not_flagged() -> None:
    # Positive control: a genuinely supported OrderFlow key is NOT flagged.
    assert find_unsupported_nautilus_indicators(_CVD_YAML) == []
