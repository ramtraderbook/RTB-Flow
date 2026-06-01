"""Nautilus cache evaluator — loads Nautilus-native snapshots and evaluates strategy.

Replaces tick-by-tick Nautilus engine replay with snapshot-based evaluation.
Same indicator values (computed by Nautilus actors) → same strategy results.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)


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
    verbose: bool = False,
) -> tuple[list[dict], dict, Any]:
    """Run backtest using Nautilus-native cache. Same fidelity as full engine, ~500x faster."""
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.simulator import TradeSimulator
    from backend_nautilus.backtest.metrics import BacktestMetrics
    from backend_nautilus.backtest.nautilus_cache import NautilusCacheStorage, _code_hash
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig
    from backend_nautilus.signals.exit_manager import ExitManager
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.market_mode import MarketModeClassifier
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.signals.strategy_loader import load_strategies

    if not strategies_dir:
        import os; root = Path(__file__).resolve().parent.parent.parent
        strategies_dir = str(root / "backend" / "signals" / "strategies")

    cache_path = Path(cache_dir) if cache_dir else Path("data/nautilus_indicator_cache/btcusdt_precise")
    storage = NautilusCacheStorage(cache_path)
    code_hash = _code_hash()

    valid, stale = storage.check_integrity(code_hash)
    if stale and verbose:
        print(f"Warning: {len(stale)} cached day(s) have stale code hash. Rebuild recommended.")

    config = BacktestConfig(
        strategy_file=strategies_dir, strategy_name=strategy_name,
        date_from=date_from, date_to=date_to, mode="precise",
        execution_mode="compat_fixed_slippage", initial_capital=initial_capital,
        leverage=leverage, slippage_pct=slippage_pct, taker_fee=fees_pct / 100.0,
    )

    registry = RegistryAdapter()
    bridge_obj = RegistryBridge(registry, mode="precise")

    strat_config = YAMLSignalStrategyConfig(
        strategies_dir=strategies_dir, registry=registry,
        backtest_mode="precise", backtest_config=config,
        live_mode=False, strategy_name=strategy_name,
        execution_mode="compat_fixed_slippage",
    )
    strategy = YAMLSignalStrategy(strat_config)

    # Exact replica of build_strategy() wiring
    strategy._bridge = bridge_obj
    mm = MarketModeClassifier(bridge_obj); mm._backtest_mode = True
    strategy._market_mode = mm
    ce = ContextEvaluator(bridge_obj, mm); ce._backtest_mode = True
    strategy._context_evaluator = ce
    strategy._context = ce.evaluate(0.0, 0.0)
    te = TriggerEvaluator(bridge_obj, freshness_tracker=None)
    te._backtest_mode = True; te._backtest_mode_str = "precise"
    strategy._trigger_evaluator = te
    strategy._freshness_tracker = None
    strategy._sim = TradeSimulator(config)
    strategy._exit_manager = ExitManager(registry=bridge_obj, freshness_tracker=None)
    strategy._exit_manager._backtest_mode = True
    strategy._current_position = None
    strategy._last_eval_ms = 0.0
    strategy._last_day = -1
    strategy._strategies = load_strategies(strategies_dir, strategy_name=strategy_name)

    dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    days_eval = 0

    while dt <= dt_end:
        day_str = dt.strftime("%Y-%m-%d")
        day_cache = storage.load(day_str)
        if day_cache is None:
            _log.warning(f"Cache miss {day_str}, skipping")
            dt += timedelta(days=1)
            continue

        for snap in day_cache.snapshots:
            values = snap.get("values", {})
            for key, value in values.items():
                if value is not None:
                    try:
                        registry.set(key, value)
                    except Exception:
                        pass

            ts_event_ms = snap.get("ts_event_ms", snap.get("ts_capture", 0) * 1000)
            if ts_event_ms == 0:
                ts_event_ms = int(dt.timestamp() * 1000) + 86_400_000

            seg_close = values.get("ohlcv_close", values.get("ohlcv_5m_close",
                values.get("bar_stats_5m_current", {}).get("close", 0) if isinstance(values.get("bar_stats_5m_current"), dict) else 0))
            seg_high = values.get("ohlcv_5m_high", seg_close)
            seg_low = values.get("ohlcv_5m_low", seg_close)

            if not registry.get("ohlcv_close"):
                registry.set("ohlcv_close", seg_close)

            ts_ms = float(ts_event_ms)

            # Exit loop (LOW FIRST)
            if strategy._current_position is not None:
                for cp in (seg_low, seg_high, seg_close):
                    if strategy._sim is not None:
                        strategy._sim.on_price_update(cp, ts_ms)
                    if strategy._current_position is not None:
                        if strategy._check_exit_at_price(cp, ts_ms):
                            break

            price = registry.get("ohlcv_close")
            if price is None or not isinstance(price, (int, float)) or price <= 0:
                continue

            strategy._last_eval_ms = ts_ms
            try:
                strategy._evaluate(ts_ms)
            except Exception as ex:
                _log.debug(f"Eval error {day_str}: {ex}")

        days_eval += 1
        if verbose and days_eval % 10 == 0:
            pnl = strategy._sim.capital - initial_capital if strategy._sim else 0
            trades = len(strategy._sim.trade_history) if strategy._sim else 0
            print(f"  [{day_str}] {days_eval}d | {trades} trades | PnL ${pnl:+,.2f}")

        if hasattr(strategy, 'reset_daily'):
            try:
                strategy.reset_daily()
            except Exception:
                pass
        dt += timedelta(days=1)

    try:
        strategy.on_stop()
    except Exception:
        pass

    sim = strategy._sim
    all_trades = [t.to_dict() for t in sim.trade_history] if sim else []
    all_equity = sim.equity_curve if sim else []

    class _TProxy:
        __slots__ = ("pnl_net", "is_winner", "entry_fee", "exit_fee",
                     "convergence_score", "market_mode", "exit_reason", "duration_seconds")
        def __init__(self, d: dict):
            self.pnl_net = float(d.get("pnl_net", 0))
            self.is_winner = self.pnl_net > 0
            self.entry_fee = float(d.get("entry_fee", 0))
            self.exit_fee = float(d.get("exit_fee", 0))
            self.convergence_score = d.get("convergence_score", 0) or 0
            self.market_mode = d.get("market_mode") or ""
            self.exit_reason = d.get("exit_reason") or ""
            self.duration_seconds = d.get("duration_seconds")

    closed = [t for t in all_trades if t.get("status") != "OPEN"]
    proxies = [_TProxy(t) for t in closed]
    metrics = BacktestMetrics.calculate(trades=proxies, initial_capital=initial_capital, equity_curve=all_equity)
    metrics["final_capital"] = sim.capital if sim else initial_capital
    metrics["cache_source"] = "nautilus_native"

    return all_trades, metrics, strategy
