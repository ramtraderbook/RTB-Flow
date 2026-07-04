"""Unit tests for CVDCalculator (legacy engine) — forensic audit fix (FIX-1).

get_direction must be sign-correct: the 0.1% deadband must be an ABSOLUTE
band on the magnitude of change, not a multiplicative factor on the raw
(possibly negative) reference value. Byte-identical logic lives in
backend_nautilus/indicators/orderflow/cvd.py — kept in sync.
"""
from __future__ import annotations

from backend.indicators.orderflow.cvd import CVDCalculator


class TestGetDirectionSignCorrectness:
    def test_negative_cvd_flat_is_not_rising(self):
        """Negative CVD baseline + tiny further decline must NOT be RISING."""
        calc = CVDCalculator()
        calc._history["5m"].append({"timestamp": 0.0, "cvd_value": -100.0, "price": 68000.0})
        calc._history["5m"].append({"timestamp": 300.0, "cvd_value": -100.05, "price": 68000.0})

        direction = calc.get_direction("5m")
        assert direction != "RISING", (
            f"BUG: negative CVD flat/slightly-falling mislabelled RISING (got {direction})"
        )
        assert direction in ("FLAT", "FALLING")

    def test_negative_cvd_falling_is_falling(self):
        calc = CVDCalculator()
        calc._history["5m"].append({"timestamp": 0.0, "cvd_value": -100.0, "price": 68000.0})
        calc._history["5m"].append({"timestamp": 300.0, "cvd_value": -105.0, "price": 68000.0})

        assert calc.get_direction("5m") == "FALLING"

    def test_positive_cvd_rising_no_regression(self):
        calc = CVDCalculator()
        calc._history["5m"].append({"timestamp": 0.0, "cvd_value": 100.0, "price": 68000.0})
        calc._history["5m"].append({"timestamp": 300.0, "cvd_value": 100.2, "price": 68000.0})

        assert calc.get_direction("5m") == "RISING"

    def test_positive_cvd_flat_still_flat(self):
        calc = CVDCalculator()
        calc._history["5m"].append({"timestamp": 0.0, "cvd_value": 100.0, "price": 68000.0})
        calc._history["5m"].append({"timestamp": 300.0, "cvd_value": 100.02, "price": 68000.0})

        assert calc.get_direction("5m") == "FLAT"
