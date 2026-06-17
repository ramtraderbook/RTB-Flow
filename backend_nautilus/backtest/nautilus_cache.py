"""Compatibility facade for the canonical Nautilus-native cache.

Public names in this module are kept stable for callers/tests, but storage and
key policy are delegated to :mod:`backend_nautilus.backtest.cache`.
"""
from __future__ import annotations

import logging
import time as _time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from backend_nautilus.backtest.cache import (
    CACHE_DIR_DEFAULT,
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
    _compute_hash_for_backend_nautilus,
    resolve_nautilus_cache_context,
)

_log = logging.getLogger(__name__)

NAUTILUS_CACHE_DIR = CACHE_DIR_DEFAULT


def _code_hash() -> str:
    """Backward-compatible code hash helper."""
    return _compute_hash_for_backend_nautilus()


class SnapshotActor:
    """Deprecated EOD snapshot helper retained for compatibility tests/callers."""

    def __init__(self, registry: Any):
        self._registry = registry
        self.snapshots: list[dict] = []

    def capture(self, day_str: str, tick_count: int) -> dict:
        values = {}
        if hasattr(self._registry, "_store"):
            values = dict(self._registry._store)
        day_dt = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        ts_capture_ms = int((day_dt + timedelta(days=1)).timestamp() * 1000)
        snap = {"day": day_str, "ticks": tick_count, "ts_event_ms": ts_capture_ms, "values": values}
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
    """Thin compatibility wrapper over canonical :class:`CacheStorage`."""

    def __init__(self, cache_dir: Path = NAUTILUS_CACHE_DIR):
        self.cache_dir = Path(cache_dir)
        self._storage = CacheStorage(self.cache_dir)

    def _key_for(self, date: str, code_hash: str | None = None) -> CacheKey:
        context = resolve_nautilus_cache_context(code_hash=code_hash or _code_hash())
        return CacheKey(
            date=date,
            symbol=context.symbol,
            code_hash=context.code_hash,
            actor_plan_hash=context.actor_plan_hash,
            execution_mode=context.execution_mode,
        )

    def _path_for(self, date: str) -> Path:
        return self.cache_dir / self._key_for(date).file_name()

    def exists(self, date: str) -> bool:
        return self._storage.exists(self._key_for(date))

    def save(self, day: NautilusDayCache) -> None:
        key = self._key_for(day.date, code_hash=day.code_hash or None)
        snapshots = [
            RegistrySnapshot(
                timestamp_ms=int(snap.get("ts_event_ms") or snap.get("timestamp_ms") or snap.get("ts_capture_ms") or 0),
                values=dict(snap.get("values") or {}),
                metadata={k: v for k, v in snap.items() if k != "values"},
            )
            for snap in day.snapshots
        ]
        self._storage.save(DayCache(
            key=key,
            snapshots=snapshots,
            total_ticks=day.total_ticks,
            metadata={"builder": "backend_nautilus.backtest.nautilus_cache.NautilusCacheStorage", "mode": "precise"},
        ))

    def load(self, date: str) -> NautilusDayCache | None:
        day = self._storage.load(self._key_for(date))
        if day is None:
            return None
        snapshots = [
            {"ts_event_ms": snap.timestamp_ms, "values": snap.values, **snap.metadata}
            for snap in day.snapshots
        ]
        return NautilusDayCache(date=day.key.date, snapshots=snapshots, code_hash=day.key.code_hash, total_ticks=day.total_ticks)

    def list_available(self) -> list[str]:
        return self._storage.list_available()

    def check_integrity(self, current_hash: str) -> tuple[list[str], list[str]]:
        return self._storage.check_integrity(current_hash)


@dataclass
class CacheBuildReport:
    """Honest accounting of a build_nautilus_cache() run.

    Before this report existed, build_nautilus_cache() silently swallowed a
    missing aggTrades parquet (bare ``continue``) and any per-day replay
    exception (bare ``except Exception: continue``), so a partial build was
    indistinguishable from a complete one to any caller. This dataclass makes
    the gap explicit: ``is_complete`` is False whenever any requested day was
    skipped or failed.
    """

    days_requested: int = 0
    days_cached: int = 0
    days_skipped_missing_data: int = 0
    days_failed: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def is_complete(self) -> bool:
        """True only when every requested day was cached with no skips/failures."""
        return self.days_skipped_missing_data == 0 and self.days_failed == 0 and self.days_cached == self.days_requested


