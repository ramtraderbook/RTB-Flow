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

    def test_negative_cvd_rising_is_rising(self):
        """Negative CVD genuinely moving TOWARD zero (rising) must be RISING."""
        calc = CVDCalculator()
        calc._history["5m"].append({"timestamp": 0.0, "cvd_value": -100.0, "price": 68000.0})
        calc._history["5m"].append({"timestamp": 300.0, "cvd_value": -95.0, "price": 68000.0})

        assert calc.get_direction("5m") == "RISING"

    def test_zero_reference_has_no_deadband(self):
        """reference == 0.0 -> band = 0.001*abs(0) = 0: no deadband near zero.

        Expected/by-design: at an exact zero crossing there is no reference
        magnitude to scale a percentage deadband off of, so any nonzero move
        is immediately RISING or FALLING (no FLAT zone right at zero).
        """
        calc_up = CVDCalculator()
        calc_up._history["5m"].append({"timestamp": 0.0, "cvd_value": 0.0, "price": 68000.0})
        calc_up._history["5m"].append({"timestamp": 300.0, "cvd_value": 0.0001, "price": 68000.0})
        assert calc_up.get_direction("5m") == "RISING"

        calc_down = CVDCalculator()
        calc_down._history["5m"].append({"timestamp": 0.0, "cvd_value": 0.0, "price": 68000.0})
        calc_down._history["5m"].append({"timestamp": 300.0, "cvd_value": -0.0001, "price": 68000.0})
        assert calc_down.get_direction("5m") == "FALLING"

        calc_flat = CVDCalculator()
        calc_flat._history["5m"].append({"timestamp": 0.0, "cvd_value": 0.0, "price": 68000.0})
        calc_flat._history["5m"].append({"timestamp": 300.0, "cvd_value": 0.0, "price": 68000.0})
        assert calc_flat.get_direction("5m") == "FLAT"
