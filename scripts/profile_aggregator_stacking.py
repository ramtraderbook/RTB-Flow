"""Profiling offline determinístico de H2 (TimeframeAggregator) y H3 (StackingDetector).

Ejercita las clases REALES de producción:
  - backend.engine.aggregator.TimeframeAggregator (+ DeltaAccumulator real)
  - backend.engine.delta.calculate_delta (oráculo retirado, ver abajo)
  - backend.indicators.depth.stacking.StackingDetector (+ BookChange real)

Solo se stubbea el ENTORNO (BINANCE_API_KEY/SECRET dummy para que el
Settings() a nivel de módulo de backend.config instancie). No se modifica
código del backend ni se reimplementa nada bajo test.

NOTA post-fix: el agregador ya NO retiene trades crudos (acumuladores O(1) —
este script produjo los números que motivaron ese fix). Los benchmarks se
adaptaron para seguir siendo reproducibles CONTRA el código nuevo:
  A - memoria H2: alimenta trades sintéticos por process_trade y registra
      RSS / tracemalloc / trade_count por timeframe cada 100k trades (la
      retención ahora debe ser ~plana).
  B - latencia H2: con K trades en la vela 1D, mide get_current_state()
      (ahora O(1)) y, como referencia del path RETIRADO, calculate_delta()
      sobre una lista externa de los mismos K trades que el buffer viejo
      hubiera retenido (5 reps, mediana).
  C - memoria H3: alimenta StackingDetector.on_book_changes con un random
      walk de precio realista y registra el crecimiento de keys y RSS. Los
      BookChange usan milisegundos del reloj simulado, no time.time(): el
      detector poda por tiempo del evento (las keys deben quedar acotadas).

Escribe CSVs bajo tmp/ (gitignored) e imprime tablas resumen. Sin WebSocket,
sin backend vivo.
"""
from __future__ import annotations

import asyncio
import csv
import ctypes
import ctypes.wintypes as wintypes
import gc
import math
import os
import random
import statistics
import sys
import time
import tracemalloc
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
TMP_DIR = REPO_ROOT / "tmp"
TMP_DIR.mkdir(exist_ok=True)

# Environment stub ONLY (collaborator of backend.config, not code under test).
os.environ.setdefault("BINANCE_API_KEY", "profiling-dummy")
os.environ.setdefault("BINANCE_API_SECRET", "profiling-dummy")

from backend.config import TIMEFRAMES  # noqa: E402
from backend.engine.aggregator import TimeframeAggregator  # noqa: E402
from backend.engine.delta import DeltaAccumulator, calculate_delta  # noqa: E402
from backend.indicators.depth.book_tracker import BookChange  # noqa: E402
from backend.indicators.depth.stacking import StackingDetector  # noqa: E402

TRADES_PER_SEC = 150.0
DAY_MS = 86_400_000
DAY_START_MS = 1_750_032_000_000  # 2025-06-16 00:00:00 UTC (exact UTC day boundary)
FULL_DAY_TRADES_AT_150 = int(TRADES_PER_SEC * 86_400)  # 12,960,000

FIELD_RSS_31MIN_MB = 2864.0  # field observation: fresh process at 31 minutes


# ---------------------------------------------------------------- RSS helper
class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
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
    ]


_kernel32 = ctypes.windll.kernel32
_psapi = ctypes.windll.psapi
_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_psapi.GetProcessMemoryInfo.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
_psapi.GetProcessMemoryInfo.restype = wintypes.BOOL


def rss_mb() -> float:
    """Return current process working set (RSS equivalent on Windows) in MB."""
    counters = _PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(counters)
    handle = _kernel32.GetCurrentProcess()
    ok = _psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
    if not ok:
        return -1.0
    return counters.WorkingSetSize / (1024 * 1024)


def make_trade(i: int, ts_ms: int, price: float) -> dict:
    """Synthetic trade dict with the exact shape produced by parse_agg_trade."""
    return {
        "timestamp": ts_ms,
        "price": price,
        "quantity": 0.001 + (i % 100) * 0.0005,
        "is_buyer_maker": bool(i & 1),
        "trade_id": 2_000_000_000 + i,
    }


def deep_trade_size_bytes(trade: dict) -> int:
    """sys.getsizeof-based deep estimate of one trade dict (dict + boxed values)."""
    return sys.getsizeof(trade) + sum(sys.getsizeof(v) for v in trade.values())


def price_at(i: int, n_total: int) -> float:
    """Deterministic smooth intraday price path (no RNG needed for trades)."""
    frac = i / max(n_total, 1)
    return round(95_000.0 + 800.0 * math.sin(frac * 6 * math.pi) + 400.0 * frac, 1)


