"""Wilson score confidence intervals — stdlib-only, no scipy (Decision C).

`_norm_cdf`/`_norm_ppf` are ported VERBATIM (same Acklam/Beasley-Springer
rational-approximation constants) from
`backend_nautilus/analysis/stats/dsr.py`. They are duplicated, not imported,
because `backend_nautilus.analysis` sits in a module tree that other
`backend_nautilus` code paths import `nautilus_trader` from — `stats/` is one
of the modules the import-guard test protects (design.md §3); it must not
depend on anything under `backend_nautilus/` even transitively.

Wilson is the DEFAULT for binary outcomes (spec.md "Wilson Score Confidence
Intervals"); Wald misbehaves at small N / extreme p-hat, which is exactly
SPE's small-sample regime (design.md Decision C).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

# ── ported from backend_nautilus/analysis/stats/dsr.py (Acklam approximation) ──
_ACKLAM_A = (
    -3.969683028665376e01,
    2.209460984245205e02,
    -2.759285104469687e02,
    1.383577518672690e02,
    -3.066479806614716e01,
    2.506628277459239e00,
)
_ACKLAM_B = (
    -5.447609879822406e01,
    1.615858368580409e02,
    -1.556989798598866e02,
    6.680131188771972e01,
    -1.328068155288572e01,
)
_ACKLAM_C = (
    -7.784894002430293e-03,
    -3.223964580411365e-01,
    -2.400758277161838e00,
    -2.549732539343734e00,
    4.374664141464968e00,
    2.938163982698783e00,
)
_ACKLAM_D = (
    7.784695709041462e-03,
    3.224671290700398e-01,
    2.445134137142996e00,
    3.754408661907416e00,
)
_P_LOW = 0.02425
_P_HIGH = 1.0 - _P_LOW


def _norm_cdf(x: float) -> float:
    """CDF normal estandar via math.erf (stdlib-only)."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Inversa de la CDF normal estandar (Z^-1), aproximacion racional de
    Acklam/Beasley-Springer. Precision ~1.15e-9, puro stdlib."""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf

    if p < _P_LOW:
        q = math.sqrt(-2.0 * math.log(p))
        c = _ACKLAM_C
        d = _ACKLAM_D
        num = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
        den = ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        return num / den

    if p <= _P_HIGH:
        q = p - 0.5
        r = q * q
        a = _ACKLAM_A
        b = _ACKLAM_B
        num = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
        den = (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        return num / den

    q = math.sqrt(-2.0 * math.log(1.0 - p))
    c = _ACKLAM_C
    d = _ACKLAM_D
    num = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
    den = ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    return -num / den


DEFAULT_CONFIDENCE = 0.95


@dataclass(frozen=True)
class WilsonResult:
    """A proportion CI, tagged with the method that produced it. `n` always
    accompanies `p_hat` (spec.md "Wilson Score Confidence Intervals")."""

    p_hat: float
    ci_low: float
    ci_high: float
    method: str
    n_success: int
    n: int


def wilson_interval(
    n_success: int, n: int, confidence: float = DEFAULT_CONFIDENCE
) -> WilsonResult:
    """Wilson score interval — no scipy, `_norm_ppf` above.

    Raises ``ValueError`` on structurally invalid counts rather than
    fabricating a CI over impossible inputs (n<=0, n_success outside [0, n]).
    """
    if n <= 0:
        raise ValueError(f"wilson_interval: n must be > 0, got {n}")
    if n_success < 0 or n_success > n:
        raise ValueError(
            f"wilson_interval: n_success must be in [0, {n}], got {n_success}"
        )
    if not (0.0 < confidence < 1.0):
        raise ValueError(f"wilson_interval: confidence must be in (0, 1), got {confidence}")

    p = n_success / n
    z = _norm_ppf(1.0 - (1.0 - confidence) / 2.0)
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    margin = (z / denom) * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n))
    ci_low = max(0.0, center - margin)
    ci_high = min(1.0, center + margin)

    return WilsonResult(
        p_hat=p, ci_low=ci_low, ci_high=ci_high, method="wilson",
        n_success=n_success, n=n,
    )


def smoothed_p_value(count_extreme: int, n_trials: int) -> float:
    """Add-one smoothing so a p-value is never exactly 0/1
    (pattern: `backend_nautilus/analysis/stats/montecarlo.py:143`).

    ``p_value = (1 + count_extreme) / (1 + n_trials)``
    """
    if n_trials < 0 or count_extreme < 0:
        raise ValueError("smoothed_p_value: counts must be >= 0")
    return (1 + count_extreme) / (1 + n_trials)


def bootstrap_proportion_interval(
    successes: np.ndarray,
    *,
    n_resamples: int,
    seed: int,
    confidence: float = DEFAULT_CONFIDENCE,
) -> WilsonResult:
    """Optional bootstrap CI toggle (design.md Decision C) — percentile
    bootstrap over a 0/1 outcome array.

    Deterministic: draws from an independent
    ``np.random.SeedSequence(seed)`` stream (design.md Decision D), never a
    global ``np.random.seed`` (mirrors
    `backend_nautilus/analysis/runner.py`'s per-analysis RNG-stream pattern).
    Result tagged ``method="bootstrap"`` so callers can distinguish it from
    the Wilson default.
    """
    successes = np.asarray(successes, dtype=np.float64)
    if successes.ndim != 1 or successes.size == 0:
        raise ValueError(
            "bootstrap_proportion_interval: successes must be a non-empty 1-D array"
        )
    if n_resamples <= 0:
        raise ValueError("bootstrap_proportion_interval: n_resamples must be > 0")
    if not (0.0 < confidence < 1.0):
        raise ValueError(
            f"bootstrap_proportion_interval: confidence must be in (0, 1), got {confidence}"
        )

    n = int(successes.size)
    rng = np.random.default_rng(np.random.SeedSequence(seed))
    resample_means = np.empty(n_resamples, dtype=np.float64)
    for i in range(n_resamples):
        idx = rng.integers(0, n, size=n)
        resample_means[i] = float(np.mean(successes[idx]))

    lo_pct = (1.0 - confidence) / 2.0 * 100.0
    hi_pct = 100.0 - lo_pct
    ci_low, ci_high = np.percentile(resample_means, [lo_pct, hi_pct])

    return WilsonResult(
        p_hat=float(np.mean(successes)),
        ci_low=float(ci_low),
        ci_high=float(ci_high),
        method="bootstrap",
        n_success=int(np.sum(successes)),
        n=n,
    )
