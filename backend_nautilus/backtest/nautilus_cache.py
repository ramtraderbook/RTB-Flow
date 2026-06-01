"""Nautilus-native indicator cache — SnapshotActor + Storage + Builder.

Fidelity guarantee: indicators are computed by Nautilus actors (3.0/3.1/3.3),
captured at end-of-day, and fed back to the strategy without re-running actors
or replaying ticks. Same registry values = same fidelity as full engine.

Architecture:
  aggTrades → BacktestEngine + actors → SnapshotActor captures registry
  → NautilusCacheStorage saves .pkl.gz per day
  → evaluate_from_nautilus_cache() loads & feeds to strategy
"""
from __future__ import annotations

import gzip
import hashlib
import logging
import pickle
import time as _time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

NAUTILUS_CACHE_DIR = Path("data/nautilus_indicator_cache/btcusdt_precise")


def _code_hash() -> str:
    root = Path(__file__).resolve().parent.parent
    hasher = hashlib.md5()
    for sub in ("general", "orderflow", "technical"):
        d = root / "indicators" / sub
        if d.exists():
            for py_file in sorted(d.rglob("*.py")):
                hasher.update(py_file.read_bytes())
    return hasher.hexdigest()[:16]


class SnapshotActor:
    """Captures registry state after each day's replay."""

    def __init__(self, registry: Any):
        self._registry = registry
        self.snapshots: list[dict] = []

    def capture(self, day_str: str, tick_count: int) -> dict:
        values = {}
        if hasattr(self._registry, '_store'):
            values = dict(self._registry._store)
        # Non-canonical compat path: keep metadata deterministic by day, avoid wall-clock time.
        day_dt = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        ts_capture_ms = int((day_dt + timedelta(days=1)).timestamp() * 1000)
        snap = {"day": day_str, "ticks": tick_count, "ts_capture_ms": ts_capture_ms, "values": values}
        self.snapshots.append(snap)
        return snap

    def clear(self) -> None:
        self.snapshots.clear()


@dataclass
class NautilusDayCache:
    date: str
    snapshots: list[dict]
    code_hash: str = ""
    total_ticks: int = 0


class NautilusCacheStorage:
    def __init__(self, cache_dir: Path = NAUTILUS_CACHE_DIR):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _path_for(self, date: str) -> Path:
        return self.cache_dir / f"{date}.pkl.gz"

    def exists(self, date: str) -> bool:
        return self._path_for(date).exists()

    def save(self, day: NautilusDayCache) -> None:
        data = {"date": day.date, "snapshots": day.snapshots, "code_hash": day.code_hash, "total_ticks": day.total_ticks}
        with gzip.open(str(self._path_for(day.date)), "wb") as f:
            pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)

    def load(self, date: str) -> NautilusDayCache | None:
        path = self._path_for(date)
        if not path.exists():
            return None
        with gzip.open(str(path), "rb") as f:
            data = pickle.load(f)
        return NautilusDayCache(date=data["date"], snapshots=data["snapshots"],
                                code_hash=data.get("code_hash", ""), total_ticks=data.get("total_ticks", 0))

    def list_available(self) -> list[str]:
        return sorted(f.stem.replace(".pkl", "") for f in self.cache_dir.glob("*.pkl.gz"))

    def check_integrity(self, current_hash: str) -> tuple[list[str], list[str]]:
        valid, stale = [], []
        for date in self.list_available():
            day = self.load(date)
            if day is None: continue
            (valid if day.code_hash == current_hash else stale).append(date)
        return valid, stale


