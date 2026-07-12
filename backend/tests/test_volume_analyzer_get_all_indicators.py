"""VolumeAnalyzer.get_all_indicators() self-exclusion parity (B4 fix, ported
from Nautilus — FIX 3c, indicators re-audit).

`get_all_indicators()` is currently unwired in Legacy (no callers in
module.py — only update_bar()/seed_from_klines()/update_current() are
called there), but must stay byte-identical to the wired
`_compute_indicators()` path for cross-engine consistency: it used to
independently recompute avg/zscore/percentile/atr/sma over a baseline
window that INCLUDED the current/last value itself, diverging from
`_compute_indicators()` (shared by `update_bar()`/`seed_from_klines()`),
which excludes it via `window[:-1]`.
"""
from __future__ import annotations

import pytest

from backend.indicators.general.volume_analyzer import VolumeAnalyzer


def test_get_all_indicators_delegates_to_compute_indicators_self_excluded() -> None:
    va = VolumeAnalyzer()
    # "1D" has MIN_ENTRIES=30 — cheap to seed via update_bar.
    for _ in range(31):
        va.update_bar("1D", 100.0)

    # Close one more bar with a very different volume, then query both paths.
    updated = va.update_bar("1D", 1000.0)
    queried = va.get_all_indicators("1D")

    assert updated == queried, (
        "get_all_indicators() must be byte-identical to the update_bar() "
        "publish path (both delegate to _compute_indicators())"
    )
    # Baseline must EXCLUDE the just-closed 1000.0 bar (self-exclusion):
    # the average of the prior 31 bars of 100.0 stays 100.0, not shifted by
    # the new outlier.
    assert queried["volume_1D_avg"] == pytest.approx(100.0), (
        f"baseline average must exclude the current/last bar (self-exclusion), "
        f"got {queried['volume_1D_avg']!r} — if this is ~128.1, the fixture is "
        f"including the new 1000.0 bar in its own baseline (B4 regression)"
    )
