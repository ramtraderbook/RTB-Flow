"""Parity/determinism tests for TradeVelocityCalculator/Actor (Track A, PR1).

Mirrors test_flow_ema_parity.py / test_aggtrade_extras_vpin.py structure:
byte-exact synthetic sequences, warmup/std=0 edges, sim-time-not-wall-clock,
determinism, and the NATIVE-CLOSE-* synthetic-tick guard.
"""
from __future__ import annotations

import math
import time

from backend_nautilus.indicators.orderflow.trade_velocity import (
    BUCKET_NS,
    BUCKET_SECONDS,
    ROLLING_WINDOW,
    TradeVelocityCalculator,
)

START_NS = 1_773_100_800_000_000_000  # arbitrary fixed sim-time origin (ns)


def _ts(bucket_index: int, offset_ns: int = 0) -> int:
    """Timestamp landing inside bucket `bucket_index` (0-based from START_NS)."""
    return START_NS + bucket_index * BUCKET_NS + offset_ns


def _sample_stddev(values: list[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    variance = sum((v - mean) ** 2 for v in values) / (n - 1)
    return math.sqrt(variance)


def test_import_calculator():
    """RED anchor: module/class must exist and be importable."""
    calc = TradeVelocityCalculator()
    assert calc is not None


def test_bucket_assignment_and_count_by_ts_event():
    """Trades assigned to bucket_id = ts_event // BUCKET_NS; bucket only closes
    when a trade crosses into a new bucket_id."""
    calc = TradeVelocityCalculator()

    # 3 trades in bucket 0 — no closure yet (still within the same bucket).
    assert calc.add_trade(_ts(0, 0)) is None
    assert calc.add_trade(_ts(0, 1_000_000)) is None
    assert calc.add_trade(_ts(0, 2_000_000)) is None
    assert calc._closed_bucket_count == 0

    # First trade in bucket 1 closes bucket 0 (count=3).
    result = calc.add_trade(_ts(1, 0))
    assert result is not None
    assert calc._closed_bucket_count == 1
    assert result["trade_velocity_bucket_count"] == 1
    assert result["trade_velocity_rate"] == 3 / BUCKET_SECONDS


def test_gap_buckets_counted_as_zero_rate():
    """Trades that skip several bucket_ids close the intervening buckets as
    zero-trade (rate 0.0) buckets — not silently dropped."""
    calc = TradeVelocityCalculator()

    calc.add_trade(_ts(0, 0))
    calc.add_trade(_ts(0, 1_000_000))
    # Next trade lands 4 buckets later (bucket 4) -> closes bucket 0 (count=2)
    # then buckets 1, 2, 3 as empty (rate 0.0) before opening bucket 4.
    result = calc.add_trade(_ts(4, 0))

    assert result is not None
    assert calc._closed_bucket_count == 4
    # Last closed bucket before bucket 4 opened is bucket 3, which was empty.
    assert result["trade_velocity_rate"] == 0.0
    assert result["trade_velocity_bucket_count"] == 4


def test_byte_exact_zscore_after_warmup():
    """Hand-computed z-score: bit-exact vs (rate - mean) / sample_stddev over
    the rolling deque(maxlen=ROLLING_WINDOW) of closed-bucket rates."""
    counts = [1 + (i % 5) for i in range(ROLLING_WINDOW + 1)]
    calc2 = TradeVelocityCalculator()
    rates: list[float] = []
    last_result = None
    for i, count in enumerate(counts):
        for j in range(count):
            last_result = calc2.add_trade(_ts(i, j * 1_000_000))
        if last_result is not None:
            rates.append(last_result["trade_velocity_rate"])

    # After ROLLING_WINDOW closed buckets, the (ROLLING_WINDOW+1)-th bucket's
    # close should carry a non-None z-score computed from the rolling window
    # of the PRECEDING ROLLING_WINDOW closed rates (not including itself yet,
    # since z is computed at the moment a bucket closes using the window
    # that now includes exactly that bucket).
    assert calc2._closed_bucket_count == ROLLING_WINDOW
    window_rates = [c / BUCKET_SECONDS for c in counts[:ROLLING_WINDOW]]
    mean = sum(window_rates) / len(window_rates)
    std = _sample_stddev(window_rates)
    expected_last_rate = counts[ROLLING_WINDOW - 1] / BUCKET_SECONDS
    expected_z = (expected_last_rate - mean) / std if std > 0 else 0.0

    assert last_result["trade_velocity_bucket_count"] == ROLLING_WINDOW
    assert last_result["trade_velocity_rate"] == expected_last_rate
    assert last_result["trade_velocity_z"] == expected_z


def test_warmup_z_is_none_before_n_buckets_then_flips_to_float():
    calc = TradeVelocityCalculator()
    last_result = None
    for i in range(ROLLING_WINDOW):
        last_result = calc.add_trade(_ts(i, 0))
        if i < ROLLING_WINDOW - 1:
            # closes bucket i-1 style progression; z must stay None while
            # closed_bucket_count < ROLLING_WINDOW.
            if last_result is not None:
                assert last_result["trade_velocity_z"] is None

    # One more trade to close the ROLLING_WINDOW-th bucket.
    final = calc.add_trade(_ts(ROLLING_WINDOW, 0))
    assert final is not None
    assert final["trade_velocity_bucket_count"] == ROLLING_WINDOW
    assert final["trade_velocity_z"] is not None
    assert isinstance(final["trade_velocity_z"], float)


def test_std_zero_edge_flat_rate_gives_z_zero_not_none():
    """Warm-but-flat (N closed buckets, identical rate) -> z == 0.0 exactly,
    never None, never a div-by-zero exception (Convention B, volume_analyzer.py)."""
    calc = TradeVelocityCalculator()
    captured = None
    # Every bucket (0..ROLLING_WINDOW) gets exactly 2 trades, back-to-back
    # bucket_ids (no gaps) -> constant rate -> sample std == 0 once warm.
    for i in range(ROLLING_WINDOW + 1):
        r1 = calc.add_trade(_ts(i, 0))
        r2 = calc.add_trade(_ts(i, 1_000_000))
        for r in (r1, r2):
            if r is not None:
                captured = r

    assert captured["trade_velocity_bucket_count"] == ROLLING_WINDOW
    assert captured["trade_velocity_z"] == 0.0


def test_sim_time_not_wall_clock(monkeypatch):
    """Output must depend ONLY on ts_event, never on real wall-clock delivery
    delay. Monkeypatch time.time/time.monotonic to raise if touched."""

    def _raise(*_a, **_k):
        raise AssertionError("TradeVelocityCalculator must not read wall-clock time")

    monkeypatch.setattr(time, "time", _raise)
    monkeypatch.setattr(time, "monotonic", _raise)

    calc = TradeVelocityCalculator()
    result = None
    for i in range(3):
        result = calc.add_trade(_ts(i, 0))
        calc.add_trade(_ts(i, 500_000))

    # No exception raised above proves the calculator never touched
    # time.time()/time.monotonic() despite trades "arriving" with a
    # simulated artificial delivery delay (irrelevant — only ts_event counts).
    assert calc._closed_bucket_count >= 1


def test_determinism_same_ordered_input_bit_exact_output():
    sequence = []
    for i in range(ROLLING_WINDOW + 3):
        count = 1 + (i * 7) % 6
        for j in range(count):
            sequence.append(_ts(i, j * 1_000_000))

    def _replay(seq):
        calc = TradeVelocityCalculator()
        last = None
        for ts in seq:
            r = calc.add_trade(ts)
            if r is not None:
                last = r
        return last, calc._closed_bucket_count

    result_a, count_a = _replay(sequence)
    result_b, count_b = _replay(sequence)

    assert result_a == result_b
    assert count_a == count_b


def test_no_wall_clock_imports_in_module():
    import ast
    from pathlib import Path

    module_path = Path(__file__).resolve().parents[2] / "backend_nautilus" / "indicators" / "orderflow" / "trade_velocity.py"
    tree = ast.parse(module_path.read_text(encoding="utf-8"))
    banned = {"time.time", "time.monotonic", "datetime.now"}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            call = f"{func.value.id}.{func.attr}"
            assert call not in banned, f"forbidden wall-clock call found: {call}"
