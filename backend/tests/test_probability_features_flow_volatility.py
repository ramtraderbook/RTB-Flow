"""`features/flow_volatility.py` — volume_z reuse + delta_z self-exclusion
(design.md Decision E)."""
from __future__ import annotations

from backend.probability.features.flow_volatility import (
    MIN_PRIOR_BARS,
    confirmation_bucket,
    delta_zscore,
    read_volume_z,
)


def test_read_volume_z_reuses_published_key() -> None:
    assert read_volume_z({"volume_5m_zscore": 1.25}, timeframe="5m") == 1.25


def test_read_volume_z_none_when_absent() -> None:
    assert read_volume_z({}, timeframe="5m") is None


def test_delta_zscore_none_under_warmup() -> None:
    bars = [{"delta": float(i)} for i in range(MIN_PRIOR_BARS)]  # not +1 -> under warmup
    assert delta_zscore(bars, window_bars=96) is None


def test_delta_zscore_self_excludes_last_bar() -> None:
    # Prior bars all delta=0.0 (mean 0, std 0) except the last excluded bar
    # is an extreme outlier that must NOT be part of its own baseline.
    prior = [{"delta": 0.0} for _ in range(MIN_PRIOR_BARS + 4)]
    bars = prior + [{"delta": 1000.0}]
    z = delta_zscore(bars, window_bars=96)
    # std of an all-zero prior window is 0 -> degenerate baseline -> None
    # (never a fabricated divide-by-zero z-score).
    assert z is None


def test_delta_zscore_computes_when_baseline_has_variance() -> None:
    prior = [{"delta": float(v)} for v in (1.0, 2.0, 3.0, 4.0, 5.0, 6.0)]
    bars = prior + [{"delta": 20.0}]
    z = delta_zscore(bars, window_bars=96)
    assert z is not None and z > 0


def test_delta_zscore_tolerates_malformed_bars() -> None:
    bars = [None, {"no_delta": 1}, {"delta": "not-a-number"}] + [
        {"delta": float(v)} for v in range(MIN_PRIOR_BARS + 2)
    ]
    # Malformed entries are dropped, not fatal.
    result = delta_zscore(bars, window_bars=96)
    assert result is None or isinstance(result, float)


def test_confirmation_bucket_thresholds() -> None:
    assert confirmation_bucket(None) is None
    assert confirmation_bucket(-1.0) == "low"
    assert confirmation_bucket(0.0) == "neutral"
    assert confirmation_bucket(1.0) == "high"
