"""Pure statistics helpers for edge scan (stdlib + numpy only)."""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from functools import lru_cache
from statistics import NormalDist

import numpy as np

from backend_nautilus.analysis.edge_scan.models import BootstrapCI

_ND = NormalDist()
CONFIDENCE_95 = 0.95


def wilson_interval(
    successes: int, n: int, confidence: float = CONFIDENCE_95
) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion (95% default)."""
    if n <= 0:
        raise ValueError(f"wilson_interval: n must be > 0, got {n}")
    if successes < 0 or successes > n:
        raise ValueError(
            f"wilson_interval: successes must be in [0, {n}], got {successes}"
        )
    if not (0.0 < confidence < 1.0):
        raise ValueError(
            f"wilson_interval: confidence must be in (0, 1), got {confidence}"
        )
    p = successes / n
    z = _ND.inv_cdf(1.0 - (1.0 - confidence) / 2.0)
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    margin = (z / denom) * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n))
    return max(0.0, center - margin), min(1.0, center + margin)


def benjamini_hochberg(p_values: Sequence[float], q: float = 0.05) -> list[float]:
    """Benjamini-Hochberg adjusted q-values in input order."""
    if not (0.0 < q < 1.0):
        raise ValueError(f"benjamini_hochberg: q must be in (0, 1), got {q}")
    vals = [float(p) for p in p_values]
    for p in vals:
        if not math.isfinite(p) or p < 0.0 or p > 1.0:
            raise ValueError(f"benjamini_hochberg: invalid p-value {p!r}")
    m = len(vals)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: (vals[i], i))
    qvals = [0.0] * m
    running = 1.0
    for rank in range(m, 0, -1):
        idx = order[rank - 1]
        running = min(running, vals[idx] * m / rank)
        qvals[idx] = min(running, 1.0)
    return qvals


def bh_critical_p(p_values: Sequence[float], q: float = 0.05) -> float | None:
    """Largest raw p-value passing BH at q (None if the family is empty)."""
    vals = sorted(float(p) for p in p_values)
    m = len(vals)
    critical: float | None = None
    for k, p in enumerate(vals, start=1):
        if p <= (k / m) * q:
            critical = p
        else:
            break
    return critical


def _draw_indices(n_days: int, resamples: int, seed: int) -> np.ndarray:
    # Draw with the original dtype/RNG sequence, then compact the indices.
    return np.random.default_rng(seed).integers(0, n_days, size=(resamples, n_days)).astype(np.int32)


_cached_draw_indices = lru_cache(maxsize=4)(_draw_indices)


def block_bootstrap_mean_ci(
    values_by_day: Mapping[str, Sequence[float]],
    *,
    resamples: int,
    seed: int,
    confidence: float = CONFIDENCE_95,
) -> BootstrapCI:
    """Deterministic block bootstrap over days for the mean of event values.

    Days are sorted chronologically; each day is a block. Resampling draws
    whole days with replacement and recomputes the pooled mean over all events
    in the sampled days.
    """
    if resamples <= 0:
        raise ValueError("block_bootstrap_mean_ci: resamples must be > 0")
    if not (0.0 < confidence < 1.0):
        raise ValueError(
            f"block_bootstrap_mean_ci: confidence must be in (0, 1), got {confidence}"
        )
    days = sorted(d for d, vals in values_by_day.items() if len(vals) > 0)
    if not days:
        raise ValueError("block_bootstrap_mean_ci: no event values")
    sums = np.array([float(sum(values_by_day[d])) for d in days], dtype=np.float64)
    counts = np.array([len(values_by_day[d]) for d in days], dtype=np.int64)
    n_days = len(days)
    # The original bootstrap samples only days with events. Reuse draws by
    # active day count, not the calendar span, to preserve exact results.
    if n_days * resamples <= 1_000_000:
        idx = _cached_draw_indices(n_days, resamples, seed)
        batches = (idx[i:i + 256] for i in range(0, resamples, 256))
    else:
        rng = np.random.default_rng(seed)
        batches = (rng.integers(0, n_days, size=(min(256, resamples - i), n_days))
                   for i in range(0, resamples, 256))
    draw_means = np.empty(resamples)
    offset = 0
    for batch in batches:
        end = offset + len(batch)
        draw_means[offset:end] = sums[batch].sum(axis=1) / counts[batch].sum(axis=1)
        offset = end
    alpha = 1.0 - confidence
    low, high = np.percentile(draw_means, [100.0 * alpha / 2.0, 100.0 * (1.0 - alpha / 2.0)])
    se = float(np.std(draw_means, ddof=1)) if resamples > 1 else 0.0
    return BootstrapCI(low=float(low), high=float(high), se=se)


def normal_two_sided_p(mean: float, se: float) -> float:
    """Two-sided normal-approximation p-value for mean == 0 using block SE."""
    if not math.isfinite(mean):
        return 1.0
    if not math.isfinite(se) or se <= 0.0:
        return 1.0 if mean == 0.0 else 0.0
    z = abs(mean) / se
    p = math.erfc(z / math.sqrt(2.0))
    return float(min(1.0, max(0.0, p)))
