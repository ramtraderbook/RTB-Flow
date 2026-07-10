"""Regression test for the DepthL2RawRecorder flush memory peak (heap-leak fix).

The old writer did a read-modify-write of the ENTIRE day parquet on every
flush: transient allocation peak measured at ~4.4 MB per 1,000 rows already in
the file (object-dtype list columns), i.e. peak grew linearly with
hours-elapsed-in-the-UTC-day and a single flush late in the day crossed the
supervisor's 2500 MB RSS recycle threshold.

The sharded writer must keep the flush peak BATCH-BOUNDED: flat across a sweep
of pre-existing day sizes, and small in absolute terms.
"""
from __future__ import annotations

import gc
import tempfile
import tracemalloc

from backend.recorder.depth_l2_raw_recorder import DIFF_COLS, DepthL2RawRecorder

MB = 1024 * 1024
BASE_TS_MS = 1768478400000  # 2026-01-15T12:00:00Z — all rows land in one UTC day
LEVELS_PER_SIDE = 20
BATCH_ROWS = 2000  # production buffer_size default


def _make_diff_rows(n: int, start_seq: int) -> list[dict]:
    rows = []
    for i in range(n):
        seq = start_seq + i
        prices_b = [110000.0 - j * 0.5 for j in range(LEVELS_PER_SIDE)]
        prices_a = [110000.5 + j * 0.5 for j in range(LEVELS_PER_SIDE)]
        qtys = [round(0.001 + (j * 7 + seq) % 50 * 0.037, 4) for j in range(LEVELS_PER_SIDE)]
        rows.append({
            "timestamp": BASE_TS_MS + seq * 100,
            "U": seq * 10,
            "u": seq * 10 + 9,
            "pu": seq * 10 - 1,
            "bid_prices": prices_b,
            "bid_qtys": qtys,
            "ask_prices": prices_a,
            "ask_qtys": list(qtys),
        })
    return rows


def _measured_flush_peak_mb(rec: DepthL2RawRecorder, out_dir: str, batch: list[dict]) -> float:
    """tracemalloc peak (MB) of ONE production flush write."""
    gc.collect()
    already_tracing = tracemalloc.is_tracing()
    if not already_tracing:
        tracemalloc.start()
    tracemalloc.reset_peak()
    rec._write_rows_by_date(batch, out_dir, DIFF_COLS)
    _, peak = tracemalloc.get_traced_memory()
    if not already_tracing:
        tracemalloc.stop()
    return peak / MB


def test_flush_peak_is_flat_regardless_of_rows_already_in_the_day() -> None:
    """THE regression test for the profiled bug: flush ONE realistic batch on
    top of day states holding progressively more rows; the allocation peak
    must stay flat (batch-bounded), not grow with the pre-existing rows.

    Pre-existing sizes 10k/40k/80k rows are scaled-down hour equivalents
    (~10 diffs/s -> 36k rows/h); with the old RMW writer they yield peaks of
    roughly 45/175/350 MB (~4.4 MB per 1,000 pre-existing rows) — an obvious
    linear slope that fails both assertions below.
    """
    pre_sizes = [10_000, 40_000, 80_000]
    peaks: dict[int, float] = {}
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        import os
        os.makedirs(rec._diff_dir, exist_ok=True)

        seq = 0
        grown = 0
        for target in pre_sizes:
            # Grow the day through the REAL production writer (layout-agnostic),
            # in 20k-row chunks to bound wall time.
            while grown < target:
                chunk = min(20_000, target - grown)
                rec._write_rows_by_date(_make_diff_rows(chunk, seq), rec._diff_dir, DIFF_COLS)
                seq += chunk
                grown += chunk
                gc.collect()

            batch = _make_diff_rows(BATCH_ROWS, seq)
            seq += BATCH_ROWS
            grown += BATCH_ROWS
            peaks[target] = _measured_flush_peak_mb(rec, rec._diff_dir, batch)

    # Absolute bound: one 2000-row flush must never need tens of MB.
    for target, peak in peaks.items():
        assert peak < 50.0, (
            f"flush peak {peak:.1f} MB with {target} pre-existing rows — "
            f"the flush is reading the whole day back (RMW regression); peaks={peaks}"
        )

    # Flatness bound: the peak must not scale with pre-existing day size.
    ratio = max(peaks.values()) / max(min(peaks.values()), 0.001)
    assert ratio < 1.5, (
        f"flush peak grows with day size (ratio {ratio:.2f}): {peaks} — RMW regression"
    )
