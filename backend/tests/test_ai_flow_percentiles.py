"""Tests — percentiles de flujo (delta/CVD) para el AI Analysis Engine.

Cubre backend/ai_analysis/percentiles.py (cálculo local, no registry key nueva),
el cableado en collector.py y el render en prompt_builder.py.
"""
from __future__ import annotations

from unittest.mock import MagicMock

from backend.ai_analysis.collector import MarketDataCollector
from backend.ai_analysis.percentiles import delta_percentile, percentile_rank
from backend.ai_analysis.prompt_builder import AnalysisPromptBuilder
from backend.indicators.orderflow.cvd import _percentile_rank as cvd_percentile_rank


def _bars(deltas: list[float]) -> list[dict]:
    return [{"timestamp": float(i), "delta": d, "buy_volume": max(d, 0),
             "sell_volume": max(-d, 0), "total_volume": abs(d)} for i, d in enumerate(deltas)]


# ── percentile_rank pins the CVD convention ────────────────────────────────

def test_percentile_rank_agrees_with_cvd_convention():
    history = [1.0, 2.0, 3.0, 4.0, 5.0]
    for value in [0.0, 2.5, 4.5, 10.0]:
        assert percentile_rank(value, history) == cvd_percentile_rank(value, history)


def test_percentile_rank_empty_history_is_zero():
    assert percentile_rank(5.0, []) == 0.0
    assert cvd_percentile_rank(5.0, []) == 0.0


def test_percentile_rank_tie_convention_locked_and_matches_cvd():
    # value == 3.0 is present in history: "<" (strict) counts it as NOT below,
    # giving 40.0 (2 of 5 strictly below). "<=" would give 60.0. Pin BOTH the
    # convention and the parity in one assertion so they can't drift apart.
    history = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert percentile_rank(3.0, history) == 40.0
    assert cvd_percentile_rank(3.0, history) == 40.0
    assert percentile_rank(3.0, history) == cvd_percentile_rank(3.0, history)


# ── delta_percentile: warmup boundary ──────────────────────────────────────

def test_delta_percentile_none_with_4_prior_bars():
    # 4 prior + 1 current = 5 bars total, but MIN_PRIOR_BARS=5 prior needed
    bars = _bars([1.0, 2.0, 3.0, 4.0, 5.0])
    assert delta_percentile(bars, window_bars=96) is None


