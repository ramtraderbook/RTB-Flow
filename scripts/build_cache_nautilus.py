#!/usr/bin/env python3
"""Build indicator stream cache for Nautilus backtester.

Replays aggTrades through the Nautilus engine once, capturing registry
snapshots at 5m bar intervals. Subsequent strategy evaluations can load
the cache and skip tick-by-tick actor dispatch — ~50-200x faster.

Architecture:
  Replay ticks through all needed actors ONCE
    → Capture registry snapshots at each 5m bar close
    → Save as compressed day files (YYYY-MM-DD.pkl.gz)

Usage:
  python scripts/build_cache_nautilus.py --from 2026-01-01 --to 2026-06-30
  python scripts/build_cache_nautilus.py --from 2026-03-01 --to 2026-03-15 --strategy momentum_long

The strategy argument is optional metadata for operator traceability. Slice A
always builds with the full canonical actor plan so the cache key and payload do
not falsely validate a strategy-specific partial actor set as reusable cache.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"

for _p in [NAUTILUS_ROOT, PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
sys.path.insert(0, NAUTILUS_ROOT)
sys.path.insert(0, PROJECT_ROOT)

# Windows consoles default to cp1252 and crash on the Unicode glyphs this script
# prints (→, ✓, etc.). Force UTF-8 so the operator can build the cache on Windows.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Build Nautilus indicator stream cache",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--from", dest="date_from", required=True, help="Start date YYYY-MM-DD")
    p.add_argument("--to", dest="date_to", required=True, help="End date YYYY-MM-DD")
    p.add_argument("--strategy", default=None, help="Strategy name (optional, for targeted actor set)")
    p.add_argument("--symbol", default="btcusdt")
    p.add_argument("--data-dir", default=os.path.join(PROJECT_ROOT, "data"))
    p.add_argument("--strategies-dir", default=os.path.join(PROJECT_ROOT, "backend", "signals", "strategies"))
    p.add_argument("--cache-dir", default=os.path.join(PROJECT_ROOT, "data", "nautilus_indicator_cache", "btcusdt_precise"))
    p.add_argument("--chunk-days", type=int, default=30, help="Days per continuous chunk. Default: 30")
    p.add_argument("--warmup-days", type=int, default=14, help="Warmup days before each chunk. Default: 14")
    p.add_argument(
        "--workers",
        type=int,
        default=min(8, os.cpu_count() or 4),
        help=(
            "Parallel worker processes (default: min(8, cpu_count)). "
            "Each worker builds one independent chunk in its own process — "
            "Windows spawn-safe. At --workers 1 behavior is identical to the "
            "previous sequential implementation."
        ),
    )
    p.add_argument("--verbose", "-v", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="Show plan without executing")
    p.add_argument("--force", action="store_true", help="Re-convert already cached days")
    return p.parse_args()


def _parse_dates(from_s: str, to_s: str) -> list[tuple[str, int]]:
    dt = datetime.strptime(from_s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(to_s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    result = []
    while dt <= dt_end:
        result.append((dt.strftime("%Y-%m-%d"), int(dt.timestamp() * 1000)))
        dt += timedelta(days=1)
    return result


def _chunk_days(days: list[tuple[str, int]], chunk_size: int, warmup: int) -> list[list[tuple[str, int]]]:
    """Split days into chunks with warmup prefix."""
    if chunk_size <= 0:
        return [days]
    chunks = []
    for i in range(0, len(days), chunk_size):
        raw = days[i:i + chunk_size]
        if warmup > 0:
            warmup_start = raw[0][1] - warmup * 86_400_000
            warmup_days = []
            w_dt = datetime.fromtimestamp(warmup_start / 1000, tz=timezone.utc)
            for w in range(warmup):
                warmup_days.append((w_dt.strftime("%Y-%m-%d"), int(w_dt.timestamp() * 1000)))
                w_dt += timedelta(days=1)
            chunks.append(warmup_days + raw)
        else:
            chunks.append(raw)
    return chunks


def _build_chunk(
    chunk_days: list[tuple[str, int]],
    save_from_day: str,
    args: argparse.Namespace,
) -> tuple[int, int, float]:
    """Replay a chunk of days through the Nautilus engine and capture snapshots.

    Returns (days_cached, total_ticks, elapsed_seconds).

    The chunk-level skip guard (WS-A.1) resolves save_dates and the canonical
    cache context BEFORE importing or building the engine.  If all save-days
    already exist under the current canonical key and --force is not set, the
    function returns (0, 0, 0.0) immediately without spawning actors or replaying
    any ticks.  --force bypasses the guard unconditionally.
    """
    from backend_nautilus.backtest.cache import (
        CacheStorage,
        CacheKey,
        DayCache,
        RegistrySnapshot,
        resolve_nautilus_cache_context,
    )
    from backend_nautilus.backtest.actor_planner import full_actor_plan

    # ── Chunk-level skip guard (WS-A.1) ──────────────────────────────────────
    # Compute save_dates and resolve the canonical cache context ABOVE the engine
    # build so we can skip tick-by-tick replay when all days are already cached.
    save_dates: set[str] = set()
    first_save_ms = 0
    if save_from_day:
        save_dt = datetime.strptime(save_from_day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        first_save_ms = int(save_dt.timestamp() * 1000)
    for d, _ in chunk_days:
        d_ms = int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
        if first_save_ms == 0 or d_ms >= first_save_ms:
            save_dates.add(d)

    plan = full_actor_plan()
    cache_context = resolve_nautilus_cache_context(
        symbol=args.symbol,
        execution_mode="compat_fixed_slippage",
        actor_plan={
            "runtime_plan": "full_canonical",
            "plan_source": "actor_planner.full_actor_plan",
            "plan": plan.to_metadata(),
        },
    )
    storage = CacheStorage(Path(args.cache_dir))

    if not args.force and save_dates:
        cached_keys = [
            CacheKey(
                date=d,
                symbol=cache_context.symbol,
                code_hash=cache_context.code_hash,
                actor_plan_hash=cache_context.actor_plan_hash,
                execution_mode=cache_context.execution_mode,
                engine_order_hash=cache_context.engine_order_hash,
            )
            for d in save_dates
        ]
        if all(storage.exists(k) for k in cached_keys):
            if args.verbose:
                print(f"  [skip] All {len(save_dates)} save-day(s) already cached — skipping engine build")
            return (0, 0, 0.0)
    # ── end skip guard ────────────────────────────────────────────────────────

    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.registry.adapter import RegistryAdapter

    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue
    from nautilus_trader.model.objects import Money
    from decimal import Decimal

    import pandas as pd

    from backend_nautilus.data.catalog_helpers import make_instrument, trade_ticks_from_df, bars_from_df
    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor

    DATA_DIR = Path(args.data_dir)
    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    STRATEGIES_DIR = args.strategies_dir

    registry = RegistryAdapter()
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)

    config = BacktestConfig(
        strategy_file=STRATEGIES_DIR,
        strategy_name=args.strategy or "",
        date_from=chunk_days[0][0],
        date_to=chunk_days[-1][0],
        mode="precise",
        execution_mode="compat_fixed_slippage",
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        data_dir=str(DATA_DIR),
    )

    actors, strat = build_raw_actors_and_strategy(
        registry=registry, data_dir=DATA_DIR, instrument_id=INSTRUMENT_ID,
        replay_start_ms=chunk_days[0][1], strategies_dir=STRATEGIES_DIR,
        backtest_config=config, live_mode=False, verbose=args.verbose,
        actor_plan=plan,
    )

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("RTB-CACHE-001"),
        logging=LoggingConfig(log_level="ERROR"),
    ))
    engine.add_venue(
        venue=Venue("BINANCE"), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
        base_currency=USDT, starting_balances=[Money(500.0, USDT)],
        default_leverage=Decimal("5"),
    )
    snapper = BarSnapshotActor(registry, INSTRUMENT_ID)
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_actor(snapper)
    engine.add_strategy(strat)

    days_cached = 0
    total_ticks = 0

    for day_str, _ in chunk_days:
        agg_path = DATA_DIR / args.symbol / "aggTrades" / f"{day_str}.parquet"
        if not agg_path.exists():
            continue

        df = pd.read_parquet(str(agg_path))
        df = df.sort_values("timestamp").reset_index(drop=True)
        total_ticks += len(df)

        try:
            ticks = trade_ticks_from_df(df, instrument)
            bars = bars_from_df(df, instrument)
            engine.add_data(ticks, sort=False)
            engine.add_data(bars, sort=False)
            engine.sort_data()
            snapper.clear()
            engine.run(streaming=True)
            engine.clear_data()

        except Exception as exc:
            if args.verbose:
                import traceback
                traceback.print_exc()
            continue

        if day_str in save_dates:
            snapshots_list = [
                RegistrySnapshot(
                    timestamp_ms=int(snap["ts_event_ms"]),
                    values=dict(snap.get("values") or {}),
                    metadata={"boundary": "5m_bar_close", "day": day_str, "ts_event_ns": snap.get("ts_event_ns")},
                )
                for snap in snapper.snapshots
            ]

            key = CacheKey(
                date=day_str,
                symbol=cache_context.symbol,
                code_hash=cache_context.code_hash,
                actor_plan_hash=cache_context.actor_plan_hash,
                execution_mode=cache_context.execution_mode,
                engine_order_hash=cache_context.engine_order_hash,
            )

            day_cache = DayCache(
                key=key,
                snapshots=snapshots_list,
                total_ticks=len(df),
                metadata={
                    "builder": "scripts/build_cache_nautilus.py",
                    "mode": "precise",
                    "snapshot_boundary": "5m_bar_close",
                    "warmup_days": args.warmup_days,
                    "chunk_days": args.chunk_days,
                    "actor_plan": cache_context.actor_plan,
                    "cache_dir": str(args.cache_dir),
                    "target_strategy": args.strategy,
                },
            )

            # Check if already cached and skip unless forced
            if not args.force and storage.exists(key):
                if args.verbose:
                    print(f"  [{day_str}] Already cached, skipping")
            else:
                storage.save(day_cache)
                days_cached += 1

    return days_cached, total_ticks, 0.0


def _build_chunk_worker(
    args_tuple: tuple,
) -> tuple[str, float, str | None, int, int]:
    """Top-level worker for multiprocessing.Pool — Windows spawn-safe.

    Must be a module-level function so that ``multiprocessing`` (spawn mode on
    Windows) can pickle it. ``argparse.Namespace`` is picklable, so the full
    ``args`` object is safe to pass.

    Args:
        args_tuple: (chunk_days, save_from_day, args) where args is the parsed
                    argparse.Namespace from parse_args().

    Returns:
        (label, elapsed_seconds, error_or_None, days_cached, total_ticks)
    """
    import time as _time
    chunk_days_list, save_from_day, args = args_tuple
    label = f"{chunk_days_list[0][0]} -> {chunk_days_list[-1][0]} (save from {save_from_day})"
    t0 = _time.monotonic()
    try:
        cached, ticks, _ = _build_chunk(chunk_days_list, save_from_day, args)
        return (label, _time.monotonic() - t0, None, cached, ticks)
    except Exception as exc:
        import traceback as _tb
        return (label, _time.monotonic() - t0, f"{exc}\n{_tb.format_exc()}", 0, 0)


def _get_registry_keys(registry: Any) -> list[str]:
    """Extract known keys from the registry adapter."""
    keys = []
    if hasattr(registry, '_values'):
        keys = list(registry._values.keys())
    return keys


def main() -> None:
    from backend_nautilus.backtest.cache import resolve_nautilus_cache_context

    args = parse_args()
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=log_level, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")

    days = _parse_dates(args.date_from, args.date_to)
    cache_context = resolve_nautilus_cache_context(symbol=args.symbol, execution_mode="compat_fixed_slippage")

    print(f"\nIndicator Cache Builder — Nautilus")
    print(f"  Range:   {args.date_from} → {args.date_to} ({len(days)} days)")
    print(f"  Cache:   {args.cache_dir}")
    print(f"  Symbol:  {cache_context.symbol}")
    print(f"  Mode:    {cache_context.execution_mode}")
    print(f"  Code:    {cache_context.code_hash}")
    print(f"  Plan:    {cache_context.actor_plan_hash} (full canonical)")
    if args.strategy:
        print(f"  Strategy hint: {args.strategy} (metadata only; cache remains full canonical)")

    chunks = _chunk_days(days, args.chunk_days, args.warmup_days)
    workers = max(1, args.workers)
    print(f"  Chunks:  {len(chunks)} (chunk={args.chunk_days}d, warmup={args.warmup_days}d)")
    print(f"  Workers: {workers}")

    if args.dry_run:
        print("\n[Dry-run] Would process:")
        print(f"  Validation key: symbol={cache_context.symbol} execution_mode={cache_context.execution_mode} code_hash={cache_context.code_hash} actor_plan_hash={cache_context.actor_plan_hash}")
        for i, chunk in enumerate(chunks):
            save_days = chunk[args.warmup_days:] if args.warmup_days > 0 and len(chunk) > args.warmup_days else chunk
            warmup_days = chunk[:args.warmup_days] if args.warmup_days > 0 else []
            print(f"  Chunk {i+1}: warmup {len(warmup_days)}d {warmup_days[0][0] if warmup_days else 'none'} → {warmup_days[-1][0] if warmup_days else 'none'} | save {len(save_days)}d {save_days[0][0]} → {save_days[-1][0]}")
        return

    total_cached = 0
    total_ticks = 0
    t0 = time.monotonic()

    # Build a list of (chunk_days, save_from_day) tuples for dispatch
    chunk_tasks = []
    for chunk in chunks:
        save_from = chunk[args.warmup_days][0] if args.warmup_days > 0 and len(chunk) > args.warmup_days else chunk[0][0]
        chunk_tasks.append((chunk, save_from))

    chunk_failed = False  # WS-B.4: track sequential failures for exit-code honesty

    if workers == 1 or len(chunks) == 1:
        # Sequential path — exits 1 on any chunk failure (WS-B.4).
        for i, (chunk, save_from) in enumerate(chunk_tasks):
            range_str = f"{chunk[0][0]} -> {chunk[-1][0]}"
            print(f"\n[Chunk {i+1}/{len(chunks)}] {range_str} (save from {save_from})")
            try:
                cached, ticks, _ = _build_chunk(chunk, save_from, args)
                total_cached += cached
                total_ticks += ticks
                print(f"  Cached: {cached}d | Ticks: {ticks:,}")
            except Exception as exc:
                chunk_failed = True
                print(f"  ERROR: {exc}")
                if args.verbose:
                    import traceback
                    traceback.print_exc()
    else:
        # Parallel path — independent chunks dispatched via multiprocessing.Pool.
        # _build_chunk_worker is module-level (picklable) for Windows spawn safety.
        import multiprocessing as _mp

        worker_args = [(chunk, save_from, args) for chunk, save_from in chunk_tasks]
        n_total = len(chunks)
        completed = 0
        failed = 0

        print(f"\n[Parallel] Dispatching {n_total} chunks to {workers} worker(s)...")
        with _mp.Pool(processes=workers) as pool:
            for label, elapsed, err, cached, ticks in pool.imap_unordered(
                _build_chunk_worker, worker_args
            ):
                completed += 1
                progress = f"[{completed}/{n_total}]"
                if err:
                    failed += 1
                    first_line = err.splitlines()[0] if err else "unknown error"
                    print(f"  {progress} {label} FAILED ({elapsed:.1f}s): {first_line}")
                    if args.verbose:
                        print(err)
                else:
                    total_cached += cached
                    total_ticks += ticks
                    print(f"  {progress} {label} ok ({elapsed:.1f}s) cached={cached}d ticks={ticks:,}")

        if failed:
            print(f"\n[WARNING] {failed}/{n_total} chunk(s) failed — re-run to retry those days.")
            chunk_failed = True

    # WS-B.4: exit 1 on any chunk failure (sequential or parallel) so CI
    # pipelines detect the error instead of seeing a misleading exit code 0.
    if chunk_failed:
        elapsed = time.monotonic() - t0
        print(f"\n{'='*60}")
        print(f"FAILED. {total_cached} day(s) cached before failure. Elapsed: {elapsed:.1f}s")
        print(f"{'='*60}")
        sys.exit(1)

    elapsed = time.monotonic() - t0
    print(f"\n{'='*60}")
    print(f"Done. {total_cached} day(s) in {elapsed:.1f}s")
    print(f"Total ticks: {total_ticks:,}")
    print(f"Cache: {args.cache_dir}")
    print(f"Validation key: symbol={cache_context.symbol} execution_mode={cache_context.execution_mode} code_hash={cache_context.code_hash} actor_plan_hash={cache_context.actor_plan_hash}")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