# ---------------------------------------------------------------- Benchmark A
async def benchmark_a(n_total: int = 2_700_000) -> list[dict]:
    print(f"\n=== Benchmark A (H2 memory): {n_total:,} trades through REAL "
          f"TimeframeAggregator.process_trade, tracemalloc ON ===")
    agg = TimeframeAggregator(DeltaAccumulator())  # real class, real accumulator
    buffers = agg._buffers  # read-only inspection of internal state

    gc.collect()
    tracemalloc.start(1)
    rss_base = rss_mb()
    traced_base = tracemalloc.get_traced_memory()[0]

    rows: list[dict] = []
    sample_trade_size = deep_trade_size_bytes(make_trade(123_456, DAY_START_MS, 95_000.1))
    step = 100_000
    t_start = time.perf_counter()
    prev_traced = traced_base

    for i in range(n_total):
        ts_ms = DAY_START_MS + int(i * DAY_MS / n_total)  # all inside one UTC day
        await agg.process_trade(make_trade(i, ts_ms, price_at(i, n_total)))
        fed = i + 1
        if fed % step == 0:
            traced_now = tracemalloc.get_traced_memory()[0]
            row = {
                "trades_fed": fed,
                "rss_mb": round(rss_mb(), 2),
                "rss_delta_mb": round(rss_mb() - rss_base, 2),
                "traced_mb": round((traced_now - traced_base) / 1e6, 2),
                "traced_delta_this_100k_mb": round((traced_now - prev_traced) / 1e6, 2),
                **{f"count_{tf}": buf.trade_count for tf, buf in buffers.items()},
                "trade_dict_deep_bytes": sample_trade_size,
            }
            prev_traced = traced_now
            rows.append(row)
            print(f"  {fed:>9,} trades | RSS {row['rss_mb']:8.1f} MB "
                  f"(+{row['rss_delta_mb']:7.1f}) | traced +{row['traced_mb']:8.1f} MB "
                  f"| 1D count {row['count_1D']:,}")

    tracemalloc.stop()
    elapsed = time.perf_counter() - t_start
    print(f"  feed time: {elapsed:.1f}s")

    out = TMP_DIR / "profile_h2_memory.csv"
    with out.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"  CSV -> {out}")
    return rows


# ---------------------------------------------------------------- Benchmark B
async def benchmark_b(checkpoints=(10_000, 100_000, 500_000, 1_000_000, 2_700_000)) -> list[dict]:
    print("\n=== Benchmark B (H2 latency): get_current_state() REAL (O(1) post-fix) vs "
          "calculate_delta() sobre la lista que el buffer 1D viejo retenia (tracemalloc OFF) ===")
    agg = TimeframeAggregator(DeltaAccumulator())
    buf_1d = agg._buffers["1D"]
    n_total = max(checkpoints)
    rows: list[dict] = []
    fed = 0
    # Referencia del path RETIRADO: el buffer ya no retiene trades, asi que
    # el costo O(n) del rescan viejo se mide sobre esta lista externa con
    # exactamente los mismos K trades que la vela 1D vieja hubiera pinneado.
    trades_1d: list[dict] = []

    for k in sorted(checkpoints):
        while fed < k:
            ts_ms = DAY_START_MS + int(fed * DAY_MS / n_total)
            trade = make_trade(fed, ts_ms, price_at(fed, n_total))
            trades_1d.append(trade)
            await agg.process_trade(trade)
            fed += 1
        assert buf_1d.trade_count == k, f"1D trade_count {buf_1d.trade_count} != K {k}"

        state_times, delta_times = [], []
        for _ in range(5):
            t0 = time.perf_counter()
            agg.get_current_state()          # ALL timeframes, as _periodic_delta_broadcast does
            state_times.append((time.perf_counter() - t0) * 1000)
            t0 = time.perf_counter()
            calculate_delta(trades_1d)       # retired O(n) rescan, external list
            delta_times.append((time.perf_counter() - t0) * 1000)

        row = {
            "k_trades_1d": k,
            "get_current_state_median_ms": round(statistics.median(state_times), 3),
            "get_current_state_max_ms": round(max(state_times), 3),
            "calculate_delta_1d_median_ms": round(statistics.median(delta_times), 3),
            **{f"count_{tf}": b.trade_count for tf, b in agg._buffers.items()},
        }
        rows.append(row)
        print(f"  K={k:>9,} | get_current_state median {row['get_current_state_median_ms']:9.2f} ms"
              f" | calculate_delta(1D) median {row['calculate_delta_1d_median_ms']:9.2f} ms")

    out = TMP_DIR / "profile_h2_latency.csv"
    with out.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"  CSV -> {out}")
    return rows