def test_delta_percentile_value_with_5_prior_bars():
    # 5 prior + 1 current = 6 bars total → exactly at the boundary, must work
    bars = _bars([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    result = delta_percentile(bars, window_bars=96)
    assert result is not None
    assert 0.0 <= result <= 100.0
    # last=6.0 vs prior=[1,2,3,4,5] → strictly greater than all 5 → 100.0
    assert result == 100.0


# ── No look-ahead ───────────────────────────────────────────────────────────

def test_delta_percentile_excludes_current_bar_from_prior():
    # If the current bar were included in its own prior distribution, a huge
    # spike would rank itself lower than 100 (it'd be counted as "not below
    # itself" but present in the pool). Verify last bar is excluded from prior.
    bars = _bars([1.0, 1.0, 1.0, 1.0, 1.0, 1000.0])
    result = delta_percentile(bars, window_bars=96)
    assert result == 100.0  # 1000 > all 5 priors (all 1.0) → 100%, no self-inclusion artifact


# ── absolute=True distinguishes magnitude from direction ───────────────────

def test_delta_percentile_absolute_distinguishes_from_signed():
    # Prior deltas are all small positive; last bar is a strongly NEGATIVE delta.
    # Signed pctl should be LOW (it's below all positive priors).
    # Absolute pctl should be HIGH (its magnitude dwarfs the small priors).
    bars = _bars([0.1, 0.2, 0.1, 0.15, 0.1, -50.0])
    signed = delta_percentile(bars, window_bars=96)
    absolute = delta_percentile(bars, window_bars=96, absolute=True)
    assert signed == 0.0
    assert absolute == 100.0
    assert signed != absolute


# ── window truncation ──────────────────────────────────────────────────────

def test_delta_percentile_prior_window_truncated():
    # 10 prior bars, but window_bars=5 → only the last 5 prior bars count.
    # Prior bars beyond the window are all huge (1000), but truncated away;
    # last bar (6.0) should rank against the last 5 small prior bars only.
    far_history = [1000.0] * 5
    near_history = [1.0, 2.0, 3.0, 4.0, 5.0]
    bars = _bars(far_history + near_history + [6.0])
    result = delta_percentile(bars, window_bars=5)
    assert result == 100.0  # 6.0 > all of [1,2,3,4,5] (the truncated window)

    # Sanity: without truncation (window covers everything), the far 1000.0
    # values would dominate and 6.0 would NOT be 100th percentile.
    result_untruncated = delta_percentile(bars, window_bars=100)
    assert result_untruncated < 100.0


def test_delta_percentile_none_when_window_truncates_below_min_prior():
    # 20 total prior bars clear the FIRST guard (len(cleaned) >= MIN_PRIOR_BARS+1),
    # but window_bars=1 truncates the usable prior window down to 1 bar — below
    # MIN_PRIOR_BARS(5). The SECOND guard (post-truncation) must catch this and
    # return None, not a falsely-confident 100.0/0.0.
    bars = _bars([float(i) for i in range(21)])  # 20 prior + 1 current
    result = delta_percentile(bars, window_bars=1)
    assert result is None


# ── bounds + malformed input never raises ──────────────────────────────────

def test_delta_percentile_bounds_always_0_to_100():
    bars = _bars([float(i) for i in range(20)])
    result = delta_percentile(bars, window_bars=96)
    assert result is not None
    assert 0.0 <= result <= 100.0


def test_delta_percentile_malformed_input_returns_none_never_raises():
    assert delta_percentile(None, window_bars=96) is None
    assert delta_percentile([], window_bars=96) is None
    assert delta_percentile([{"no_delta_key": 1}] * 10, window_bars=96) is None
    assert delta_percentile([None, 1, "garbage", {"delta": "not_a_number"}], window_bars=96) is None
    assert delta_percentile([{"delta": None}] * 10, window_bars=96) is None
    # Mix of valid and invalid entries — should skip invalid, use valid ones.
    mixed = [{"delta": "garbage"}] + _bars([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    result = delta_percentile(mixed, window_bars=96)
    assert result is not None
    assert 0.0 <= result <= 100.0


def test_delta_percentile_non_iterable_bars_returns_none_never_raises():
    # A truthy but non-iterable `bars` (int, dict) must NEVER raise TypeError —
    # collector.py calls delta_percentile() outside of _get()'s try/except, so
    # an uncaught exception here would kill the entire collect() run.
    assert delta_percentile(5, window_bars=96) is None
    assert delta_percentile({"delta": 1.0}, window_bars=96) is None


def test_delta_percentile_drops_nan_inf_bars_from_ranking_pool():
    # A NaN/inf bar must be EXCLUDED from the ranking pool (not merely tolerated) —
    # its exclusion changes the resulting percentile vs a pool that (incorrectly)
    # kept it.
    clean_bars = _bars([1.0, 2.0, 3.0, 4.0, 5.0, 3.5])
    with_nan = [{"timestamp": 99.0, "delta": float("nan"), "buy_volume": 0,
                 "sell_volume": 0, "total_volume": 0}] + clean_bars
    result_clean = delta_percentile(clean_bars, window_bars=96)
    result_with_nan = delta_percentile(with_nan, window_bars=96)
    # NaN is the first bar (not last), so it lands in the prior pool if kept.
    # If dropped (correct), prior=[1,2,3,4,5] vs last=3.5 → 60.0 either way,
    # since NaN sits before window truncation; assert both explicitly equal
    # to confirm the NaN bar contributed nothing to the pool.
    assert result_clean == 60.0
    assert result_with_nan == 60.0


# ── Collector wiring ────────────────────────────────────────────────────────

class _FakeRegistry:
    """Registry mínimo: sirve delta_history_{tf} + cvd_percentile_{tf} por módulo."""

    def __init__(self, values: dict[tuple[str, str], object]):
        self._values = values

    def get(self, module: str, indicator: str):
        key = (module, indicator)
        if key not in self._values:
            raise KeyError(key)
        return self._values[key]


def test_collector_wires_all_three_percentile_keys_per_tf():
    delta_hist = _bars([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    values = {}
    for tf in ["1h", "4h", "1D"]:
        values[("orderflow", f"delta_history_{tf}")] = delta_hist
        values[("orderflow", f"cvd_percentile_{tf}")] = 42.0

    registry = _FakeRegistry(values)
    collector = MarketDataCollector(registry, state=None)
    snap = collector.collect()

    for tf in ["1h", "4h", "1D"]:
        assert snap[f"cvd_percentile_{tf}"] == 42.0
        assert snap[f"delta_percentile_{tf}"] == 100.0
        assert snap[f"delta_abs_percentile_{tf}"] == 100.0


def test_collector_reports_gap_when_delta_percentile_is_none():
    values = {}
    for tf in ["1h", "4h", "1D"]:
        values[("orderflow", f"delta_history_{tf}")] = _bars([1.0, 2.0])  # insufficient warmup
        values[("orderflow", f"cvd_percentile_{tf}")] = None

    registry = _FakeRegistry(values)
    collector = MarketDataCollector(registry, state=None)
    snap = collector.collect()

    for tf in ["1h", "4h", "1D"]:
        assert snap[f"delta_percentile_{tf}"] is None
        assert snap[f"delta_abs_percentile_{tf}"] is None
        assert f"orderflow.delta_percentile_{tf}" in snap["data_gaps"]
        assert f"orderflow.delta_abs_percentile_{tf}" in snap["data_gaps"]


def test_collector_handles_missing_delta_history_gracefully():
    registry = _FakeRegistry({})  # registry.get raises KeyError for everything
    collector = MarketDataCollector(registry, state=None)
    snap = collector.collect()  # must not raise

    for tf in ["1h", "4h", "1D"]:
        assert snap[f"delta_percentile_{tf}"] is None
        assert snap[f"delta_abs_percentile_{tf}"] is None
        assert snap[f"cvd_percentile_{tf}"] is None


def test_collector_degrades_when_tf_missing_from_horizon_map(monkeypatch):
    # Guards the `if window_bars is None` branch in collect(): today unreachable
    # (TIMEFRAMES ⊂ DELTA_ACCUM_BARS_BY_TF.keys()), but must degrade cleanly
    # (None + data_gaps, never raise/KeyError) if a future TF is added to
    # TIMEFRAMES without a matching DELTA_ACCUM_BARS_BY_TF entry.
    import backend.ai_analysis.collector as collector_module

    monkeypatch.setattr(collector_module, "TIMEFRAMES", ["1h", "4h", "1D", "2h"])

    values = {}
    for tf in ["1h", "4h", "1D", "2h"]:
        values[("orderflow", f"delta_history_{tf}")] = _bars([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
        values[("orderflow", f"cvd_percentile_{tf}")] = 50.0

    registry = _FakeRegistry(values)
    collector = MarketDataCollector(registry, state=None)
    snap = collector.collect()  # must not raise

    assert snap["delta_percentile_2h"] is None
    assert snap["delta_abs_percentile_2h"] is None
    assert "orderflow.delta_percentile_2h" in snap["data_gaps"]
    assert "orderflow.delta_abs_percentile_2h" in snap["data_gaps"]
    # Real TFs unaffected by the monkeypatch of an unrelated entry.
    assert snap["delta_percentile_1h"] == 100.0


# ── prompt_builder rendering ────────────────────────────────────────────────

def test_prompt_renders_pctl_not_signed_percent():
    snap = {
        "delta_1D": 5.0, "delta_percentile_1D": 87.0, "delta_abs_percentile_1D": 87.0,
        "cvd_1D": 10.0, "cvd_percentile_1D": 87.0,
        "delta_4h": 5.0, "delta_percentile_4h": 87.0, "delta_abs_percentile_4h": 87.0,
        "cvd_4h": 10.0, "cvd_percentile_4h": 87.0,
        "delta_1h": 5.0, "delta_percentile_1h": 87.0, "delta_abs_percentile_1h": 87.0,
        "cvd_1h": 10.0, "cvd_percentile_1h": 87.0,
        "system_uptime_hours": 200.0, "data_gaps": [],
    }
    builder = AnalysisPromptBuilder()
    _, prompt = builder.build(snap, {}, "")

    # Split asserts (not `or`) — each rendering must independently be present;
    # an `or` would still pass if two of the three renderings were silently
    # deleted by a future refactor.
    assert "pctl 87,0" in prompt
    assert "pctl ciclo: 87,0" in prompt
    assert "|pctl| 87,0" in prompt
    # A percentile must NEVER be rendered with pct()'s signed-percent style,
    # neither the signed form nor the bare unsigned "%" form.
    assert "+87,00%" not in prompt
    assert "87,0%" not in prompt
    assert "CÓMO LEER LOS PERCENTILES" in prompt


def test_prompt_renders_nd_for_none_percentiles_without_raising():
    snap = {
        "delta_1D": 5.0, "delta_percentile_1D": None, "delta_abs_percentile_1D": None,
        "cvd_1D": 10.0, "cvd_percentile_1D": None,
        "system_uptime_hours": 200.0, "data_gaps": ["orderflow.delta_percentile_1D"],
    }
    builder = AnalysisPromptBuilder()
    _, prompt = builder.build(snap, {}, "")  # must not raise
    assert "N/D" in prompt
