"""Offline profiling benchmark for the depth-recorder flush paths (H1: heap leak).

Hypothesis under test (H1): every flush of DepthL2RawRecorder / DepthHFRecorder
performs a read-modify-write of the ENTIRE day parquet file, so peak memory per
flush scales with hours-elapsed-in-the-UTC-day, not with a bounded window.

This script exercises the REAL production code paths (no reimplementation):
  - DepthL2RawRecorder._write_rows_by_date         (diff + checkpoint writes)
  - DepthL2RawRecorder._materialize_and_write_parquet (checkpoint sort + write)
  - DepthL2RawRecorder._read_parquet_normalized    (called internally on merge)
  - DepthHFRecorder._write_parquet                 (flat 82-col snapshot writes)

No WebSocket, no live backend, fully deterministic synthetic rows.

Usage:
    python scripts/profile_recorder_flush.py            # full run
    python scripts/profile_recorder_flush.py --quick    # reduced scale smoke run

Output: tmp/recorder_flush_profile.csv (one row per measured flush) + summary.
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import ctypes.wintypes as wintypes
import gc
import os
import shutil
import sys
import time
import tracemalloc

# Make the worktree root importable regardless of cwd.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from backend.recorder.depth_l2_raw_recorder import (  # noqa: E402
    CHECKPOINT_COLS,
    DIFF_COLS,
    DepthL2RawRecorder,
)
from backend.recorder.depth_hf_recorder import ALL_COLS, DepthHFRecorder  # noqa: E402

MB = 1024 * 1024
BASE_TS_MS = 1783555200000  # 2026-07-09 00:00:00 UTC — all rows land in ONE day file
OUT_DIR = os.path.join(_ROOT, "tmp", "profile_recorder_flush")
CSV_PATH = os.path.join(_ROOT, "tmp", "recorder_flush_profile.csv")

CSV_FIELDS = [
    "experiment", "iteration", "rows_in_file_before", "file_mb_before",
    "batch_rows", "rss_before_mb", "rss_after_mb", "rss_after_gc_mb",
    "peak_wss_lifetime_mb", "private_bytes_after_mb",
    "tracemalloc_peak_mb", "tracemalloc_current_after_gc_mb", "wall_s",
]


# ── RSS via Win32 (no psutil available) ─────────────────────────────────────

class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


try:
    import psutil
    _PROC = psutil.Process()
except ImportError:
    _PROC = None

_psapi = ctypes.WinDLL("psapi")
_kernel32 = ctypes.WinDLL("kernel32")
_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_psapi.GetProcessMemoryInfo.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX), wintypes.DWORD,
]
_psapi.GetProcessMemoryInfo.restype = wintypes.BOOL


def mem_info() -> tuple[float, float, float]:
    """Return (working_set_mb, peak_working_set_lifetime_mb, private_bytes_mb)."""
    counters = PROCESS_MEMORY_COUNTERS_EX()
    counters.cb = ctypes.sizeof(counters)
    handle = _kernel32.GetCurrentProcess()
    if _psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
        return (
            counters.WorkingSetSize / MB,
            counters.PeakWorkingSetSize / MB,
            counters.PrivateUsage / MB,
        )
    if _PROC is not None:
        mi = _PROC.memory_info()
        return (mi.rss / MB, getattr(mi, "peak_wset", -1) / MB, mi.private / MB)
    return (-1.0, -1.0, -1.0)


# ── Synthetic row builders (schemas match production exactly) ────────────────

def make_diff_rows(n: int, start_seq: int, levels_per_side: int = 30) -> list[dict]:
    """Diff rows matching DIFF_COLS with object-dtype Python list columns."""
    rows = []
    for i in range(n):
        seq = start_seq + i
        prices_b = [110000.0 - j * 0.5 - (seq % 97) * 0.01 for j in range(levels_per_side)]
        prices_a = [110000.5 + j * 0.5 + (seq % 97) * 0.01 for j in range(levels_per_side)]
        qtys = [round(0.001 + (j * 7 + seq) % 50 * 0.037, 4) for j in range(levels_per_side)]
        rows.append({
            "timestamp": BASE_TS_MS + seq * 100,  # 100ms cadence
            "U": seq * 10,
            "u": seq * 10 + 9,
            "pu": seq * 10 - 1,
            "bid_prices": prices_b,
            "bid_qtys": qtys,
            "ask_prices": prices_a,
            "ask_qtys": list(qtys),
        })
    return rows


def make_checkpoint_entries(n: int, start_idx: int, book_levels: int) -> list[dict]:
    """Raw checkpoint entries as enqueued by on_depth: unsorted full-book snapshot.

    These go through _materialize_and_write_parquet -> _checkpoint_row (real sort).
    """
    entries = []
    for i in range(n):
        idx = start_idx + i
        bids = [[110000.0 - j * 0.5, round(0.001 + (j + idx) % 40 * 0.05, 4)]
                for j in range(book_levels)]
        asks = [[110000.5 + j * 0.5, round(0.001 + (j + idx) % 40 * 0.05, 4)]
                for j in range(book_levels)]
        entries.append({
            "snapshot": {"bids": bids, "asks": asks},
            "timestamp": BASE_TS_MS + idx * 5000,  # 5s cadence
            "last_u": idx * 10 + 9,
        })
    return entries


def make_hf_rows(n: int, start_idx: int) -> list[dict]:
    """Flat 82-column snapshot rows matching DepthHFRecorder ALL_COLS."""
    rows = []
    for i in range(n):
        idx = start_idx + i
        row = {"timestamp": BASE_TS_MS + idx * 1000, "mark_price": 110000.0 + idx % 500}
        for j in range(20):
            row[f"bid_price_{j}"] = 110000.0 - j * 100
            row[f"bid_qty_{j}"] = round(1.0 + (idx + j) % 30 * 0.1, 4)
            row[f"ask_price_{j}"] = 110100.0 + j * 100
            row[f"ask_qty_{j}"] = round(1.0 + (idx + j) % 30 * 0.1, 4)
        rows.append(row)
    return rows


# ── Measurement harness ──────────────────────────────────────────────────────

def _day_state(day_file: str) -> tuple[int, float]:
    """(rows, MB) already persisted for the day — supports BOTH layouts:
    the legacy flat `{date}.parquet` file and the sharded `{date}/` dir
    (one `{first_ts}-{last_ts}.{ns}.parquet` per flush)."""
    rows = 0
    size = 0
    found = False
    candidates = []
    if os.path.exists(day_file):
        candidates.append(day_file)
    day_dir = day_file[: -len(".parquet")]
    if os.path.isdir(day_dir):
        candidates.extend(
            os.path.join(day_dir, f) for f in os.listdir(day_dir)
            if f.endswith(".parquet") and not f.startswith("tmp")
        )
    for path in candidates:
        found = True
        size += os.path.getsize(path)
        try:
            import pyarrow.parquet as pq
            rows += pq.ParquetFile(path).metadata.num_rows
        except Exception:
            pass
    return (rows if found else -1), size / MB


def measure_flush(writer, csv_writer, csv_fh, experiment: str, iteration: int,
                  day_file: str, batch_rows: int) -> dict:
    """Run one real flush (writer callable), record memory + timing around it."""
    rows_before, file_mb_before = _day_state(day_file)

    gc.collect()
    tracemalloc.reset_peak()
    rss_before, _, _ = mem_info()
    t0 = time.perf_counter()
    writer()  # <-- the REAL production flush code path
    wall = time.perf_counter() - t0
    rss_after, peak_wss, _ = mem_info()
    _, tm_peak = tracemalloc.get_traced_memory()
    gc.collect()
    rss_after_gc, _, priv_after = mem_info()
    tm_current_after_gc, _ = tracemalloc.get_traced_memory()

    rec = {
        "experiment": experiment,
        "iteration": iteration,
        "rows_in_file_before": rows_before,
        "file_mb_before": round(file_mb_before, 2),
        "batch_rows": batch_rows,
        "rss_before_mb": round(rss_before, 1),
        "rss_after_mb": round(rss_after, 1),
        "rss_after_gc_mb": round(rss_after_gc, 1),
        "peak_wss_lifetime_mb": round(peak_wss, 1),
        "private_bytes_after_mb": round(priv_after, 1),
        "tracemalloc_peak_mb": round(tm_peak / MB, 1),
        "tracemalloc_current_after_gc_mb": round(tm_current_after_gc / MB, 1),
        "wall_s": round(wall, 3),
    }
    csv_writer.writerow(rec)
    csv_fh.flush()
    print(f"  [{experiment}] it={iteration} file_rows={rows_before} file_mb={file_mb_before:.1f} "
          f"rss {rss_before:.0f}->{rss_after:.0f}->gc {rss_after_gc:.0f} MB "
          f"tm_peak={tm_peak / MB:.0f} MB tm_after_gc={tm_current_after_gc / MB:.0f} MB "
          f"wall={wall:.2f}s", flush=True)
    return rec


# ── Experiments ──────────────────────────────────────────────────────────────

def run_diff_experiment(csv_writer, csv_fh, quick: bool) -> None:
    """Diff day file growing 0h -> ~8h; measured flush = realistic 2000-row batch.

    Real scale: ~10 diffs/s -> 36,000/h -> 288,000 rows after 8h.
    Growth uses the real function in 20k-row batches (10 coalesced flush cycles)
    to keep total wall time bounded (the RMW is O(n^2) if done 2000 at a time);
    the MEASURED flush after each growth step is the realistic 2000-row batch.
    """
    exp_dir = os.path.join(OUT_DIR, "l2_diff")
    shutil.rmtree(exp_dir, ignore_errors=True)
    os.makedirs(exp_dir, exist_ok=True)
    rec = DepthL2RawRecorder(data_dir=exp_dir)
    day_file = os.path.join(exp_dir, "2026-07-09.parquet")

    growth_batch = 20_000 if not quick else 10_000
    steps = 14 if not quick else 4  # 14 * 20k = 280k rows ~ 8h at 10/s
    seq = 0
    print(f"\n== EXPERIMENT diff (growth {growth_batch}/step, {steps} steps) ==", flush=True)
    for step in range(steps + 1):
        # Measured realistic flush: 2000 diff rows (production buffer_size).
        batch = make_diff_rows(2000, seq)
        seq += 2000
        measure_flush(
            lambda: rec._write_rows_by_date(batch, exp_dir, DIFF_COLS),
            csv_writer, csv_fh, "l2_diff", step, day_file, 2000,
        )
        if step < steps:
            grow = make_diff_rows(growth_batch, seq)
            seq += growth_batch
            rec._write_rows_by_date(grow, exp_dir, DIFF_COLS)
            del grow
            gc.collect()


def run_checkpoint_experiment(csv_writer, csv_fh, book_levels: int, level_cap: int,
                              hours: int, quick: bool) -> None:
    """Checkpoint day file growing 0h -> `hours`h at 5s cadence (720 rows/h).

    Measured flush = realistic 60-row batch (5 min of checkpoints) through
    _materialize_and_write_parquet (the genuine executor path incl. book sort).
    """
    name = f"l2_ckpt_N{book_levels}_cap{level_cap}"
    exp_dir = os.path.join(OUT_DIR, name)
    shutil.rmtree(exp_dir, ignore_errors=True)
    os.makedirs(os.path.join(exp_dir, "btcusdt"), exist_ok=True)
    rec = DepthL2RawRecorder(data_dir=exp_dir, level_cap=level_cap)
    ckpt_dir = rec._checkpoint_dir
    os.makedirs(ckpt_dir, exist_ok=True)
    day_file = os.path.join(ckpt_dir, "2026-07-09.parquet")

    if quick:
        hours = min(hours, 2)
    idx = 0
    print(f"\n== EXPERIMENT {name} ({hours}h, 720 ckpts/h) ==", flush=True)

    def flush_entries(entries):
        rec._materialize_and_write_parquet([], entries)

    for hour in range(hours + 1):
        batch = make_checkpoint_entries(60, idx, book_levels)  # 5 min worth
        idx += 60
        measure_flush(
            lambda: flush_entries(batch),
            csv_writer, csv_fh, name, hour, day_file, 60,
        )
        if hour < hours:
            grow = make_checkpoint_entries(660, idx, book_levels)  # rest of the hour
            idx += 660
            flush_entries(grow)
            del grow
            gc.collect()


def run_hf_experiment(csv_writer, csv_fh, quick: bool) -> None:
    """HF recorder: flat rows, 1/s -> 3600/h -> 28,800 after 8h.

    Measured flush = 300 rows (periodic 5-min flush). Growth = 3300 rows/h.
    """
    exp_dir = os.path.join(OUT_DIR, "hf")
    shutil.rmtree(exp_dir, ignore_errors=True)
    os.makedirs(exp_dir, exist_ok=True)
    rec = DepthHFRecorder(data_dir=exp_dir)
    os.makedirs(rec._depth_dir, exist_ok=True)
    day_file = os.path.join(rec._depth_dir, "2026-07-09.parquet")

    hours = 8 if not quick else 2
    idx = 0
    print(f"\n== EXPERIMENT hf ({hours}h, 3600 rows/h) ==", flush=True)
    for hour in range(hours + 1):
        batch = make_hf_rows(300, idx)
        idx += 300
        measure_flush(
            lambda: rec._write_parquet(batch),
            csv_writer, csv_fh, "hf", hour, day_file, 300,
        )
        if hour < hours:
            grow = make_hf_rows(3300, idx)
            idx += 3300
            rec._write_parquet(grow)
            del grow
            gc.collect()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true", help="reduced-scale smoke run")
    args = parser.parse_args()

    os.makedirs(os.path.dirname(CSV_PATH), exist_ok=True)
    tracemalloc.start()

    with open(CSV_PATH, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()

        t_start = time.perf_counter()
        run_diff_experiment(writer, fh, args.quick)
        run_checkpoint_experiment(writer, fh, book_levels=500, level_cap=0, hours=8, quick=args.quick)
        run_checkpoint_experiment(writer, fh, book_levels=2000, level_cap=0, hours=8, quick=args.quick)
        run_checkpoint_experiment(writer, fh, book_levels=5000, level_cap=0, hours=4, quick=args.quick)
        run_checkpoint_experiment(writer, fh, book_levels=2000, level_cap=50, hours=8, quick=args.quick)
        run_hf_experiment(writer, fh, args.quick)
        total = time.perf_counter() - t_start

    print(f"\nDone in {total:.0f}s. Results: {CSV_PATH}", flush=True)


if __name__ == "__main__":
    main()