def _scan_chunk_days(
    chunk: list[tuple[str, int]],
    *,
    data_dir: Path,
    symbol: str,
    log_missing: bool = False,
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """Split *chunk* into (days_with_parquet, days_missing_parquet).

    Pure filesystem check — does not read/parse the parquet, only confirms
    presence. Used both by the build loop (to count+log skips honestly) and
    by tests (to exercise the skip-accounting logic without a real Nautilus
    engine).
    """
    found: list[tuple[str, int]] = []
    missing: list[tuple[str, int]] = []
    for day_str, ts_ms in chunk:
        agg_path = data_dir / symbol / "aggTrades" / f"{day_str}.parquet"
        if agg_path.exists():
            found.append((day_str, ts_ms))
        else:
            missing.append((day_str, ts_ms))
            if log_missing:
                _log.warning(
                    "Cache build: missing aggTrades parquet for %s (%s) — day skipped, "
                    "NOT counted as cached.",
                    day_str,
                    agg_path,
                )
    return found, missing


def _dates(date_from: str, date_to: str) -> list[tuple[str, int]]:
    dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    days: list[tuple[str, int]] = []
    while dt <= dt_end:
        days.append((dt.strftime("%Y-%m-%d"), int(dt.timestamp() * 1000)))
        dt += timedelta(days=1)
    return days


def build_nautilus_cache(
    date_from: str,
    date_to: str,
    *,
    symbol: str = "btcusdt",
    data_dir: str | Path = Path("data"),
    cache_dir: str | Path = NAUTILUS_CACHE_DIR,
    strategy_name: str | None = None,
    strategies_dir: str = "",
    chunk_days: int = 15,
    warmup_days: int = 14,
    execution_mode: str = "compat_fixed_slippage",
    force: bool = False,
    verbose: bool = False,
    report: CacheBuildReport | None = None,
) -> tuple[int, int, float]:
    """Replay Nautilus engine and persist canonical boundary snapshot cache.

    Returns the legacy ``(total_cached, total_ticks, elapsed)`` 3-tuple for
    backward compatibility with existing callers/tests. For honest
    accounting of skipped/failed days (missing parquet, per-day replay
    exceptions), pass a ``CacheBuildReport()`` instance via *report* — it is
    mutated in place so callers (e.g. ``scripts/build_cache_range_driver.py``)
    can assert ``report.is_complete`` instead of trusting a bare day count.
    """
    if execution_mode != "compat_fixed_slippage":
        raise ValueError("Nautilus cache builder supports compat_fixed_slippage only in Slice A")

    import pandas as pd
    from decimal import Decimal

    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument, trade_ticks_from_df
    from backend_nautilus.registry.adapter import RegistryAdapter
    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue
    from nautilus_trader.model.objects import Money

    data_path = Path(data_dir)
    cache_path = Path(cache_dir)
    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    if not strategies_dir:
        root = Path(__file__).resolve().parent.parent.parent
        strategies_dir = str(root / "backend" / "signals" / "strategies")

    all_days = _dates(date_from, date_to)
    chunks: list[list[tuple[str, int]]] = []
    for i in range(0, len(all_days), chunk_days):
        raw = all_days[i:i + chunk_days]
        if warmup_days > 0 and i > 0:
            warmup_start_ms = raw[0][1] - warmup_days * 86_400_000
            warmup_dt = datetime.fromtimestamp(warmup_start_ms / 1000, tz=timezone.utc)
            warmup: list[tuple[str, int]] = []
            for _ in range(warmup_days):
                warmup.append((warmup_dt.strftime("%Y-%m-%d"), int(warmup_dt.timestamp() * 1000)))
                warmup_dt += timedelta(days=1)
            chunks.append(warmup + raw)
        else:
            chunks.append(raw)

    config = BacktestConfig(
        strategy_file=strategies_dir,
        strategy_name=strategy_name or "",
        date_from=date_from,
        date_to=date_to,
        mode="precise",
        execution_mode=execution_mode,
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        data_dir=str(data_path),
    )

    storage = CacheStorage(cache_path)
    plan = full_actor_plan()
    context = resolve_nautilus_cache_context(
        symbol=symbol,
        execution_mode=execution_mode,
        actor_plan={
            "runtime_plan": "full_canonical",
            "plan_source": "actor_planner.full_actor_plan",
            "plan": plan.to_metadata(),
        },
    )
    total_cached, total_ticks = 0, 0
    t0 = _time.monotonic()
    if report is not None:
        report.days_requested = len(all_days)

    for chunk_idx, chunk in enumerate(chunks):
        save_start = warmup_days if warmup_days and len(chunk) > warmup_days else 0
        if verbose:
            print(f"\n[Chunk {chunk_idx + 1}/{len(chunks)}] {chunk[0][0]} -> {chunk[-1][0]} (save from {chunk[save_start][0]})")

        registry = RegistryAdapter()
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
        snapper = BarSnapshotActor(registry, instrument_id)

        actors, strat = build_raw_actors_and_strategy(
            registry=registry,
            data_dir=data_path,
            instrument_id=instrument_id,
            replay_start_ms=chunk[0][1],
            strategies_dir=strategies_dir,
            backtest_config=config,
            live_mode=False,
            verbose=verbose,
            actor_plan=plan,
        )

        engine = BacktestEngine(BacktestEngineConfig(
            trader_id=TraderId("RTB-CACHE-001"),
            logging=LoggingConfig(log_level="ERROR"),
        ))
        engine.add_venue(
            venue=Venue("BINANCE"),
            oms_type=OmsType.NETTING,
            account_type=AccountType.MARGIN,
            base_currency=USDT,
            starting_balances=[Money(500.0, USDT)],
            default_leverage=Decimal("5"),
        )
        engine.add_instrument(instrument)
        for actor in actors:
            engine.add_actor(actor)
        engine.add_actor(snapper)
        engine.add_strategy(strat)

        for day_index, (day_str, _) in enumerate(chunk):
            agg_path = data_path / symbol / "aggTrades" / f"{day_str}.parquet"
            if not agg_path.exists():
                _log.warning(
                    "Cache build: missing aggTrades parquet for %s (%s) — day skipped, "
                    "NOT counted as cached.",
                    day_str,
                    agg_path,
                )
                if report is not None:
                    report.days_skipped_missing_data += 1
                continue

            df = pd.read_parquet(str(agg_path)).sort_values("timestamp").reset_index(drop=True)
            total_ticks += len(df)
            try:
                ticks = trade_ticks_from_df(df, instrument)
                bars = bars_from_df(df, instrument)
                engine.add_data(ticks, sort=False)
                engine.add_data(bars, sort=False)
                engine.sort_data()
                snapper.clear()
                engine.run(streaming=True)
            except Exception as exc:
                _log.error("Cache build failed for %s: %s", day_str, exc, exc_info=verbose)
                if report is not None:
                    report.days_failed += 1
                    report.errors.append(f"{day_str}: {type(exc).__name__}({exc})")
                continue
            finally:
                engine.clear_data()

            if day_index < save_start:
                continue
            key = CacheKey(
                date=day_str,
                symbol=context.symbol,
                code_hash=context.code_hash,
                actor_plan_hash=context.actor_plan_hash,
                execution_mode=context.execution_mode,
            )
            if not force and storage.exists(key):
                if verbose:
                    print(f"  [{day_str}] Already cached, skipping")
                if report is not None:
                    report.days_cached += 1
                continue

            snapshots = [
                RegistrySnapshot(
                    timestamp_ms=int(snap["ts_event_ms"]),
                    values=dict(snap.get("values") or {}),
                    metadata={"boundary": "5m_bar_close", "ts_event_ns": snap.get("ts_event_ns"), "day": day_str},
                )
                for snap in snapper.snapshots
            ]
            storage.save(DayCache(
                key=key,
                snapshots=snapshots,
                total_ticks=len(df),
                metadata={
                    "builder": "backend_nautilus.backtest.nautilus_cache.build_nautilus_cache",
                    "mode": "precise",
                    "snapshot_boundary": "5m_bar_close",
                    "warmup_days": warmup_days,
                    "chunk_days": chunk_days,
                    "actor_plan": context.actor_plan,
                    "cache_dir": str(cache_path),
                    "target_strategy": strategy_name,
                },
            ))
            total_cached += 1
            if report is not None:
                report.days_cached += 1
            if verbose:
                print(f"  [{day_str}] Cached ({len(df):,} ticks, {len(snapshots)} bars)")

        try:
            engine.end()
        except Exception as exc:
            _log.warning("BacktestEngine.end() raised during cache build shutdown: %s", exc)

    elapsed = _time.monotonic() - t0
    if verbose:
        print(f"\nDone. {total_cached} day(s) in {elapsed:.1f}s | {total_ticks:,} ticks")
    return total_cached, total_ticks, elapsed
