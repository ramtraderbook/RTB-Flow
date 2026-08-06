#!/usr/bin/env python3
"""Measure peak memory of eager vs streamed Cribado cache range loading.

`CacheStorage.load_range_strict` used to materialize a whole requested range
(`[self.load_strict(k) for k in keys]`), which peaked around 3.4 GB on the
176-day production cache and turned long screening ranges into a `MemoryError`.
It now streams one validated day at a time. This harness is the artifact behind
the numbers quoted in `docs/NAUTILUS_STATUS.md` and
`docs/CRIBADO_BATCH_PARALLEL_DESIGN.md`, so those figures can be re-derived
instead of taken on faith.

It builds SYNTHETIC cache days in a temp dir — no real market data, no network,
nothing read from `data/`. The absolute MB therefore depend on the shape flags
below, not on the production cache; what the harness pins is the RATIO and the
fact that streamed peak stays flat as the range grows.

Usage (default venv is enough — no nautilus_trader import on this path):

    python scripts/measure_cache_range_memory.py
    python scripts/measure_cache_range_memory.py --days 80 --snapshots-per-day 288

Reference run (40 days x 288 snapshots x 400 keys, Python 3.14, Windows):

    on-disk (gzipped):   18.3 MB
    peak eager  (list): 534.8 MB
    peak stream (lazy):  30.4 MB
    reduction         :  17.6x
    snapshots visited : 11520 both lanes (identical)
"""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend_nautilus.backtest.cache import (  # noqa: E402
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
)


def _key(date: str) -> CacheKey:
    return CacheKey(
        date=date,
        symbol="BTCUSDT",
        code_hash="measure_harness",
        actor_plan_hash="measure_harness",
        execution_mode="compat_fixed_slippage",
    )


def _day(date: str, *, snapshots: int, keys_per_snapshot: int) -> DayCache:
    return DayCache(
        key=_key(date),
        snapshots=[
            RegistrySnapshot(
                timestamp_ms=1710028800000 + i * 300_000,
                values={f"indicator_key_{k}": float(i * k) for k in range(keys_per_snapshot)},
                metadata={"boundary": "5m_bar_close"},
            )
            for i in range(snapshots)
        ],
        total_ticks=100_000,
        metadata={"warmup_days": 14, "builder": "measure_cache_range_memory"},
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=40)
    parser.add_argument(
        "--snapshots-per-day",
        type=int,
        default=288,
        help="288 = one 5m boundary snapshot per bar, i.e. a full trading day.",
    )
    parser.add_argument("--keys-per-snapshot", type=int, default=400)
    args = parser.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="rtb_cache_mem_"))
    try:
        storage = CacheStorage(tmp)
        # Deliberately NOT chronologically ordered on disk creation order; the
        # dates themselves are what matter (load_range_strict sorts internally).
        dates = [f"2026-{1 + d // 28:02d}-{1 + d % 28:02d}" for d in range(args.days)]
        for date in dates:
            storage.save(
                _day(
                    date,
                    snapshots=args.snapshots_per_day,
                    keys_per_snapshot=args.keys_per_snapshot,
                )
            )
        keys = [_key(d) for d in dates]

        on_disk_mb = sum(f.stat().st_size for f in tmp.glob("*.pkl.gz")) / 1e6
        print(
            f"days={args.days} snapshots/day={args.snapshots_per_day} "
            f"keys/snapshot={args.keys_per_snapshot}"
        )
        print(f"on-disk (gzipped): {on_disk_mb:.1f} MB")

        # (a) OLD behavior — the whole range resident at once.
        tracemalloc.start()
        resident = list(storage.load_range_strict(keys))
        visited_eager = sum(len(day.snapshots) for day in resident)
        _, peak_eager = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        del resident

        # (b) NEW behavior — one day at a time.
        tracemalloc.start()
        visited_stream = 0
        for day in storage.load_range_strict(keys):
            visited_stream += len(day.snapshots)
        _, peak_stream = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        print(
            f"\nsnapshots visited  eager={visited_eager}  streamed={visited_stream}  "
            f"identical={visited_eager == visited_stream}"
        )
        print(f"peak eager  (list): {peak_eager / 1e6:8.1f} MB")
        print(f"peak stream (lazy): {peak_stream / 1e6:8.1f} MB")
        print(f"reduction         : {peak_eager / max(peak_stream, 1):.1f}x")

        if visited_eager != visited_stream:
            print("\nFAIL: the two lanes did not visit the same snapshots.")
            return 1
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