def build_nautilus_cache(
    date_from: str, date_to: str, *,
    symbol: str = "btcusdt", data_dir: str | Path = Path("data"),
    cache_dir: str | Path = NAUTILUS_CACHE_DIR,
    strategy_name: str | None = None, strategies_dir: str = "",
    chunk_days: int = 15, warmup_days: int = 14,
    force: bool = False, verbose: bool = False,
) -> tuple[int, int, float]:
    """Replay Nautilus engine, capture registry snapshots. Returns (cached, ticks, seconds)."""
    import pandas as pd
    from decimal import Decimal
    from pathlib import Path as P
    DATA_DIR = P(data_dir) if not isinstance(data_dir, P) else data_dir
    CACHE_DIR = P(cache_dir) if not isinstance(cache_dir, P) else cache_dir

    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.backtest.actor_planner import plan_for_strategies, PlannerMode
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.data.catalog_helpers import make_instrument, trade_ticks_from_df, bars_from_df
    from backend_nautilus.signals.strategy_loader import load_strategies
    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue
    from nautilus_trader.model.objects import Money

    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    if not strategies_dir:
        import os; root = P(__file__).resolve().parent.parent.parent
        strategies_dir = str(root / "backend" / "signals" / "strategies")

    dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    all_days = []
    while dt <= dt_end:
        all_days.append((dt.strftime("%Y-%m-%d"), int(dt.timestamp() * 1000)))
        dt += timedelta(days=1)

    chunks = []
    for i in range(0, len(all_days), chunk_days):
        raw = all_days[i:i + chunk_days]
        if warmup_days > 0 and i > 0:
            ws = raw[0][1] - warmup_days * 86_400_000
            wd = datetime.fromtimestamp(ws / 1000, tz=timezone.utc)
            warmup = []
            for _ in range(warmup_days):
                warmup.append((wd.strftime("%Y-%m-%d"), int(wd.timestamp() * 1000)))
                wd += timedelta(days=1)
            chunks.append(warmup + raw)
        else:
            chunks.append(raw)

    config = BacktestConfig(strategy_file=strategies_dir, strategy_name=strategy_name or "",
                            date_from=date_from, date_to=date_to, mode="precise",
                            execution_mode="compat_fixed_slippage", initial_capital=500.0,
                            leverage=5, slippage_pct=0.01, taker_fee=0.00055, data_dir=str(DATA_DIR))

    storage = NautilusCacheStorage(CACHE_DIR)
    code_hash = _code_hash()
    total_cached, total_ticks = 0, 0
    t0 = _time.monotonic()

    for chunk_idx, chunk in enumerate(chunks):
        sv = chunk[warmup_days][0] if warmup_days and len(chunk) > warmup_days else chunk[0][0]
        if verbose:
            print(f"\n[Chunk {chunk_idx+1}/{len(chunks)}] {chunk[0][0]} -> {chunk[-1][0]} (save from {sv})")

        registry = RegistryAdapter()
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
        from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
        snapper = BarSnapshotActor(registry, INSTRUMENT_ID)

        if strategy_name:
            strats = load_strategies(strategies_dir, strategy_name=strategy_name)
            plan = plan_for_strategies(strats.values(), mode="precise", planner_mode=PlannerMode.WARN)
            actors, strat = build_raw_actors_and_strategy(
                registry=registry, data_dir=DATA_DIR, instrument_id=INSTRUMENT_ID,
                replay_start_ms=chunk[0][1], strategies_dir=strategies_dir,
                backtest_config=config, live_mode=False, verbose=verbose, actor_plan=plan)
        else:
            actors, strat = build_raw_actors_and_strategy(
                registry=registry, data_dir=DATA_DIR, instrument_id=INSTRUMENT_ID,
                replay_start_ms=chunk[0][1], strategies_dir=strategies_dir,
                backtest_config=config, live_mode=False, verbose=verbose)

        engine = BacktestEngine(BacktestEngineConfig(
            trader_id=TraderId("RTB-CACHE-001"), logging=LoggingConfig(log_level="ERROR")))
        engine.add_venue(venue=Venue("BINANCE"), oms_type=OmsType.NETTING,
                         account_type=AccountType.MARGIN, base_currency=USDT,
                         starting_balances=[Money(500.0, USDT)], default_leverage=Decimal("5"))
        engine.add_instrument(instrument)
        for actor in actors:
            engine.add_actor(actor)
        engine.add_actor(snapper)  # BarSnapshotActor captures registry at each 5m bar
        engine.add_strategy(strat)

        save_start = warmup_days if warmup_days and len(chunk) > warmup_days else 0

        for di, (ds, _) in enumerate(chunk):
            ap = DATA_DIR / symbol / "aggTrades" / f"{ds}.parquet"
            if not ap.exists():
                continue
            df = pd.read_parquet(str(ap)).sort_values("timestamp").reset_index(drop=True)
            total_ticks += len(df)
            try:
                ticks = trade_ticks_from_df(df, instrument)
                bars = bars_from_df(df, instrument)
                engine.add_data(ticks, sort=False)
                engine.add_data(bars, sort=False)
                engine.sort_data()
                snapper.clear()  # Reset snapshots for this day
                engine.run(streaming=True)
                engine.clear_data()
            except Exception:
                continue

            if di >= save_start and (force or not storage.exists(ds)):
                storage.save(NautilusDayCache(
                    date=ds,
                    snapshots=snapper.snapshots,  # bar-level snapshots
                    code_hash=code_hash,
                    total_ticks=len(df),
                ))
                total_cached += 1
                if verbose:
                    print(f"  [{ds}] Cached ({len(df):,} ticks, {len(snapper.snapshots)} bars)")

        try:
            engine.end()
        except Exception:
            pass

    elapsed = _time.monotonic() - t0
    if verbose:
        print(f"\nDone. {total_cached} day(s) in {elapsed:.1f}s | {total_ticks:,} ticks")
    return total_cached, total_ticks, elapsed
