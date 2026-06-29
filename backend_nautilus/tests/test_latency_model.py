"""Tests for the latency ms->ns conversion helper.

Pure-python (no nautilus_trader import) so it runs under plain pytest AND
.venv-nautilus. The actual LatencyModel construction lives at the run_backtest
call site; here we lock the conversion math and the on/off (None) semantics that
guard the zero-latency fidelity baseline.
"""

from __future__ import annotations

from backend_nautilus.backtest.latency import latency_nanos_from_ms


def test_zero_latency_returns_none_preserving_baseline() -> None:
    # All-zero must return None so the caller attaches NO LatencyModel and keeps
    # the exact zero-latency baseline (golden/determinism tests untouched).
    assert latency_nanos_from_ms(0.0) is None
    assert latency_nanos_from_ms(0.0, 0.0, 0.0, 0.0) is None


def test_negative_latency_clamped_to_zero_then_none() -> None:
    # A negative latency is meaningless and must never advance fills; clamped to 0.
    assert latency_nanos_from_ms(-5.0) is None
    assert latency_nanos_from_ms(-5.0, insert_ms=-1.0) is None


def test_base_latency_converts_ms_to_nanos() -> None:
    out = latency_nanos_from_ms(50.0)
    assert out is not None
    assert out["base_latency_nanos"] == 50_000_000
    assert out["insert_latency_nanos"] == 0
    assert out["update_latency_nanos"] == 0
    assert out["cancel_latency_nanos"] == 0


def test_all_knobs_convert_independently() -> None:
    out = latency_nanos_from_ms(base_ms=30.0, insert_ms=5.0, update_ms=2.5, cancel_ms=10.0)
    assert out == {
        "base_latency_nanos": 30_000_000,
        "insert_latency_nanos": 5_000_000,
        "update_latency_nanos": 2_500_000,
        "cancel_latency_nanos": 10_000_000,
    }


def test_only_insert_latency_still_activates_model() -> None:
    # Any single non-zero knob must produce a model (not None).
    out = latency_nanos_from_ms(0.0, insert_ms=8.0)
    assert out is not None
    assert out["base_latency_nanos"] == 0
    assert out["insert_latency_nanos"] == 8_000_000


def test_sub_millisecond_rounds_to_nearest_nanos() -> None:
    out = latency_nanos_from_ms(0.0001)  # 0.0001 ms = 100 ns
    assert out is not None
    assert out["base_latency_nanos"] == 100
