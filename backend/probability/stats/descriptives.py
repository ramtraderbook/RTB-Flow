"""Descriptive stats — mean/std/percentiles for `mfe_bps`/`mae_bps`/
`time_to_touch_min` (spec.md "Probability Book Schema").

Pure stdlib/numpy — no scipy, no `nautilus_trader` (design.md §3 import
boundary applies to the whole `stats/` subpackage).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import numpy as np


@dataclass(frozen=True)
class Descriptives:
    """`{mean, std, p50, p90}` — the exact shape spec.md requires for
    `descriptives.time_to_touch_min` (and, for consistency, `mfe_bps`/
    `mae_bps` too — see `backend/probability/types.py::CellDescriptives`)."""

    mean: float
    std: float
    p50: float
    p90: float


def describe(values: Iterable[float]) -> Descriptives | None:
    """Compute mean/std(ddof=1)/p50/p90 over `values`.

    Returns ``None`` for empty OR single-sample input — callers MUST NOT
    fabricate a descriptive stat over zero samples (mirrors the
    `INSUFFICIENT_DATA` honesty rule for `outcomes`, spec.md "Cell below
    minimum sample is marked honestly"). JD Round 1 FIX 5: `std` is
    undefined for `ddof=1` with a single sample — the previous code
    silently substituted `0.0`, a FALSE-PRECISION fabrication (a single
    data point has no meaningful spread, "0.0" implies perfect certainty).
    `None` is the honest answer, never a guessed number.
    """
    arr = np.asarray(list(values), dtype=np.float64)
    if arr.size < 2:
        return None
    mean = float(np.mean(arr))
    std = float(np.std(arr, ddof=1))
    p50, p90 = np.percentile(arr, [50.0, 90.0])
    return Descriptives(mean=mean, std=std, p50=float(p50), p90=float(p90))
