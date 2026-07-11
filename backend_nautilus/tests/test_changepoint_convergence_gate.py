"""ADR-0012 regression — ChangepointDetector (BOCPD) outer convergence gate.

Dedicated gate test (separate from test_changepoint_detector.py's broader
BOCPD math suite): `changepoint_prob_{tf}` / `changepoint_detected_{tf}` /
`changepoint_run_length_{tf}` are ALL gated to None until
`n_obs >= CHANGEPOINT_CONVERGE_BARS` (250 — the hazard run-length memory
1/CHANGEPOINT_HAZARD_RATE), closing the pre-fix leak where
`changepoint_run_length_{tf}` published `n_obs - 1` (a chunk-relative
artifact) throughout warmup.
"""
from __future__ import annotations

import random

from backend_nautilus.indicators.orderflow.changepoint import (
    ChangepointDetector,
    CHANGEPOINT_CONVERGE_BARS,
    CHANGEPOINT_WARMUP_BARS,
)


def test_converge_bars_constant_is_250():
    assert CHANGEPOINT_CONVERGE_BARS == 250
    # The inner warmup floor must stay smaller — the outer gate subsumes it.
    assert CHANGEPOINT_WARMUP_BARS < CHANGEPOINT_CONVERGE_BARS


def test_all_three_keys_none_before_convergence():
    """prob/detected/run_length are ALL None for every observation up to and
    including n_obs == CHANGEPOINT_CONVERGE_BARS - 1."""
    det = ChangepointDetector()
    rng = random.Random(11)
    ts = 0
    for i in range(CHANGEPOINT_CONVERGE_BARS - 1):
        x = rng.gauss(0.0, 1.0)
        ts += 300_000
        det.update("5m", x, now_ts_ms=ts)
        ind = det.get_all_indicators("5m")
        assert ind["changepoint_prob_5m"] is None, f"step {i}: prob leaked pre-convergence"
        assert ind["changepoint_detected_5m"] is None, f"step {i}: detected leaked pre-convergence"
        assert ind["changepoint_run_length_5m"] is None, (
            f"step {i}: run_length leaked pre-convergence (the pre-fix bug — "
            f"it used to publish n_obs - 1 here)"
        )


def test_all_three_keys_present_from_convergence_bar_onward():
    """At n_obs == CHANGEPOINT_CONVERGE_BARS exactly, all three keys publish
    real values (bit-exact transition, gate is `>=` not `>`)."""
    det = ChangepointDetector()
    rng = random.Random(11)
    ts = 0
    for i in range(CHANGEPOINT_CONVERGE_BARS):
        x = rng.gauss(0.0, 1.0)
        ts += 300_000
        det.update("5m", x, now_ts_ms=ts)

    ind = det.get_all_indicators("5m")
    assert ind["changepoint_prob_5m"] is not None
    assert 0.0 <= ind["changepoint_prob_5m"] <= 1.0
    assert ind["changepoint_detected_5m"] in (True, False)
    assert ind["changepoint_run_length_5m"] is not None
    assert ind["changepoint_run_length_5m"] >= 0


def test_run_length_leak_closed_at_warmup_bars_boundary():
    """Regression guard for the exact bug ADR-0012 closes: at
    n_obs == CHANGEPOINT_WARMUP_BARS (the OLD gate boundary, 20), run_length
    must NOT publish the old `n_obs - 1` leaked value — it must still be None
    (250 > 20)."""
    det = ChangepointDetector()
    rng = random.Random(5)
    ts = 0
    for i in range(CHANGEPOINT_WARMUP_BARS):
        x = rng.gauss(0.0, 1.0)
        ts += 300_000
        det.update("5m", x, now_ts_ms=ts)

    ind = det.get_all_indicators("5m")
    assert ind["changepoint_run_length_5m"] is None, (
        "run_length must stay None at the OLD warmup boundary (20 obs) — "
        "the pre-fix leak would have published n_obs - 1 == 19 here"
    )


def test_per_tf_independent_convergence():
    """Convergence gating is tracked per-TF independently — a 5m TF that has
    converged must not leak into a 1h TF that has not."""
    det = ChangepointDetector()
    rng = random.Random(3)
    ts = 0
    for i in range(CHANGEPOINT_CONVERGE_BARS):
        x = rng.gauss(0.0, 1.0)
        ts += 300_000
        det.update("5m", x, now_ts_ms=ts)

    # 1h never updated at all.
    assert det.get_all_indicators("1h") == {}

    # 1h updated only a handful of times -> still pre-convergence.
    for i in range(5):
        ts += 300_000
        det.update("1h", 0.0, now_ts_ms=ts)
    ind_1h = det.get_all_indicators("1h")
    assert ind_1h["changepoint_prob_1h"] is None
    assert ind_1h["changepoint_run_length_1h"] is None

    # 5m stays converged and unaffected.
    ind_5m = det.get_all_indicators("5m")
    assert ind_5m["changepoint_prob_5m"] is not None
    assert ind_5m["changepoint_run_length_5m"] is not None
