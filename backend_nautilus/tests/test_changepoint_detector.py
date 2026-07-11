"""Pure-class tests for ChangepointDetector (BOCPD math core).

Zero NautilusTrader dependency — these tests import only
backend_nautilus.indicators.orderflow.changepoint and run under a plain
Python interpreter (no .venv-nautilus required).
"""
from __future__ import annotations

import math
import random

import pytest

from backend_nautilus.indicators.orderflow.changepoint import (
    ChangepointDetector,
    CHANGEPOINT_CONVERGE_BARS,
    CHANGEPOINT_DETECT_THRESHOLD,
    CHANGEPOINT_HAZARD_RATE,
    CHANGEPOINT_MAX_RUN_LENGTH,
    CHANGEPOINT_SHORT_RUN_WINDOW,
    CHANGEPOINT_WARMUP_BARS,
)
from backend_nautilus.indicators.errors import MissingSimTimeError


# ---------------------------------------------------------------------------
# 1.1 — existence / import / zero nautilus deps / public seam
# ---------------------------------------------------------------------------

def test_importable_zero_nautilus_deps():
    import backend_nautilus.indicators.orderflow.changepoint as mod

    assert "nautilus_trader" not in mod.__file__
    with open(mod.__file__, "r", encoding="utf-8") as f:
        src = f.read()
    assert "nautilus_trader" not in src

    det = ChangepointDetector()
    assert hasattr(det, "update")
    assert hasattr(det, "get_all_indicators")


# ---------------------------------------------------------------------------
# 1.6 — posterior sums to 1.0 after each update
# ---------------------------------------------------------------------------

def test_posterior_sums_to_one_after_each_update():
    det = ChangepointDetector()
    rng = random.Random(7)
    for i in range(50):
        x = rng.gauss(0.0, 1.0)
        det.update("5m", x, now_ts_ms=1000 * (i + 1))
        state = det._states["5m"]
        total = sum(math.exp(v) for v in state.logp)
        assert abs(total - 1.0) < 1e-9, f"step {i}: sum={total}"


# ---------------------------------------------------------------------------
# 1.7 — hazard rate configurable / documented default
# ---------------------------------------------------------------------------

def test_hazard_rate_default_and_override():
    assert CHANGEPOINT_HAZARD_RATE == pytest.approx(1.0 / 250.0)

    det_default = ChangepointDetector()
    assert det_default._hazard_rate == pytest.approx(1.0 / 250.0)

    det_override = ChangepointDetector(hazard_rate=1.0 / 50.0)
    assert det_override._hazard_rate == pytest.approx(1.0 / 50.0)


# ---------------------------------------------------------------------------
# 1.8 — synthetic break: calm N(0,1) then step to N(8,1)
#
# changepoint_prob is now P(r_t <= CHANGEPOINT_SHORT_RUN_WINDOW) — posterior
# mass on SHORT run-lengths — instead of the degenerate P(r_t == 0), which
# under a CONSTANT hazard rate H collapses algebraically to exactly H at
# every step regardless of the data (the changepoint-branch mass is H*S and
# the total normalized mass is also S, so the ratio is always H — see
# design.md and changepoint.py's CHANGEPOINT_SHORT_RUN_WINDOW docstring).
# The short-run-length window is genuinely data-driven: during a long calm
# run, mass concentrates at large r so P(r_t<=k) stays near H (LOW); right
# after a real regime break, mass collapses onto small run-lengths so
# P(r_t<=k) rises sharply toward 1 (HIGH), crossing the detection threshold.
# ---------------------------------------------------------------------------

def test_hard_break_collapses_map_run_length_and_spikes_prob():
    """ADR-0012: feed past CHANGEPOINT_CONVERGE_BARS (250) before reading
    indicators — below that threshold all three keys are gated to None."""
    det = ChangepointDetector()
    rng = random.Random(42)

    ts = 0
    for i in range(CHANGEPOINT_CONVERGE_BARS + 50):
        x = rng.gauss(0.0, 1.0)
        ts += 300_000
        det.update("5m", x, now_ts_ms=ts)

    ind_calm = det.get_all_indicators("5m")
    calm_run_length = ind_calm["changepoint_run_length_5m"]
    calm_prob = ind_calm["changepoint_prob_5m"]
    assert calm_run_length > 20, f"expected a long calm run, got {calm_run_length}"
    assert calm_prob < 0.1, f"expected LOW prob during calm run, got {calm_prob}"

    # Extreme break observation.
    ts += 300_000
    det.update("5m", 8.0, now_ts_ms=ts)
    ind_break = det.get_all_indicators("5m")

    # Following bar (still elevated regime) should collapse run_length toward 0
    # and spike changepoint_prob well above the calm baseline, crossing the
    # detection threshold.
    ts += 300_000
    det.update("5m", 8.2, now_ts_ms=ts)
    ind_next = det.get_all_indicators("5m")
    assert ind_next["changepoint_run_length_5m"] <= 2

    break_prob = ind_break["changepoint_prob_5m"]
    next_prob = ind_next["changepoint_prob_5m"]
    print(f"synthetic break: calm_prob={calm_prob:.6f} break_prob={break_prob:.6f} next_prob={next_prob:.6f}")

    assert break_prob > calm_prob * 5, (
        f"expected changepoint_prob to spike materially on the break bar, "
        f"calm={calm_prob} break={break_prob}"
    )
    assert next_prob >= CHANGEPOINT_DETECT_THRESHOLD, (
        f"expected changepoint_prob to cross the detection threshold "
        f"({CHANGEPOINT_DETECT_THRESHOLD}) within a few bars of the break, got {next_prob}"
    )
    assert ind_next["changepoint_detected_5m"] is True