# ---------------------------------------------------------------- Benchmark C
def benchmark_c(sim_hours: float = 24.0, updates_per_sec: int = 10,
                levels_per_update: int = 30, max_wall_seconds: float = 600.0) -> dict:
    print(f"\n=== Benchmark C (H3): REAL StackingDetector.on_book_changes, "
          f"random-walk day ({updates_per_sec} updates/s x {levels_per_update} levels) ===")
    rng = random.Random(42)
    detector = StackingDetector()  # real class
    mid = 95_000.0

    gc.collect()
    rss_base = rss_mb()
    rows: list[dict] = []
    total_updates = int(sim_hours * 3600 * updates_per_sec)
    report_every = total_updates // 48  # ~every 30 sim-minutes
    t_wall0 = time.perf_counter()
    truncated_at_updates = None

    for u in range(total_updates):
        # Random-walk mid price at $0.10 tick; daily range ends up in the
        # observed $100-$1500 band for BTC.
        mid += rng.choice((-0.1, 0.0, 0.1)) * rng.randint(0, 20)
        detector.set_price(mid)
        changes = []
        for _ in range(levels_per_update):
            offset = round(rng.uniform(-500, 500), 1)  # levels across visible book
            price = round(mid + offset, 1)
            side = "bid" if offset < 0 else "ask"
            change_type = rng.choice(
                ("EXECUTION", "REMOVED_LEVEL", "STACKING", "NEW_LEVEL", "STACKING", "NEW_LEVEL"))
            changes.append(BookChange(
                price=price, side=side, qty_before=1.0, qty_after=1.5, qty_delta=0.5,
                change_type=change_type, trade_volume=0.2,
                timestamp=DAY_START_MS + int(u * 1000 / updates_per_sec)))
        detector.on_book_changes(changes, {}, {})

        if (u + 1) % report_every == 0:
            sim_s = (u + 1) / updates_per_sec
            row = {
                "sim_hours": round(sim_s / 3600, 3),
                "updates_fed": u + 1,
                "exec_ts_keys": len(detector._execution_timestamps),
                "refreshing_cand_keys": len(detector._refreshing_candidates),
                "confirmed_refreshing_keys": len(detector._confirmed_refreshing),
                "rss_mb": round(rss_mb(), 2),
                "rss_delta_mb": round(rss_mb() - rss_base, 2),
            }
            rows.append(row)
            print(f"  sim {row['sim_hours']:6.2f} h | exec keys {row['exec_ts_keys']:>7,} "
                  f"| refresh keys {row['refreshing_cand_keys']:>7,} "
                  f"| RSS +{row['rss_delta_mb']:7.1f} MB")
            if time.perf_counter() - t_wall0 > max_wall_seconds:
                truncated_at_updates = u + 1
                print("  [wall-time budget hit, truncating full-fidelity run; "
                      "extrapolating key growth with pure price-path model]")
                break

    # Measured per-key retained bytes: dict entry + float key + deque(maxlen=20) + floats.
    if detector._execution_timestamps:
        some_deque = next(iter(detector._execution_timestamps.values()))
        per_key_bytes = (sys.getsizeof(detector._execution_timestamps)
                         / max(len(detector._execution_timestamps), 1)
                         + sys.getsizeof(0.0)
                         + sys.getsizeof(some_deque)
                         + len(some_deque) * sys.getsizeof(0.0))
    else:
        per_key_bytes = 0.0

    # Cheap pure-path model of DISTINCT price keys for the remainder of the day
    # (key creation only needs the set of prices seen with EXECUTION/REMOVED or
    # refresh-eligible STACKING; identical walk statistics, no detector cost).
    full_day_keys = rows[-1]["exec_ts_keys"] if rows else 0
    if truncated_at_updates is not None:
        rng2 = random.Random(42)
        mid2, seen = 95_000.0, set()
        for _ in range(total_updates):
            mid2 += rng2.choice((-0.1, 0.0, 0.1)) * rng2.randint(0, 20)
            for _ in range(levels_per_update):
                offset = round(rng2.uniform(-500, 500), 1)
                if rng2.choice((True, True, False, False, False, False)):  # exec share
                    seen.add(round(mid2 + offset, 1))
        full_day_keys = len(seen)

    out = TMP_DIR / "profile_h3_stacking.csv"
    with out.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"  CSV -> {out}")

    return {
        "rows": rows,
        "per_key_bytes": per_key_bytes,
        "full_day_keys_estimate": full_day_keys,
        "truncated_at_updates": truncated_at_updates,
        "total_updates_planned": total_updates,
    }


