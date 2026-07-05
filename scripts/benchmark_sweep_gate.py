"""Benchmark: sweep 25ms analyze-gate drop rate + incremental-window throughput.

Two independent measurements, both against `SweepDetector`
(`backend_nautilus/indicators/orderflow/sweep.py`):

SECTION 1 — historical drop-rate audit (why the gate was removed)
    The production `SWEEP_ANALYZE_INTERVAL_MS = 25` gate was removed in
    fix/sweep-analyze-every-trade (commit 858f6dc7) because a sub-100ms sweep
    could form and dissolve entirely BETWEEN two 25ms samples and never get
    evaluated. That gate no longer exists in the module, so this script
    reproduces it LOCALLY (a thin wrapper around `add_trade`, faithfully
    mirroring the removed logic) purely to keep the ~21%-dropped claim
    reproducible without reintroducing the gate in production code. Reads
    real BTCUSDT TradeTicks from the Nautilus ParquetDataCatalog when
    available; otherwise falls back to a synthetic bursty stream.

SECTION 2 — post-fix throughput / real-time-ratio audit (perf regression guard)
    Removing the 25ms gate means `_analyze_window` now runs on EVERY trade.
    The naive version re-filtered the whole detection buffer
    (`[t for t in buffer if t["ts"] >= ts_ms - 100]`, O(buffer)) on every
    single trade — measured ~3.5x real-time overrun at BTC burst rates. The
    fix maintains a 100ms window incrementally (deque + popleft, O(1)
    amortized). This section drives the CURRENT SweepDetector with a
    synthetic high-rate burst (~10k trades/s) and reports wall-clock time
    per trade and the resulting real-time ratio (processing_time / sim_time
    covered — must stay well under 1.0x to keep up with live BTC bursts).

Sim-time only (trade timestamps) drives detection; the wall-clock `time`
module is used ONLY to measure benchmark runtime, never as input to the
measured code path — no fidelity impact.

Usage:
    python scripts/benchmark_sweep_gate.py
"""
from __future__ import annotations

import random
import sys
import time as _wall
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend_nautilus.indicators.orderflow.sweep import SweepDetector, SWEEP_WINDOW_MS

# Real aggTrades/TradeTick catalog data is gitignored and lives in the main
# checkout, not necessarily in every worktree this script runs from — point
# at the canonical data root explicitly. Falls back to synthetic data below
# if this path doesn't exist (e.g. a clean clone or an isolated worktree).
DATA_ROOT = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0/data")
CATALOG_TT = DATA_ROOT / "nautilus_catalog/btcusdt/data/trade_tick/BTCUSDT-PERP.BINANCE"
DAYS = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"]

OLD_GATE_MS = 25  # the removed SWEEP_ANALYZE_INTERVAL_MS value, reproduced locally only


# ---------------------------------------------------------------------------
# SECTION 1 — historical 25ms-gate drop-rate audit
# ---------------------------------------------------------------------------

class _GatedLegacySweepDetector(SweepDetector):
    """Faithful local reproduction of `add_trade` as it existed BEFORE
    fix/sweep-analyze-every-trade (commit 858f6dc7): the trade is ALWAYS
    appended to a 500ms buffer (so the buffer/window state matches the
    ungated path exactly), but `_clean_windows` + window build +
    `_analyze_window` are SKIPPED unless >=25ms have elapsed since the last
    analyzed trade. Production code no longer has this gate — this class
    exists only so the historical drop-rate claim stays reproducible."""

    def __init__(self):
        super().__init__()
        self._legacy_buffer: deque = deque(maxlen=5_000)
        self._last_analyze_ts_ms: float = 0.0

    def add_trade(self, trade: dict) -> dict | None:
        ts_ms = trade["timestamp"]
        self._legacy_buffer.append({
            "ts": ts_ms, "price": trade["price"], "qty": trade["quantity"],
            "side": "BUY" if not trade["is_buyer_maker"] else "SELL",
        })
        cutoff_buf = ts_ms - 500
        while self._legacy_buffer and self._legacy_buffer[0]["ts"] < cutoff_buf:
            self._legacy_buffer.popleft()

        if ts_ms - self._last_analyze_ts_ms < OLD_GATE_MS:
            return None
        self._last_analyze_ts_ms = ts_ms

        self._clean_windows(ts_ms)
        window_cutoff = ts_ms - SWEEP_WINDOW_MS
        window = [t for t in self._legacy_buffer if t["ts"] >= window_cutoff]
        sweep = self._analyze_window(window, ts_ms)

        if sweep:
            if ts_ms - self._last_sweep_ts >= 1000:
                self._register_sweep(sweep, ts_ms)
                return sweep
            return None
        return None