def test_changepoint_prob_strictly_in_unit_interval():
    """During warmup prob is None (fail-closed, Round-2 fix) — only assert the
    [0, 1] range once the detector CONVERGES (ADR-0012: n_obs >=
    CHANGEPOINT_CONVERGE_BARS, which subsumes the smaller CHANGEPOINT_WARMUP_BARS
    inner floor)."""
    det = ChangepointDetector()
    rng = random.Random(2024)
    ts = 0
    for i in range(CHANGEPOINT_CONVERGE_BARS + 50):
        x = rng.gauss(0.0, 1.0) if i < 150 else rng.gauss(9.0, 1.0)
        ts += 300_000
        det.update("5m", x, now_ts_ms=ts)
        ind = det.get_all_indicators("5m")
        prob = ind["changepoint_prob_5m"]
        if i < CHANGEPOINT_CONVERGE_BARS - 1:
            # n_obs == i + 1 after this update; gate holds while n_obs < CONVERGE_BARS.
            assert prob is None, f"step {i}: expected None before convergence, got {prob}"
            continue
        assert 0.0 <= prob <= 1.0, f"step {i}: prob out of [0,1] range: {prob}"


def test_short_run_window_default_is_three():
    assert CHANGEPOINT_SHORT_RUN_WINDOW == 3
    det = ChangepointDetector()
    assert det._short_run_window == 3


# ---------------------------------------------------------------------------
# 1.9 — calm period, no false positive
# ---------------------------------------------------------------------------

def test_calm_period_no_false_positive():
    """ADR-0012: the outer convergence gate (n_obs >= CHANGEPOINT_CONVERGE_BARS)
    subsumes CHANGEPOINT_WARMUP_BARS, so only inspect indicators once
    converged (prob is None, not a float, before that)."""
    det = ChangepointDetector()
    rng = random.Random(123)

    ts = 0
    max_prob = 0.0
    for i in range(CHANGEPOINT_CONVERGE_BARS + 50):
        x = rng.gauss(0.0, 1.0)
        ts += 300_000
        det.update("5m", x, now_ts_ms=ts)
        if i >= CHANGEPOINT_CONVERGE_BARS:
            ind = det.get_all_indicators("5m")
            max_prob = max(max_prob, ind["changepoint_prob_5m"])
            assert not ind["changepoint_detected_5m"], (
                f"false positive at step {i}: prob={ind['changepoint_prob_5m']}"
            )

    assert max_prob < 0.5


# ---------------------------------------------------------------------------
# 1.10 — truncation at R_max, boundary bin absorbs mass, still sums to 1
# ---------------------------------------------------------------------------

def test_truncation_caps_vector_and_renormalizes():
    det = ChangepointDetector()
    rng = random.Random(99)

    ts = 0
    for i in range(CHANGEPOINT_MAX_RUN_LENGTH + 50):
        x = rng.gauss(0.0, 0.01)  # very calm, no break
        ts += 300_000
        det.update("5m", x, now_ts_ms=ts)

    state = det._states["5m"]
    assert len(state.logp) == CHANGEPOINT_MAX_RUN_LENGTH + 1

    total = sum(math.exp(v) for v in state.logp)
    assert abs(total - 1.0) < 1e-9


# ---------------------------------------------------------------------------
# Slice 2 — Warmup fail-closed defaults (None, never 0.0/False)
# ---------------------------------------------------------------------------

def test_first_observation_safe_defaults_no_crash():
    """Warmup fails CLOSED: ALL THREE keys are None (never 0.0/False, and
    never a leaked bars-since-start count) before convergence (ADR-0012:
    n_obs >= CHANGEPOINT_CONVERGE_BARS). `changepoint_run_length_5m` used to
    leak `n_obs - 1` here (a chunk-relative artifact in a chunked cache
    build) — that leak is closed."""
    det = ChangepointDetector()
    det.update("5m", 12.5, now_ts_ms=1000)
    ind = det.get_all_indicators("5m")
    assert ind["changepoint_prob_5m"] is None
    assert ind["changepoint_detected_5m"] is None
    assert ind["changepoint_run_length_5m"] is None


def test_run_length_none_before_convergence_real_after():
    """ADR-0012 leak fix: `changepoint_run_length_{tf}` stays None for every
    bar before n_obs reaches CHANGEPOINT_CONVERGE_BARS (no more chunk-relative
    `n_obs - 1` leak), then publishes a real, non-negative MAP run-length from
    that bar onward."""
    det = ChangepointDetector()
    ts = 0
    for i in range(CHANGEPOINT_CONVERGE_BARS - 1):
        ts += 300_000
        det.update("5m", 0.0, now_ts_ms=ts)
        ind = det.get_all_indicators("5m")
        assert ind["changepoint_run_length_5m"] is None, (
            f"step {i}: run_length must be None before convergence "
            f"(n_obs={i + 1} < {CHANGEPOINT_CONVERGE_BARS})"
        )

    # One more update reaches n_obs == CHANGEPOINT_CONVERGE_BARS exactly.
    ts += 300_000
    det.update("5m", 0.0, now_ts_ms=ts)
    ind = det.get_all_indicators("5m")
    rl = ind["changepoint_run_length_5m"]
    assert rl is not None and rl >= 0, (
        f"run_length must publish a real value at n_obs == {CHANGEPOINT_CONVERGE_BARS}"
    )


def test_warmup_never_raises_on_missing_history():
    det = ChangepointDetector()
    ind = det.get_all_indicators("1h")
    assert ind == {}


# ---------------------------------------------------------------------------
# Missing sim-time guard
# ---------------------------------------------------------------------------

def test_missing_sim_time_raises():
    det = ChangepointDetector()
    with pytest.raises(MissingSimTimeError):
        det.update("5m", 1.0, now_ts_ms=None)
