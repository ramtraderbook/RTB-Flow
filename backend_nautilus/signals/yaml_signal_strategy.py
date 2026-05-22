"""YAMLSignalStrategy — NautilusTrader Strategy that runs the YAML signal engine.

Fase 3a: Signal production only (no trade execution, no orders).
Fase 3b will add order submission.

Design contract (see design.md):
  - on_trade_tick: now_ms=tick.ts_event//1_000_000, daily reset, 5s throttle → _evaluate.
  - on_bar: filter 4H → _update_context(now_ms).
  - _evaluate: price from adapter ohlcv_close→ohlcv_4h_close (NOT tick.price).
  - signals[]: the only output; no orders, no positions.
  - Wall-clock NEVER used in decision path.

Active modules in precise (the only supported mode in 3a): {general, orderflow}.
Depth strategies raise BacktestInvalidStrategyError immediately (error parity with master).

Actors must be registered BEFORE this strategy so the RegistryAdapter is populated
when the first evaluate() fires.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import Bar, BarSpecification, BarType, TradeTick
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.trading.strategy import Strategy

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_evaluator import ContextEvaluator
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.market_mode import MarketModeClassifier
from backend_nautilus.signals.models import (
    BacktestInvalidStrategyError,
    EvaluationResult,
    Signal,
    SignalType,
    Strategy as SignalStrategy,
)
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
from backend_nautilus.utils.logger import get_logger

logger = get_logger("signals.yaml_signal_strategy")

# Throttle for _evaluate calls: 5s sim-time (matches master SignalEngine cadence).
_EVAL_THROTTLE_MS: float = 5_000.0

# 4H bar step
_4H_STEP = 4
_4H_AGG = BarAggregation.HOUR

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"


@dataclass
class YAMLSignalStrategyConfig:
    """Configuration for YAMLSignalStrategy.

    strategies_dir: absolute path to the YAML strategies directory.
    registry:       shared RegistryAdapter (populated by Actors before this runs).
    backtest_mode:  "precise" | "full" (controls active modules in RegistryBridge).
    """
    strategies_dir: str
    registry: RegistryAdapter
    backtest_mode: str = "precise"


class YAMLSignalStrategy(Strategy):
    """NautilusTrader Strategy — produces signals[] from YAML strategies.

    No orders are submitted in Fase 3a. signals[] is the only output.

    Usage:
        strategy = YAMLSignalStrategy(config)
        engine.add_strategy(strategy)  # after all Actors

    Collected signals accessible via strategy.signals after replay.
    """

    def __init__(self, config: YAMLSignalStrategyConfig) -> None:
        super().__init__()
        self._config = config

        # Output — all signals collected during replay.
        self.signals: List[Signal] = []

        # Signal state (mirrors master SignalEngine)
        self._last_signal_time: Dict[str, float] = {}
        self._daily_count: Dict[str, int] = {}
        self._last_eval_ms: float = 0.0
        self._last_day: int = -1  # UTC day index for daily reset

        # Context state
        self._context: ContextState = ContextState()

        # Built on on_start (needs Nautilus kernel context)
        self._bridge: Optional[RegistryBridge] = None
        self._market_mode: Optional[MarketModeClassifier] = None
        self._context_evaluator: Optional[ContextEvaluator] = None
        self._trigger_evaluator: Optional[TriggerEvaluator] = None
        self._strategies: Dict[str, SignalStrategy] = {}
        self._instrument_id: Optional[InstrumentId] = None
        self._bar_type_4h: Optional[BarType] = None

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def on_start(self) -> None:
        """Initialize all sub-components and subscribe to data."""
        cfg = self._config

        # Build RegistryBridge over the shared adapter
        self._bridge = RegistryBridge(cfg.registry, mode=cfg.backtest_mode)

        # Build signal sub-components
        self._market_mode = MarketModeClassifier(self._bridge)
        self._market_mode._backtest_mode = True

        self._context_evaluator = ContextEvaluator(self._bridge, self._market_mode)
        self._context_evaluator._backtest_mode = True

        self._trigger_evaluator = TriggerEvaluator(self._bridge, freshness_tracker=None)
        self._trigger_evaluator._backtest_mode = True
        self._trigger_evaluator._backtest_mode_str = cfg.backtest_mode

        # Load YAML strategies
        self._strategies = load_strategies(cfg.strategies_dir)
        logger.info(
            "YAMLSignalStrategy: %d estrategias cargadas desde %s",
            len(self._strategies), cfg.strategies_dir,
        )

        # Subscribe to 4H bars for context refresh
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        spec_4h = BarSpecification(_4H_STEP, _4H_AGG, PriceType.LAST)
        self._bar_type_4h = BarType(self._instrument_id, spec_4h)
        self.subscribe_bars(self._bar_type_4h)

        # Subscribe to trade ticks
        self.subscribe_trade_ticks(self._instrument_id)

        logger.info("YAMLSignalStrategy started — mode=%s", cfg.backtest_mode)

    def on_stop(self) -> None:
        logger.info(
            "YAMLSignalStrategy stopped — %d signals emitted", len(self.signals)
        )

    # ── Data handlers ─────────────────────────────────────────────────────────

    def on_trade_tick(self, tick: TradeTick) -> None:
        """Process each aggTrade tick.

        now_ms = tick.ts_event // 1_000_000 (nanoseconds → milliseconds).
        Wall-clock absolutely prohibited (FR-SS-1, NFR wall-clock rule).
        """
        now_ms: float = tick.ts_event // 1_000_000

        # Daily reset check (FR-SS-4)
        self._maybe_daily_reset(now_ms)

        # 5s throttle (FR-SS-1)
        if (now_ms - self._last_eval_ms) < _EVAL_THROTTLE_MS:
            return

        self._last_eval_ms = now_ms
        self._evaluate(now_ms)

    def on_bar(self, bar: Bar) -> None:
        """Refresh context on 4H bar close (FR-SS-2)."""
        if bar.bar_type != self._bar_type_4h:
            return

        # now_ms from bar.ts_event (close timestamp in nanoseconds)
        now_ms: float = bar.ts_event // 1_000_000
        self._update_context(now_ms)

    # ── Core evaluation ───────────────────────────────────────────────────────

    def _evaluate(self, now_ms: float) -> None:
        """Run one evaluation cycle: context check → per-strategy triggers → signals.

        Price is read from the registry (ohlcv_close → ohlcv_4h_close fallback),
        NOT from tick.price (master engine.py:774-780).
        """
        # Price from registry (FR — PRICE SOURCE rule)
        price = self._get_current_price()
        if not price or price <= 0:
            return

        # Context validity check (replica engine.py:362-367)
        ctx_was_valid = (
            self._context.is_valid(now_ms) and not self._context.is_stale(now_ms)
        )
        if not ctx_was_valid:
            self._update_context(now_ms)

        # CAPA 2: per-strategy triggers
        for name, strategy in self._strategies.items():
            if not strategy.enabled:
                continue
            if not self._check_cooldown(name, strategy.cooldown_seconds, now_ms):
                continue
            if not self._check_daily_limit(name, strategy.max_daily_trades):
                continue

            try:
                evaluation = self._trigger_evaluator.evaluate_strategy(
                    strategy, self._context, now_ms
                )
            except BacktestInvalidStrategyError:
                # Propagate — caller (BacktestEngine) should abort this strategy.
                raise

            if evaluation.signal != "HOLD":
                sig = self._create_signal(strategy, evaluation, price, now_ms)
                self.signals.append(sig)
                self._last_signal_time[name] = now_ms
                self._daily_count[name] = self._daily_count.get(name, 0) + 1
                logger.debug(
                    "[%s] signal=%s price=%.2f ts=%d",
                    name, evaluation.signal, price, now_ms,
                )

    def _update_context(self, now_ms: float) -> None:
        """Recalculate ContextState synchronously (FR-SS-2, FR-SC-1)."""
        next_4h = ContextEvaluator.next_4h_close_ms(now_ms)
        self._context = self._context_evaluator.evaluate(now_ms, next_4h)

    # ── Daily reset ───────────────────────────────────────────────────────────

    def _maybe_daily_reset(self, now_ms: float) -> None:
        """Reset daily trade counters on UTC midnight crossing (FR-SS-4).

        Uses sim-time (now_ms) exclusively — never wall-clock.
        day_index = now_ms // 86_400_000 (UTC day boundaries align exactly).
        """
        day_index: int = int(now_ms // 86_400_000)
        if self._last_day < 0:
            # First tick — initialize without resetting
            self._last_day = day_index
            return
        if day_index != self._last_day:
            self._daily_count.clear()
            self._last_day = day_index
            logger.debug("Daily counters reset at day_index=%d (now_ms=%d)", day_index, now_ms)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _get_current_price(self) -> Optional[float]:
        """Read price from registry (ohlcv_close → ohlcv_4h_close fallback).

        Replicates master engine.py:774-780. tick.price is NEVER used here.
        """
        price = self._bridge.get("general", "ohlcv_close")
        if price and isinstance(price, (int, float)) and price > 0:
            return float(price)
        price = self._bridge.get("general", "ohlcv_4h_close")
        if price and isinstance(price, (int, float)) and price > 0:
            return float(price)
        return None

    def _check_cooldown(self, strategy_name: str, cooldown_s: int, now_ms: float) -> bool:
        last = self._last_signal_time.get(strategy_name, 0)
        return (now_ms - last) >= cooldown_s * 1000

    def _check_daily_limit(self, strategy_name: str, max_trades: int) -> bool:
        return self._daily_count.get(strategy_name, 0) < max_trades

    def _create_signal(
        self,
        strategy: SignalStrategy,
        evaluation: EvaluationResult,
        price: float,
        timestamp: float,
    ) -> Signal:
        """Port of engine.py:792-823 (no PositionManager/logger/OpenPosition).

        Produces a Signal dataclass only — no order submission.
        """
        signal_type_map = {
            "LONG": SignalType.LONG,
            "SHORT": SignalType.SHORT,
        }
        signal_type = signal_type_map.get(evaluation.signal, SignalType.HOLD)

        ps_config = strategy.position_size
        sizing_mode = getattr(ps_config, "sizing_mode", "convergence")
        fixed_usd = getattr(ps_config, "fixed_usd_amount", None) if sizing_mode == "fixed_usd" else None

        return Signal(
            type=signal_type,
            strategy_name=strategy.name,
            timestamp=timestamp,
            price=price,
            convergence_score=evaluation.convergence_score,
            market_mode=evaluation.market_mode if evaluation.market_mode else self._context.market_mode,
            evaluation=evaluation,
            entry_price=evaluation.entry_price,
            stop_loss=evaluation.stop_loss_price,
            take_profit=evaluation.take_profit_price,
            take_profit_2=evaluation.take_profit_2_price,
            position_size_pct=evaluation.position_size_pct,
            sizing_mode=sizing_mode,
            fixed_usd_amount=fixed_usd,
            risk_reward=evaluation.risk_reward_ratio,
        )
