"""Nautilus-native cache evaluator for SCREENING-only strategy runs.

This path never mixes cache with fresh replay: all requested days are strictly
validated before strategy evaluation starts.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from backend_nautilus.backtest.cache import (
    CACHE_DIR_DEFAULT,
    CACHE_SCHEMA_VERSION,
    CACHE_SOURCE_NAUTILUS_NATIVE,
    SCREENING_USAGE_MARKER,
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
    resolve_nautilus_cache_context,
)

_log = logging.getLogger(__name__)


def _requested_dates(date_from: str, date_to: str) -> list[str]:
    dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dates: list[str] = []
    while dt <= dt_end:
        dates.append(dt.strftime("%Y-%m-%d"))
        dt += timedelta(days=1)
    return dates


def _cache_stats(
    *,
    cache_dir: Path,
    requested_dates: list[str],
    validated_dates: list[str],
    code_hash: str,
    actor_plan_hash: str,
    execution_mode: str,
) -> dict[str, Any]:
    return {
        "cache_mode": CACHE_SOURCE_NAUTILUS_NATIVE,
        "cache_source": CACHE_SOURCE_NAUTILUS_NATIVE,
        "cache_dir": str(cache_dir),
        "requested_dates": requested_dates,
        "validated_dates": validated_dates,
        "missing_dates": [],
        "stale_dates": [],
        "code_hash": code_hash,
        "actor_plan_hash": actor_plan_hash,
        "execution_mode": execution_mode,
        "schema_version": CACHE_SCHEMA_VERSION,
        "validation_status": "valid",
        "result_usage": SCREENING_USAGE_MARKER,
    }


def _snapshot_values(snap: RegistrySnapshot | dict) -> dict[str, Any]:
    if isinstance(snap, RegistrySnapshot):
        return snap.values
    return snap.get("values", {})


def _snapshot_timestamp_ms(snap: RegistrySnapshot | dict, day_dt: datetime) -> int:
    if isinstance(snap, RegistrySnapshot):
        return int(snap.timestamp_ms)
    ts_event_ms = snap.get("ts_event_ms") or snap.get("timestamp_ms")
    if ts_event_ms:
        return int(ts_event_ms)
    ts_capture = snap.get("ts_capture")
    if ts_capture:
        return int(ts_capture * 1000)
    return int((day_dt + timedelta(days=1)).timestamp() * 1000)


def _iter_snapshots(day: DayCache) -> list[RegistrySnapshot]:
    return sorted(day.snapshots, key=lambda snap: snap.timestamp_ms)


def evaluate_from_nautilus_cache(
    strategy_name: str,
    date_from: str,
    date_to: str,
    *,
    initial_capital: float = 500.0,
    leverage: int = 5,
    fees_pct: float = 0.055,
    slippage_pct: float = 0.01,
    strategies_dir: str = "",
    cache_dir: str | Path = "",
    execution_mode: str = "compat_fixed_slippage",
    symbol: str = "btcusdt",
    verbose: bool = False,
) -> tuple[list[dict], dict, Any]:
    """Run a SCREENING backtest from strict Nautilus-native cache artifacts."""
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.metrics import BacktestMetrics
    from backend_nautilus.backtest.simulator import TradeSimulator
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.exit_manager import ExitManager
    from backend_nautilus.signals.market_mode import MarketModeClassifier
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig

    if execution_mode != "compat_fixed_slippage":
        raise ValueError(
            "Nautilus-native cache screening supports execution_mode="
            "compat_fixed_slippage only in Slice A; got "
            f"{execution_mode!r}. Run fresh Nautilus replay for native fills."
        )

    if not strategies_dir:
        root = Path(__file__).resolve().parent.parent.parent
        strategies_dir = str(root / "backend" / "signals" / "strategies")

    cache_path = Path(cache_dir) if cache_dir else CACHE_DIR_DEFAULT
    context = resolve_nautilus_cache_context(symbol=symbol, execution_mode=execution_mode)
    requested_dates = _requested_dates(date_from, date_to)
    keys = [
        CacheKey(
            date=day,
            symbol=context.symbol,
            code_hash=context.code_hash,
            actor_plan_hash=context.actor_plan_hash,
            execution_mode=context.execution_mode,
        )
        for day in requested_dates
    ]
    storage = CacheStorage(cache_path)
    day_caches = storage.load_range_strict(keys)
    validated_dates = [day.key.date for day in day_caches]

    config = BacktestConfig(
        strategy_file=strategies_dir,
        strategy_name=strategy_name,
        date_from=date_from,
        date_to=date_to,
        mode="precise",
        execution_mode=execution_mode,
        initial_capital=initial_capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        taker_fee=fees_pct / 100.0,
    )

    registry = RegistryAdapter()
    bridge_obj = RegistryBridge(registry, mode="precise")

    strat_config = YAMLSignalStrategyConfig(
        strategies_dir=strategies_dir,
        registry=registry,
        backtest_mode="precise",
        backtest_config=config,
        live_mode=False,
        strategy_name=strategy_name,
        execution_mode=execution_mode,
    )
    strategy = YAMLSignalStrategy(strat_config)

    strategy._bridge = bridge_obj
    market_mode = MarketModeClassifier(bridge_obj)
    market_mode._backtest_mode = True
    strategy._market_mode = market_mode
    context_evaluator = ContextEvaluator(bridge_obj, market_mode)
    context_evaluator._backtest_mode = True
    strategy._context_evaluator = context_evaluator
    strategy._context = context_evaluator.evaluate(0.0, 0.0)
    trigger_evaluator = TriggerEvaluator(bridge_obj, freshness_tracker=None)
    trigger_evaluator._backtest_mode = True
    trigger_evaluator._backtest_mode_str = "precise"
    strategy._trigger_evaluator = trigger_evaluator
    strategy._freshness_tracker = None
    strategy._sim = TradeSimulator(config)
    strategy._exit_manager = ExitManager(registry=bridge_obj, freshness_tracker=None)
    strategy._exit_manager._backtest_mode = True
    strategy._current_position = None
    strategy._last_eval_ms = 0.0
    strategy._last_day = -1
    strategy._strategies = load_strategies(strategies_dir, strategy_name=strategy_name)

    days_eval = 0
    for day_cache in sorted(day_caches, key=lambda day: day.key.date):
        day_dt = datetime.strptime(day_cache.key.date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        for snap in _iter_snapshots(day_cache):
            values = _snapshot_values(snap)
            for key, value in values.items():
                if value is not None:
                    try:
                        registry.set(key, value)
                    except Exception:
                        pass

            ts_event_ms = _snapshot_timestamp_ms(snap, day_dt)
            seg_close = values.get(
                "ohlcv_close",
                values.get(
                    "ohlcv_5m_close",
                    values.get("bar_stats_5m_current", {}).get("close", 0)
                    if isinstance(values.get("bar_stats_5m_current"), dict)
                    else 0,
                ),
            )
            seg_high = values.get("ohlcv_5m_high", seg_close)
            seg_low = values.get("ohlcv_5m_low", seg_close)

            if not registry.get("ohlcv_close"):
                registry.set("ohlcv_close", seg_close)

            ts_ms = float(ts_event_ms)
            if strategy._current_position is not None:
                for current_price in (seg_low, seg_high, seg_close):
                    if strategy._sim is not None:
                        strategy._sim.on_price_update(current_price, ts_ms)
                    if strategy._current_position is not None and strategy._check_exit_at_price(current_price, ts_ms):
                        break

            price = registry.get("ohlcv_close")
            if price is None or not isinstance(price, (int, float)) or price <= 0:
                continue

            strategy._last_eval_ms = ts_ms
            try:
                strategy._evaluate(ts_ms)
            except Exception as ex:
                _log.debug("Cache eval error %s: %s", day_cache.key.date, ex)

        days_eval += 1
        if verbose and days_eval % 10 == 0:
            pnl = strategy._sim.capital - initial_capital if strategy._sim else 0
            trades = len(strategy._sim.trade_history) if strategy._sim else 0
            print(f"  [{day_cache.key.date}] {days_eval}d | {trades} trades | PnL ${pnl:+,.2f}")

        if hasattr(strategy, "reset_daily"):
            try:
                strategy.reset_daily()
            except Exception:
                pass

    try:
        strategy.on_stop()
    except Exception:
        pass

    sim = strategy._sim
    all_trades = [trade.to_dict() for trade in sim.trade_history] if sim else []
    all_equity = sim.equity_curve if sim else []

    class _TProxy:
        __slots__ = ("pnl_net", "is_winner", "entry_fee", "exit_fee", "convergence_score", "market_mode", "exit_reason", "duration_seconds")

        def __init__(self, data: dict):
            self.pnl_net = float(data.get("pnl_net", 0))
            self.is_winner = self.pnl_net > 0
            self.entry_fee = float(data.get("entry_fee", 0))
            self.exit_fee = float(data.get("exit_fee", 0))
            self.convergence_score = data.get("convergence_score", 0) or 0
            self.market_mode = data.get("market_mode") or ""
            self.exit_reason = data.get("exit_reason") or ""
            self.duration_seconds = data.get("duration_seconds")

    closed = [trade for trade in all_trades if trade.get("status") != "OPEN"]
    proxies = [_TProxy(trade) for trade in closed]
    metrics = BacktestMetrics.calculate(trades=proxies, initial_capital=initial_capital, equity_curve=all_equity)
    metrics["final_capital"] = sim.capital if sim else initial_capital
    metrics["result_class"] = "SCREENING"
    metrics["cache_source"] = CACHE_SOURCE_NAUTILUS_NATIVE
    metrics["cache_stats"] = _cache_stats(
        cache_dir=cache_path,
        requested_dates=requested_dates,
        validated_dates=validated_dates,
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
    )

    return all_trades, metrics, strategy
