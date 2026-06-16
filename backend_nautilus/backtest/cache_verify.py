"""Cache-vs-fresh spot-check helper for the Nautilus indicator cache.

This module is the SINGLE shared implementation for both the range driver's
verify gate (scripts/build_cache_range_driver.py) and fidelity tests (e.g.
test_warmup_boundary_fidelity.py in PR-2).  Keeping one implementation
prevents drift between "what the driver checks" and "what the tests check"
(design risk #5 mitigation, WS-A.3).

Usage::

    from backend_nautilus.backtest.cache_verify import spot_check_day_against_fresh

    # Raises SpotCheckError on mismatch; returns None on success.
    spot_check_day_against_fresh(
        cache_dir=Path("/data/nautilus_cache"),
        day="2026-03-10",
        context=context,
        data_dir=Path("/data"),
    )
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend_nautilus.backtest.cache import CacheContext

_log = logging.getLogger(__name__)


class SpotCheckError(RuntimeError):
    """Raised when a spot-check comparison detects divergence or a setup failure.

    Attributes:
        day: The YYYY-MM-DD date that was being checked.
        reason: Human-readable description of the failure.
    """

    def __init__(self, reason: str, *, day: str = "") -> None:
        super().__init__(reason)
        self.day = day
        self.reason = reason


def spot_check_day_against_fresh(
    cache_dir: Path,
    day: str,
    context: "CacheContext",
    *,
    data_dir: Path,
    symbol: str = "btcusdt",
    strategies_dir: str | None = None,
    tolerance: float = 0.0,
) -> None:
    """Compare cached indicator values for one day against a fresh Nautilus replay.

    Loads the DayCache stored in *cache_dir* for *day*, runs a one-day fresh
    Nautilus replay through the full canonical actor plan, and asserts that every
    5m bar-close snapshot has bit-equal indicator values (within *tolerance*).

    This is the same comparison logic used by the fidelity tests — sharing one
    implementation prevents the driver and the tests from drifting apart.

    Args:
        cache_dir: Directory where ``CacheStorage`` files live.
        day: Date to verify, as ``YYYY-MM-DD``.
        context: Resolved ``CacheContext`` from ``resolve_nautilus_cache_context()``.
        data_dir: Root data directory containing ``<symbol>/aggTrades/<day>.parquet``.
        symbol: Trading symbol folder name under *data_dir* (default ``"btcusdt"``).
        strategies_dir: Path to YAML strategies directory; uses project default if
            omitted (the range driver always passes None, relying on the default).
        tolerance: Float comparison tolerance.  Default ``0.0`` enforces bit-equality
            (same float representation).  Use a small positive value only for tests
            that cannot achieve true bit-equality.

    Raises:
        SpotCheckError: When the cached and fresh snapshots differ in count, timestamp,
            or any indicator value; also raised for missing cache or missing parquet.
    """
    import pandas as pd

    from backend_nautilus.backtest.cache import CacheKey, CacheStorage

    storage = CacheStorage(Path(cache_dir))
    key = CacheKey(
        date=day,
        symbol=context.symbol,
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )
    day_cache = storage.load(key)
    if day_cache is None:
        raise SpotCheckError(
            f"No cached data for {day} under current context (code_hash={context.code_hash}). "
            f"cache_dir={cache_dir}",
            day=day,
        )

    agg_path = Path(data_dir) / symbol / "aggTrades" / f"{day}.parquet"
    if not agg_path.exists():
        raise SpotCheckError(
            f"aggTrades not found for {day}: {agg_path}",
            day=day,
        )

    # ── Fresh Nautilus replay ──────────────────────────────────────────────────
    from datetime import datetime, timezone
    from decimal import Decimal

    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument, trade_ticks_from_df
    from backend_nautilus.registry.adapter import RegistryAdapter

    data_dir = Path(data_dir)
    _strats = strategies_dir or str(data_dir.parent / "backend" / "signals" / "strategies")
    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

    registry = RegistryAdapter()
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    plan = full_actor_plan()

    day_dt = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    replay_start_ms = int(day_dt.timestamp() * 1000)

    config = BacktestConfig(
        strategy_file=_strats,
        strategy_name="",
        date_from=day,
        date_to=day,
        mode="precise",
        execution_mode="compat_fixed_slippage",
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        data_dir=str(data_dir),
    )

    actors, strat = build_raw_actors_and_strategy(
        registry=registry,
        data_dir=data_dir,
        instrument_id=INSTRUMENT_ID,
        replay_start_ms=replay_start_ms,
        strategies_dir=_strats,
        backtest_config=config,
        live_mode=False,
        verbose=False,
        actor_plan=plan,
    )

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("RTB-SPOTCHECK-001"),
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
    snapper = BarSnapshotActor(registry, INSTRUMENT_ID)
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_actor(snapper)
    engine.add_strategy(strat)

    df = pd.read_parquet(str(agg_path))
    df = df.sort_values("timestamp").reset_index(drop=True)
    ticks = trade_ticks_from_df(df, instrument)
    bars = bars_from_df(df, instrument)
    engine.add_data(ticks, sort=False)
    engine.add_data(bars, sort=False)
    engine.sort_data()
    snapper.clear()
    engine.run(streaming=True)

    fresh_snaps: list[dict] = snapper.snapshots
    cached_snaps = day_cache.snapshots

    # ── Comparison ────────────────────────────────────────────────────────────
    if len(fresh_snaps) != len(cached_snaps):
        raise SpotCheckError(
            f"Snapshot count mismatch for {day}: "
            f"fresh={len(fresh_snaps)} cached={len(cached_snaps)}",
            day=day,
        )

    for i, (fresh, cached) in enumerate(zip(fresh_snaps, cached_snaps)):
        fresh_ts = int(fresh.get("ts_event_ms", 0))
        cached_ts = cached.timestamp_ms
        if abs(fresh_ts - cached_ts) > 1:
            raise SpotCheckError(
                f"Timestamp mismatch at snapshot[{i}] for {day}: "
                f"fresh={fresh_ts} cached={cached_ts}",
                day=day,
            )

        fresh_vals: dict = dict(fresh.get("values") or {})
        cached_vals: dict = dict(cached.values)

        all_keys = set(fresh_vals) | set(cached_vals)
        mismatches: list[str] = []
        for k in sorted(all_keys):
            fv = fresh_vals.get(k)
            cv = cached_vals.get(k)
            if fv is None and cv is None:
                continue
            if fv is None or cv is None:
                mismatches.append(f"{k}: fresh={fv!r} cached={cv!r}")
                continue
            try:
                if abs(float(fv) - float(cv)) > tolerance:
                    mismatches.append(f"{k}: fresh={fv!r} cached={cv!r}")
            except (TypeError, ValueError):
                if fv != cv:
                    mismatches.append(f"{k}: fresh={fv!r} cached={cv!r}")

        if mismatches:
            raise SpotCheckError(
                f"Value mismatch at snapshot[{i}] (ts={cached_ts}) for {day}. "
                f"First {min(5, len(mismatches))} diverging keys: {mismatches[:5]}",
                day=day,
            )

    _log.info("spot_check OK for %s: %d snapshots bit-equal", day, len(cached_snaps))