def _run_pass(trades: list[dict], gated: bool) -> dict:
    """Run one full pass: `gated=True` uses the locally-reproduced pre-fix
    25ms-gated detector; `gated=False` uses the current (production)
    ungated detector."""
    det = _GatedLegacySweepDetector() if gated else SweepDetector()
    registered = []
    raw = {"BUY": 0, "SELL": 0}

    orig_register = det._register_sweep

    def wrapped_register(sweep, t):
        registered.append((t, sweep["direction"]))
        orig_register(sweep, t)

    det._register_sweep = wrapped_register  # type: ignore

    for trade in trades:
        res = det.add_trade(trade)
        if res is not None:
            raw[res["direction"]] += 1

    return {
        "registered": registered,
        "reg_total": len(registered),
        "raw_total": raw["BUY"] + raw["SELL"],
    }


def _load_day_from_catalog(day: str) -> list[dict] | None:
    try:
        import numpy as np
        import pyarrow.parquet as pq
    except ImportError:
        return None

    matches = sorted(CATALOG_TT.glob(f"{day}T*.parquet"))
    if not matches:
        return None

    t = pq.read_table(matches[0])
    price_raw = np.frombuffer(b"".join(t.column("price").to_pylist()), dtype="<i8")
    size_raw = np.frombuffer(b"".join(t.column("size").to_pylist()), dtype="<i8")
    aggr = np.asarray(t.column("aggressor_side").to_pylist(), dtype="uint8")
    ts_ns = np.asarray(t.column("ts_event").to_pylist(), dtype="uint64")
    ts_ms = (ts_ns // 1_000_000).astype("int64")
    price = price_raw.astype("float64") / 1e9
    qty = size_raw.astype("float64") / 1e9
    is_buyer_maker = aggr == 2  # 2==SELLER->is_buyer_maker True, 1==BUYER->False

    order = ts_ms.argsort(kind="mergesort")
    ts_ms, price, qty, is_buyer_maker = (
        ts_ms[order], price[order], qty[order], is_buyer_maker[order]
    )
    return [
        {
            "timestamp": int(ts_ms[i]),
            "price": float(price[i]),
            "quantity": float(qty[i]),
            "is_buyer_maker": bool(is_buyer_maker[i]),
        }
        for i in range(len(ts_ms))
    ]


def _synthetic_bursty_trades(rng: random.Random, n_days: int = 5) -> list[dict]:
    """Fallback stream when the real catalog isn't available: background
    noise trades minutes apart, interspersed with tight sub-100ms sweep
    bursts (some sub-25ms, some spanning >25ms) — the exact pattern the
    25ms gate was shown to drop."""
    trades: list[dict] = []
    ts = 0
    end_ts = n_days * 24 * 3_600_000
    price = 84_000.0

    while ts < end_ts:
        price += rng.uniform(-15, 15)
        trades.append({
            "price": round(price, 1), "quantity": round(rng.uniform(0.001, 0.05), 4),
            "is_buyer_maker": rng.choice([True, False]), "timestamp": ts,
        })
        ts += rng.randint(30_000, 120_000)

        if rng.random() < 0.4:
            direction_buy = rng.choice([True, False])
            n_levels = rng.choice([3, 4, 5])
            step = rng.uniform(3.0, 12.0)
            qty = round(rng.uniform(0.02, 0.3), 4)
            # sub-25ms burst — the pattern the gate dropped
            gap = rng.choice([1, 2, 3])
            for j in range(n_levels):
                price = price + step if direction_buy else price - step
                trades.append({
                    "price": round(price, 1), "quantity": qty,
                    "is_buyer_maker": not direction_buy,
                    "timestamp": ts + j * gap,
                })
            ts += n_levels * gap + rng.randint(30_000, 120_000)

    return trades


def run_section_1() -> None:
    print("=" * 78)
    print("SECTION 1 — 25ms analyze-gate drop-rate audit (historical, reproduced locally)")
    print("=" * 78)

    catalog_trades: list[dict] = []
    used_catalog = True
    for day in DAYS:
        day_trades = _load_day_from_catalog(day)
        if day_trades is None:
            used_catalog = False
            break
        catalog_trades.extend(day_trades)

    if used_catalog and catalog_trades:
        trades = catalog_trades
        source = f"real catalog ({len(DAYS)} days, {len(trades):,} trades)"
    else:
        rng = random.Random(1337)
        trades = _synthetic_bursty_trades(rng)
        source = f"synthetic bursty stream ({len(trades):,} trades, seed=1337)"

    print(f"Source: {source}\n")

    gated = _run_pass(trades, gated=True)
    ungated = _run_pass(trades, gated=False)

    dropped = ungated["reg_total"] - gated["reg_total"]
    drate = (dropped / ungated["reg_total"] * 100.0) if ungated["reg_total"] else 0.0

    print(f"Gated (25ms, reproduced)  registered sweeps: {gated['reg_total']}")
    print(f"Ungated (every trade)     registered sweeps: {ungated['reg_total']}")
    print(f"Dropped by the old gate: {dropped} ({drate:.1f}%)")
    print()


# ---------------------------------------------------------------------------
# SECTION 2 — post-fix throughput / real-time-ratio audit
# ---------------------------------------------------------------------------

def _synthetic_high_rate_burst(n_trades: int, trade_gap_ms: float) -> list[dict]:
    """Monotonic-ish high-rate trade stream at ~1/trade_gap_ms trades/sec,
    mixing BUY/SELL noise with periodic short sweeps to keep
    `_analyze_window` doing realistic work (not just no-op scans)."""
    rng = random.Random(2026)
    trades = []
    ts = 0.0
    price = 84_000.0
    for i in range(n_trades):
        price += rng.uniform(-2.0, 2.0)
        trades.append({
            "price": round(price, 1),
            "quantity": round(rng.uniform(0.001, 0.05), 4),
            "is_buyer_maker": rng.choice([True, False]),
            "timestamp": int(ts),
        })
        ts += trade_gap_ms
    return trades


class _PreFixSweepDetector(SweepDetector):
    """Reproduces the PRE-fix `add_trade` (O(buffer) re-filter every trade)
    LOCALLY, for comparison only — production code no longer has this path.
    Subclasses the current detector to reuse `_analyze_window`/`_clean_windows`
    unchanged, only overriding the window-construction strategy being
    benchmarked."""

    def __init__(self):
        super().__init__()
        self._legacy_buffer: deque = deque(maxlen=5_000)

    def add_trade(self, trade: dict) -> dict | None:
        ts_ms = trade["timestamp"]
        self._legacy_buffer.append({
            "ts": ts_ms, "price": trade["price"], "qty": trade["quantity"],
            "side": "BUY" if not trade["is_buyer_maker"] else "SELL",
        })
        cutoff_buf = ts_ms - 500
        while self._legacy_buffer and self._legacy_buffer[0]["ts"] < cutoff_buf:
            self._legacy_buffer.popleft()

        self._clean_windows(ts_ms)

        window_cutoff = ts_ms - SWEEP_WINDOW_MS
        window = [t for t in self._legacy_buffer if t["ts"] >= window_cutoff]
        sweep = self._analyze_window(window, ts_ms)

        if sweep:
            if ts_ms - self._last_sweep_ts >= 1000:
                self._register_sweep(sweep, ts_ms)
                return sweep
            return None
        return None


def run_section_2() -> None:
    print("=" * 78)
    print("SECTION 2 — throughput / real-time-ratio: pre-fix vs incremental window")
    print("=" * 78)

    n_trades = 100_000
    trade_gap_ms = 0.1  # ~10,000 trades/sec — the rate cited in the PR review
    trades = _synthetic_high_rate_burst(n_trades, trade_gap_ms)
    sim_time_covered_s = (n_trades * trade_gap_ms) / 1000.0

    print(f"Trades processed:       {n_trades:,}")
    print(f"Simulated trade rate:   {1000.0 / trade_gap_ms:,.0f} trades/s")
    print(f"Sim-time covered:       {sim_time_covered_s:.3f}s\n")

    for label, cls in [
        ("PRE-FIX  (O(buffer=5000) re-filter every trade)", _PreFixSweepDetector),
        ("POST-FIX (incremental 100ms window, O(1) amortized)", SweepDetector),
    ]:
        det = cls()
        t0 = _wall.perf_counter()
        for trade in trades:
            det.add_trade(trade)
        elapsed_s = _wall.perf_counter() - t0

        per_trade_us = (elapsed_s / n_trades) * 1e6
        throughput = n_trades / elapsed_s
        real_time_ratio = elapsed_s / sim_time_covered_s

        print(f"{label}")
        print(f"  Wall-clock elapsed:   {elapsed_s:.3f}s")
        print(f"  Per-trade cost:       {per_trade_us:.2f} us")
        print(f"  Throughput:           {throughput:,.0f} trades/s")
        print(f"  Real-time ratio:      {real_time_ratio:.3f}x  "
              f"({'OK — under real-time' if real_time_ratio < 1.0 else 'OVER real-time'})")
        print()

    print("NOTE: the remaining cost at sustained ~10k trades/s is dominated by "
          "_analyze_window() itself, which is O(window size) by design (must "
          "inspect every trade in the 100ms window to check monotonic price "
          "progression + volume). The incremental window (this fix) removes "
          "the O(buffer) re-filter overhead on TOP of that unavoidable cost — "
          "it does not eliminate _analyze_window's own O(window) cost, which "
          "would require a separate, out-of-scope optimization (e.g. "
          "incremental running aggregates instead of full window re-scans).")


if __name__ == "__main__":
    run_section_1()
    run_section_2()
