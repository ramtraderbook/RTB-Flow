"""Unit tests for DeltaCalculator (legacy engine) — forensic audit fix (FIX-4).

An empty bar (total_vol == 0) must be labelled NEUTRAL, not SELLERS.
Byte-identical logic lives in backend_nautilus/indicators/orderflow/delta.py
— kept in sync.
"""
from __future__ import annotations

from backend.indicators.orderflow.delta import DeltaCalculator


class TestDeltaZeroVolumeNeutral:
    def test_zero_volume_bar_is_neutral(self):
        calc = DeltaCalculator()
        calc.close_period("5m", 0.0)
        ind = calc.get_all_indicators("5m")
        assert ind["delta_dominance_5m"] == "NEUTRAL", (
            f"Zero-volume bar must be NEUTRAL, got {ind['delta_dominance_5m']}"
        )
