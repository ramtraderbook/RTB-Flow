"""Flow/volatility z-scores for Study B's optional confirmation stratum
(design.md Decision E, spec.md "Confirmation stratum narrows the cell").

``volume_z`` REUSES the already-published ``volume_{tf}_zscore`` registry
key — read directly from a (frozen) cache snapshot's ``values`` dict, no new
computation.

``delta_z`` has NO registry key BY DESIGN: adding one would touch the
indicator pipeline (a fidelity non-goal — design.md Decision E). It is
derived READ-ONLY from ``delta_history_{tf}`` (already published by
``DeltaCalculator``), mirroring ``backend/ai_analysis/percentiles.py``'s
self-exclusion (the last bar is never in its own baseline) + warmup guard
(``MIN_PRIOR_BARS``), but computing a z-score instead of a percentile rank.

Pure stdlib — this module MUST NEVER import ``nautilus_trader`` (design.md
§3); it never touches the cache itself, only already-loaded/frozen snapshot
``values`` dicts handed to it by ``events/detector.py``/``runner.py``.
"""
from __future__ import annotations

import math

from backend.indicators.orderflow.cvd import CVD_PERCENTILE_MIN_PRIOR

# Imported (not duplicated) — keeps the minimum-warmup convention in sync
# with `get_cvd_percentile`/`percentiles.delta_percentile` (same guard used
# by absorption/CVD/AI-Analysis delta percentile).
MIN_PRIOR_BARS = CVD_PERCENTILE_MIN_PRIOR

CONFIRMATION_BUCKET_LOW = "low"
CONFIRMATION_BUCKET_NEUTRAL = "neutral"
CONFIRMATION_BUCKET_HIGH = "high"


def read_volume_z(snapshot_values: dict, timeframe: str = "5m") -> float | None:
    """Read the published ``volume_{tf}_zscore`` from a snapshot's
    ``values`` dict. Returns ``None`` when absent/malformed — never
    fabricates (spec.md "Honest Data-Absence Handling")."""
    key = f"volume_{timeframe}_zscore"
    raw = snapshot_values.get(key)
    if raw is None:
        return None
    try:
        z = float(raw)
    except (TypeError, ValueError):
        return None
    if math.isnan(z) or math.isinf(z):
        return None
    return z


def _clean_deltas(bars: list | None) -> list[float]:
    """Tolerant extraction of numeric deltas from ``delta_history_{tf}``, in
    order — same defensive parsing as
    ``backend/ai_analysis/percentiles.py::_clean_deltas``: tolerates
    ``None``, ``[]``, non-dict entries, missing/non-numeric ``"delta"``,
    even a truthy-but-non-iterable ``bars`` — never raises, always degrades
    to ``[]``."""
    if not bars:
        return []
    try:
        iterator = iter(bars)
    except TypeError:
        return []
    cleaned: list[float] = []
    for bar in iterator:
        if not isinstance(bar, dict):
            continue
        raw = bar.get("delta")
        try:
            d = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isnan(d) or math.isinf(d):
            continue
        cleaned.append(d)
    return cleaned


def delta_zscore(bars: list | None, window_bars: int) -> float | None:
    """Z-score of the last closed bar's delta vs its OWN prior window.

    Self-exclusion: the last bar never contributes to its own baseline —
    the same no-look-ahead discipline as
    ``percentiles.delta_percentile``, just a z-score instead of a
    percentile rank (design.md Decision E).

    Returns ``None`` under ``MIN_PRIOR_BARS`` warmup or a degenerate
    (zero-variance) baseline — never a fabricated z-score.
    """
    cleaned = _clean_deltas(bars)
    if len(cleaned) < MIN_PRIOR_BARS + 1:
        return None

    last = cleaned[-1]
    prior = cleaned[:-1]
    if window_bars and window_bars > 0:
        prior = prior[-window_bars:]

    if len(prior) < MIN_PRIOR_BARS:
        return None

    mean = sum(prior) / len(prior)
    variance = sum((x - mean) ** 2 for x in prior) / len(prior)
    std = math.sqrt(variance)
    if std == 0.0:
        return None

    return round((last - mean) / std, 4)


def confirmation_bucket(
    z: float | None, *, low: float = -0.5, high: float = 0.5
) -> str | None:
    """Bucket a z-score into ``"low"|"neutral"|"high"`` for the optional
    confirmation stratum (spec.md "Confirmation stratum narrows the
    cell"). ``None`` in -> ``None`` out (never fabricates a bucket)."""
    if z is None:
        return None
    if z < low:
        return CONFIRMATION_BUCKET_LOW
    if z > high:
        return CONFIRMATION_BUCKET_HIGH
    return CONFIRMATION_BUCKET_NEUTRAL