# ---------------------------------------------------------------- Summary
def summarize(rows_a: list[dict], rows_b: list[dict], res_c: dict) -> None:
    print("\n" + "=" * 78)
    print("SUMMARY")
    print("=" * 78)

    # --- H2 memory
    traced_per_100k = [r["traced_delta_this_100k_mb"] for r in rows_a[1:]]  # skip warm-up row
    mb_per_100k = statistics.median(traced_per_100k)
    last_a = rows_a[-1]
    full_day_mb = mb_per_100k * FULL_DAY_TRADES_AT_150 / 100_000
    print(f"\n[H2 memory] median traced retention: {mb_per_100k:.2f} MB per 100k trades "
          f"(post-fix esperado: ~0 — el agregador ya no retiene trades)")
    print(f"  at {last_a['trades_fed']:,} trades: RSS +{last_a['rss_delta_mb']:.1f} MB, "
          f"traced +{last_a['traced_mb']:.1f} MB, 1D trade_count {last_a['count_1D']:,}")
    print(f"  one trade dict deep size: {last_a['trade_dict_deep_bytes']} bytes "
          f"(referencia del costo por trade del buffer retirado)")
    print(f"  extrapolated FULL 1D bar at 150 trades/s ({FULL_DAY_TRADES_AT_150:,} trades): "
          f"~{full_day_mb:,.0f} MB si se retuviera como antes del fix")
    trades_31min = int(TRADES_PER_SEC * 31 * 60)
    mb_31min = mb_per_100k * trades_31min / 100_000
    print(f"  31 minutes at 150 trades/s = {trades_31min:,} trades -> "
          f"~{mb_31min:.0f} MB retained (field obs: {FIELD_RSS_31MIN_MB:.0f} MB RSS)")

    # --- H2 latency
    print("\n[H2 latency] get_current_state() every 5s on the event loop:")
    for r in rows_b:
        print(f"  K={r['k_trades_1d']:>9,} -> {r['get_current_state_median_ms']:9.2f} ms "
              f"(calculate_delta 1D alone: {r['calculate_delta_1d_median_ms']:.2f} ms)")
    last_b = rows_b[-1]
    ms_per_trade = last_b["get_current_state_median_ms"] / last_b["k_trades_1d"]
    k_1000 = int(1000 / ms_per_trade)
    k_5000 = int(5000 / ms_per_trade)
    print(f"  linear fit: {ms_per_trade * 1e6:.1f} ns/trade "
          f"-> crosses 1000 ms at K~{k_1000:,}, 5000 ms at K~{k_5000:,}")
    print(f"  full day at 150 trades/s puts K={FULL_DAY_TRADES_AT_150:,} in the 1D buffer "
          f"-> projected {ms_per_trade * FULL_DAY_TRADES_AT_150:,.0f} ms per call")

    # --- H3
    per_key = res_c["per_key_bytes"]
    day_keys = res_c["full_day_keys_estimate"]
    day_mb = day_keys * per_key * 2 / 1e6  # x2: _execution_timestamps + _refreshing_candidates upper bound
    last_c = res_c["rows"][-1]
    print(f"\n[H3] StackingDetector price-keyed dicts:")
    print(f"  measured at sim {last_c['sim_hours']:.2f} h: {last_c['exec_ts_keys']:,} exec keys, "
          f"{last_c['refreshing_cand_keys']:,} refresh keys, RSS +{last_c['rss_delta_mb']:.1f} MB")
    print(f"  ~{per_key:.0f} retained bytes/key; full-day distinct keys ~{day_keys:,} "
          f"-> upper bound ~{day_mb:.1f} MB/day (~{day_mb / 24:.2f} MB/hour)")
    print(f"  vs field +1300 MB in 31 min: shortfall factor ~"
          f"{1300 / max(day_mb * (31 / (24 * 60)), 1e-9):,.0f}x")


async def main() -> None:
    print(f"Python {sys.version.split()[0]} | repo {REPO_ROOT}")
    print(f"Real objects exercised: TimeframeAggregator, DeltaAccumulator, "
          f"calculate_delta, StackingDetector, BookChange")
    rows_b = await benchmark_b()
    rows_a = await benchmark_a()
    res_c = benchmark_c()
    summarize(rows_a, rows_b, res_c)


if __name__ == "__main__":
    asyncio.run(main())
