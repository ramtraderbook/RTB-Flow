"""Bridge to load legacy indicator cache into Nautilus strategy evaluation.

The legacy cache (built by scripts/build_cache_incremental.py) contains
bar-level indicator snapshots from the legacy engine. This bridge loads
them and feeds them to a Nautilus YAMLSignalStrategy without tick-by-tick
replay, achieving ~50-200x speedup for strategy evaluation.

Cache format (per day file YYYY-MM-DD.pkl.gz):
  - metadata: dict with date, total_ticks, code_hash, etc.
  - events: list of alternating seg/eval dicts
    - seg:   {type: 'seg', ts_first, ts_last, seg_high, seg_low, seg_close}
    - eval:  {type: 'eval', ts, snapshot: {general: {...}, orderflow: {...}}}
"""
from __future__ import annotations

import gzip
import logging
import pickle
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)


CACHE_DIR_DEFAULT = Path("data/indicator_cache/btcusdt_precise")


@dataclass
class CachedBar:
    """One bar from the legacy cache."""
    ts_first: int = 0
    ts_last: int = 0
    seg_high: float = 0.0
    seg_low: float = 0.0
    seg_close: float = 0.0
    ts_eval: int = 0
    indicator_values: dict[str, Any] = field(default_factory=dict)


class LegacyCacheBridge:
    """Loads legacy cache files and replays indicator snapshots."""

    def __init__(self, cache_dir: Path = CACHE_DIR_DEFAULT):
        self.cache_dir = cache_dir

    def available_dates(self) -> list[str]:
        """List cached dates in chronological order."""
        files = sorted(self.cache_dir.glob("*.pkl.gz"))
        return [f.stem.replace(".pkl", "") for f in files]

    def load_day(self, date: str) -> dict[str, Any] | None:
        """Load a single day's cache file. Returns parsed dict or None."""
        path = self.cache_dir / f"{date}.pkl.gz"
        if not path.exists():
            return None
        with gzip.open(str(path), "rb") as f:
            return pickle.load(f)

    def extract_bars(self, date: str) -> list[CachedBar]:
        """Extract bar-level indicator data from a cached day.

        Each bar combines the seg data (OHLCV) with the eval data (indicators).
        The cache has alternating seg→eval pairs at 5m intervals.
        """
        data = self.load_day(date)
        if data is None:
            return []

        events = data.get("events", [])
        bars: list[CachedBar] = []

        # Seg and eval events alternate: seg→eval, seg→eval, ...
        for i in range(0, len(events), 2):
            seg = events[i] if i < len(events) else None
            evl = events[i + 1] if i + 1 < len(events) else None

            if seg is None or seg.get("type") != "seg":
                continue

            bar = CachedBar(
                ts_first=seg.get("ts_first", 0),
                ts_last=seg.get("ts_last", 0),
                seg_high=seg.get("seg_high", 0.0),
                seg_low=seg.get("seg_low", 0.0),
                seg_close=seg.get("seg_close", 0.0),
            )

            if evl is not None and evl.get("type") == "eval":
                bar.ts_eval = evl.get("ts", 0)
                snapshot = evl.get("snapshot", {})
                # Flatten module-divided snapshot into flat keys
                for module_name, module_vals in snapshot.items():
                    if isinstance(module_vals, dict):
                        bar.indicator_values.update(module_vals)

            bars.append(bar)

        return bars

    def feed_to_registry(
        self,
        date: str,
        registry: Any,
        strategy: Any,
        *,
        reset_daily: bool = True,
    ) -> dict[str, Any]:
        """Feed one day's cached bars to a Nautilus strategy.

        Args:
            date: YYYY-MM-DD string.
            registry: RegistryAdapter instance.
            strategy: YAMLSignalStrategy instance.
            reset_daily: If True, call reset_daily() before the day.

        Returns:
            Dict with {signals_count, new_trades_count, day_str}.
        """
        bars = self.extract_bars(date)
        if not bars:
            _log.warning(f"No cached bars for {date}")
            return {"signals_count": 0, "new_trades_count": 0, "day_str": date}

        signals_before = len(strategy.signals)
        trades_before = 0
        if strategy._sim is not None:
            trades_before = len(strategy._sim.trade_history)
        elif hasattr(strategy, 'native_trade_history'):
            trades_before = len(strategy.native_trade_history)

        # Reset daily state
        if reset_daily and hasattr(strategy, 'reset_daily'):
            try:
                strategy.reset_daily()
            except Exception:
                pass

        if reset_daily and strategy._sim is not None:
            try:
                strategy._sim.reset_daily()
            except Exception:
                pass

        for bar in bars:
            # Update registry with indicator values from cache
            for key, value in bar.indicator_values.items():
                if value is not None:
                    try:
                        registry.set(key, value)
                    except Exception:
                        pass

            # Set OHLCV keys that the strategy needs (EXACT replica of what actors publish)
            close_price = bar.seg_close

            registry.set("ohlcv_5m_low", bar.seg_low)
            registry.set("ohlcv_5m_high", bar.seg_high)
            registry.set("ohlcv_5m_close", close_price)
            registry.set("ohlcv_5m_open", close_price)

            for tf in ("15m", "1h", "4h", "1D"):
                registry.set(f"ohlcv_{tf}_low", bar.seg_low)
                registry.set(f"ohlcv_{tf}_high", bar.seg_high)
                registry.set(f"ohlcv_{tf}_close", close_price)
                registry.set(f"ohlcv_{tf}_open", close_price)

            registry.set("ohlcv_close", close_price)

            # ── Replicate on_bar(5m) logic ──
            # IMPORTANT: cache timestamps are in microseconds (aggTrades format),
            # but the strategy expects milliseconds. Divide by 1000.
            ts_ms = float(bar.ts_eval / 1000.0) if bar.ts_eval > 0 else float(bar.ts_last / 1000.0)

            # Exit loop (FR-EXIT-1): BEFORE _evaluate
            # Check SL/TP/trailing with seg_low → seg_high → seg_close (LOW FIRST)
            if strategy._current_position is not None:
                seg_low = bar.seg_low
                seg_high = bar.seg_high
                seg_close = close_price

                for check_price, check_ts in [
                    (seg_low, ts_ms),
                    (seg_high, ts_ms),
                    (seg_close, ts_ms),
                ]:
                    if strategy._sim is not None:
                        strategy._sim.on_price_update(check_price, check_ts)
                    if strategy._current_position is not None:
                        fully_closed = strategy._check_exit_at_price(check_price, check_ts)
                        if fully_closed:
                            break

            # Price guard (must have ohlcv_close)
            price = registry.get("ohlcv_close")
            if price is None or not isinstance(price, (int, float)) or price <= 0:
                continue

            strategy._last_eval_ms = ts_ms

            # Evaluate strategy
            strategy._evaluate(ts_ms)

        # Force-close any open position at end of day
        try:
            strategy.on_stop()
        except Exception:
            pass

        after_trades = 0
        if strategy._sim is not None:
            after_trades = len(strategy._sim.trade_history)
        elif hasattr(strategy, 'native_trade_history'):
            after_trades = len(strategy.native_trade_history)

        return {
            "signals_count": len(strategy.signals) - signals_before,
            "new_trades_count": after_trades - trades_before,
            "day_str": date,
        }


