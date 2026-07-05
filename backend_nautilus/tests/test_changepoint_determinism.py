"""Bit-exact determinism + numerical-stability gates for ChangepointDetector.

Pure-class tests — zero NautilusTrader dependency. These are the REQUIRED
fidelity gates from the changepoint-bocpd-orderflow spec ("Bit-Exact
Deterministic Replay", "Numerical Stability — Run-Length Truncation and
Renormalization").
"""
from __future__ import annotations

import math
import random

from backend_nautilus.indicators.orderflow.changepoint import (
    ChangepointDetector,
    CHANGEPOINT_MAX_RUN_LENGTH,
)


def _gen_series(n: int, seed: int) -> list[float]:
    """Fixed, seeded synthetic delta series — deterministic across test runs."""
    rng = random.Random(seed)
    series = []
    for i in range(n):
        if i < n // 2:
            series.append(rng.gauss(0.0, 1.0))
        else:
            series.append(rng.gauss(6.0, 1.5))
    return series


# ---------------------------------------------------------------------------
# 3.1 / 3.2 — bit-exact determinism across two independent runs
# ---------------------------------------------------------------------------

def test_two_runs_bit_exact():
    series = _gen_series(5000, seed=2026)

    det_a = ChangepointDetector()
    det_b = ChangepointDetector()

    ts = 0
    results_a = []
    results_b = []
    for x in series:
        ts += 300_000
        det_a.update("5m", x, now_ts_ms=ts)
        det_b.update("5m", x, now_ts_ms=ts)
        results_a.append(det_a.get_all_indicators("5m"))
        results_b.append(det_b.get_all_indicators("5m"))

    for i, (ra, rb) in enumerate(zip(results_a, results_b)):
        assert ra["changepoint_prob_5m"] == rb["changepoint_prob_5m"], f"bar {i}: prob mismatch"
        assert ra["changepoint_detected_5m"] == rb["changepoint_detected_5m"], f"bar {i}: detected mismatch"
        assert ra["changepoint_run_length_5m"] == rb["changepoint_run_length_5m"], f"bar {i}: run_length mismatch"


# ---------------------------------------------------------------------------
# 3.3 / 3.4 — 10,000-observation calm stability + vector length cap
# ---------------------------------------------------------------------------

def test_ten_thousand_calm_observations_stable():
    det = ChangepointDetector()
    rng = random.Random(31337)

    ts = 0
    for i in range(10_000):
        x = rng.gauss(0.0, 1.0)
        ts += 300_000
        det.update("5m", x, now_ts_ms=ts)

        state = det._states["5m"]
        assert len(state.logp) <= CHANGEPOINT_MAX_RUN_LENGTH + 1, f"step {i}: vector too long"
        for v in state.logp:
            assert not math.isnan(v), f"step {i}: NaN in logp"
            assert not math.isinf(v) or v == float("-inf"), f"step {i}: +inf in logp"

        total = sum(math.exp(v) for v in state.logp)
        assert abs(total - 1.0) < 1e-9, f"step {i}: posterior sum={total}"


# ---------------------------------------------------------------------------
# 3.5 — zero wall-clock calls in changepoint.py
# ---------------------------------------------------------------------------

def test_no_wall_clock_in_changepoint_module():
    import backend_nautilus.indicators.orderflow.changepoint as mod

    with open(mod.__file__, "r", encoding="utf-8") as f:
        src = f.read()

    assert "time.time(" not in src
    assert "time.monotonic(" not in src
    assert "datetime.now(" not in src