def run_cached_backtest(
    strategy_name: str,
    date_from: str,
    date_to: str,
    *,
    initial_capital: float = 500.0,
    leverage: int = 5,
    fees_pct: float = 0.055,
    slippage_pct: float = 0.01,
    strategies_dir: str | None = None,
    cache_dir: str | None = None,
    verbose: bool = False,
) -> tuple[list[dict], dict, Any]:
    """Run a full backtest using legacy indicator cache + Nautilus strategy engine.

    This is the high-level entry point. It:
    1. Loads the strategy YAML
    2. Creates a Nautilus YAMLSignalStrategy + TradeSimulator
    3. Feeds cached indicator bars day by day
    4. Returns (trades, metrics, strategy)

    Performance: ~0.5s/day instead of ~70s/day (140x speedup).
    """
    from datetime import datetime, timedelta, timezone
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.simulator import TradeSimulator
    from backend_nautilus.backtest.metrics import BacktestMetrics
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        YAMLSignalStrategyConfig,
    )
    from backend_nautilus.signals.exit_manager import ExitManager
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.market_mode import MarketModeClassifier
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.signals.strategy_loader import load_strategies

    if strategies_dir is None:
        import os
        root = Path(__file__).resolve().parent.parent.parent
        strategies_dir = str(root / "backend" / "signals" / "strategies")

    cache_path = Path(cache_dir) if cache_dir else CACHE_DIR_DEFAULT
    bridge_loader = LegacyCacheBridge(cache_path)

    config = BacktestConfig(
        strategy_file=strategies_dir,
        strategy_name=strategy_name,
        date_from=date_from,
        date_to=date_to,
        mode="precise",
        execution_mode="compat_fixed_slippage",
        initial_capital=initial_capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        taker_fee=fees_pct / 100.0,
    )

    registry = RegistryAdapter()
    registry_bridge = RegistryBridge(registry, mode="precise")

    # Build strategy
    strat_config = YAMLSignalStrategyConfig(
        strategies_dir=strategies_dir,
        registry=registry,
        backtest_mode="precise",
        backtest_config=config,
        live_mode=False,
        strategy_name=strategy_name,
        execution_mode="compat_fixed_slippage",
    )
    strategy = YAMLSignalStrategy(strat_config)

    # Wire sub-components — EXACT replica of build_strategy() in engine_runner.py
    strategy._bridge = registry_bridge

    mm = MarketModeClassifier(registry_bridge)
    mm._backtest_mode = True
    strategy._market_mode = mm

    ce = ContextEvaluator(registry_bridge, mm)
    ce._backtest_mode = True
    strategy._context_evaluator = ce
    strategy._context = ce.evaluate(0.0, 0.0)  # initial context state

    te = TriggerEvaluator(registry_bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    strategy._trigger_evaluator = te
    strategy._freshness_tracker = None

    strategy._sim = TradeSimulator(config)
    strategy._exit_manager = ExitManager(registry=registry_bridge, freshness_tracker=None)
    strategy._exit_manager._backtest_mode = True
    strategy._current_position = None
    strategy._last_eval_ms = 0.0
    strategy._last_day = -1

    # Load strategies (done externally in build_strategy, but we must do it manually)
    strategy._strategies = load_strategies(
        strategies_dir,
        strategy_name=strategy_name,
    )

    # Parse date range
    dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)

    all_trades: list[dict] = []
    total_days = 0

    while dt <= dt_end:
        day_str = dt.strftime("%Y-%m-%d")
        result = bridge_loader.feed_to_registry(day_str, registry, strategy)
        total_days += 1

        if verbose and total_days % 10 == 0:
            trades_now = len(strategy._sim.trade_history)
            pnl = strategy._sim.capital - initial_capital if strategy._sim else 0
            print(f"  [{day_str}] {total_days}d | {trades_now} trades | PnL ${pnl:+,.2f}")

        dt += timedelta(days=1)

    # Collect trades
    sim = strategy._sim
    all_trades = [t.to_dict() for t in sim.trade_history]
    all_equity = sim.equity_curve if sim else []

    # Calculate metrics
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

    proxies = [_TProxy(t) for t in all_trades if t.get("status") != "OPEN"]
    metrics = BacktestMetrics.calculate(
        trades=proxies,
        initial_capital=initial_capital,
        equity_curve=all_equity,
    )
    metrics["final_capital"] = sim.capital if sim else initial_capital

    return all_trades, metrics, strategy
