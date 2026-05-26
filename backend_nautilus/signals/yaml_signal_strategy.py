"""YAMLSignalStrategy — NautilusTrader Strategy that runs the YAML signal engine.

Fase 3a: Signal production only (no trade execution, no orders).
Fase 3b will add order submission.

Design contract (see design.md):
  - on_trade_tick: now_ms=tick.ts_event//1_000_000, daily reset only. No eval.
  - on_bar(5min): _evaluate(now_ms) — fires after all Actors processed the segment,
      before any tick of the next segment. Exactly matches master ts_last state.
  - on_bar(4H): _update_context(now_ms).
  - _evaluate: price from adapter ohlcv_close→ohlcv_4h_close (NOT tick.price).
  - signals[]: the only output; no orders, no positions.
  - Wall-clock NEVER used in decision path.

Cadence fix (residual of Fase 3a):
  Previous grid-on-tick approach evaluated at slot_start of the NEW slot using
  the tick that just crossed the boundary. That tick was already processed by
  Actors (registered first), so the registry included one extra tick vs master.
  That extra tick could renew check_tap → 2 spurious signals/day at boundaries.

  on_bar(5min) fires in Nautilus AFTER all ticks of the period are processed by
  Actors (Actors registered first, so they ran on_bar before strategy) and BEFORE
  any tick of the next period. The registry state at this point is identical to
  master's state at ts_last of the completed segment. No off-by-one-tick residual.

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

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.simulator import TradeSimulator
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_evaluator import ContextEvaluator
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.exit_manager import ExitManager, ExitSignal, OpenPosition
from backend_nautilus.signals.freshness import FreshnessTracker
from backend_nautilus.signals.market_mode import MarketModeClassifier
from backend_nautilus.signals.models import (
    BacktestInvalidStrategyError,
    EvaluationResult,
    ExitConfig,
    Signal,
    SignalType,
    Strategy as SignalStrategy,
)
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
from backend_nautilus.utils.logger import get_logger

logger = get_logger("signals.yaml_signal_strategy")

# Kept for backward compatibility with tests/harness that import this name.
# Not used for throttling anymore — evaluation cadence is driven by on_bar(5min).
_EVAL_THROTTLE_MS: float = 5_000.0

# 4H bar step
_4H_STEP = 4
_4H_AGG = BarAggregation.HOUR

# 5min bar step (evaluation cadence — matches master BASE_MS=300_000ms)
_5M_STEP = 5
_5M_AGG = BarAggregation.MINUTE

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"


@dataclass
class YAMLSignalStrategyConfig:
    """Configuration for YAMLSignalStrategy.

    strategies_dir:  absolute path to the YAML strategies directory.
    registry:        shared RegistryAdapter (populated by Actors before this runs).
    backtest_mode:   "precise" | "full" (controls active modules in RegistryBridge).
    backtest_config: BacktestConfig for TradeSimulator (fees, slippage, leverage).
                     If None, a default config is created (strategy_file="").
    live_mode:       If True, sub-components use INFO logging (not suppressed to DEBUG).
                     Also sets _backtest_mode=False on all signal sub-components.
                     Default: False (backtest behavior, quieter logs).
    """
    strategies_dir: str
    registry: RegistryAdapter
    backtest_mode: str = "precise"
    backtest_config: Optional[BacktestConfig] = None
    live_mode: bool = False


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

        # Position tracking (FR-POS-1/2/3)
        self._current_position: Optional[OpenPosition] = None

        # Trade simulator — wired in on_start (FR-SIM-1)
        self._sim: Optional[TradeSimulator] = None

        # ExitManager — wired in on_start (FR-EXIT-2)
        self._exit_manager: Optional[ExitManager] = None

        # Built on on_start (needs Nautilus kernel context)
        self._bridge: Optional[RegistryBridge] = None
        self._market_mode: Optional[MarketModeClassifier] = None
        self._context_evaluator: Optional[ContextEvaluator] = None
        self._trigger_evaluator: Optional[TriggerEvaluator] = None
        self._strategies: Dict[str, SignalStrategy] = {}
        self._instrument_id: Optional[InstrumentId] = None
        self._bar_type_4h: Optional[BarType] = None
        self._bar_type_5m: Optional[BarType] = None

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def on_start(self) -> None:
        """Initialize all sub-components and subscribe to data."""
        cfg = self._config

        # In live_mode, sub-components emit INFO logs (not suppressed to DEBUG).
        # In backtest, they are silenced to DEBUG to reduce noise.
        _bt_flag = not cfg.live_mode  # True = backtest/quiet, False = live/verbose

        # Build RegistryBridge over the shared adapter
        self._bridge = RegistryBridge(cfg.registry, mode=cfg.backtest_mode)

        # Build signal sub-components
        self._market_mode = MarketModeClassifier(self._bridge)
        self._market_mode._backtest_mode = _bt_flag

        self._context_evaluator = ContextEvaluator(self._bridge, self._market_mode)
        self._context_evaluator._backtest_mode = _bt_flag

        # In live mode, wire a real FreshnessTracker to detect stale WS data.
        # In backtest, always None (no freshness tracking needed — data is deterministic).
        self._freshness_tracker: Optional[FreshnessTracker] = (
            FreshnessTracker() if cfg.live_mode else None
        )
        self._trigger_evaluator = TriggerEvaluator(
            self._bridge, freshness_tracker=self._freshness_tracker
        )
        self._trigger_evaluator._backtest_mode = _bt_flag
        self._trigger_evaluator._backtest_mode_str = cfg.backtest_mode

        # Load YAML strategies
        self._strategies = load_strategies(cfg.strategies_dir)
        logger.info(
            "YAMLSignalStrategy: %d estrategias cargadas desde %s",
            len(self._strategies), cfg.strategies_dir,
        )

        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)

        # Subscribe to 4H bars for context refresh
        spec_4h = BarSpecification(_4H_STEP, _4H_AGG, PriceType.LAST)
        self._bar_type_4h = BarType(self._instrument_id, spec_4h)
        self.subscribe_bars(self._bar_type_4h)

        # Subscribe to 5min bars for evaluation cadence (FR-SS-CADENCE).
        # on_bar(5min) fires after Actors processed all ticks in the segment and
        # before any tick of the next segment — exact match to master ts_last state.
        spec_5m = BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST)
        self._bar_type_5m = BarType(self._instrument_id, spec_5m)
        self.subscribe_bars(self._bar_type_5m)

        # Subscribe to trade ticks (daily reset only)
        self.subscribe_trade_ticks(self._instrument_id)

        # Wire TradeSimulator (FR-SIM-1)
        bt_config = cfg.backtest_config or BacktestConfig(strategy_file="")
        bt_config.verbose = cfg.live_mode  # live mode: log open/close trades
        self._sim = TradeSimulator(bt_config)

        # Wire ExitManager — freshness_tracker always None (ExitManager does not
        # use freshness for stale-check; that check lives in TriggerEvaluator above).
        self._exit_manager = ExitManager(registry=self._bridge, freshness_tracker=None)
        self._exit_manager._backtest_mode = _bt_flag

        logger.info(
            "YAMLSignalStrategy started — mode=%s live=%s",
            cfg.backtest_mode, cfg.live_mode,
        )

    def on_stop(self) -> None:
        """Force-close any open position at end of replay (FR-SIM-1)."""
        if self._sim is not None and self._sim.position_open:
            close_price = self._sim.current_price
            self._sim.force_close_all(close_price, self._last_eval_ms)
            self._current_position = None
            logger.debug(
                "YAMLSignalStrategy on_stop: force_close_all @ %.2f", close_price
            )
        logger.info(
            "YAMLSignalStrategy stopped — %d signals emitted, %d trades",
            len(self.signals),
            len(self._sim.trade_history) if self._sim else 0,
        )

    # ── Data handlers ─────────────────────────────────────────────────────────

    def on_trade_tick(self, tick: TradeTick) -> None:
        """Process each aggTrade tick — daily reset + freshness touch.

        now_ms = tick.ts_event // 1_000_000 (nanoseconds → milliseconds).
        Evaluation happens in on_bar(5min), not here.
        Wall-clock absolutely prohibited (FR-SS-1, NFR wall-clock rule).

        In live mode, touches FreshnessTracker("aggTrade") so TriggerEvaluator
        knows the stream is alive. If no tick arrives for >30s, next _evaluate()
        call will degrade to HOLD until ticks resume.
        """
        now_ms: float = tick.ts_event // 1_000_000
        if self._freshness_tracker is not None:
            self._freshness_tracker.touch("aggTrade", now_ms)
        self._maybe_daily_reset(now_ms)

    def on_bar(self, bar: Bar) -> None:
        """Handle bar closes.

        5min bar → _evaluate() (FR-SS-CADENCE).
        4H bar   → _update_context() (FR-SS-2).

        In Nautilus (and in the harness), Actors registered BEFORE this strategy
        receive on_bar first. By the time this fires, all Actors have processed
        the bar close for this period. The registry state here is identical to
        master's state at ts_last of the completed 5-min segment.
        """
        now_ms: float = bar.ts_event // 1_000_000

        if bar.bar_type == self._bar_type_5m:
            # Evaluate at the close of each 5-min segment.
            # Guards: ohlcv_close must be set (Actors fire on_bar before strategy →
            # OHLCVActor has already published ohlcv_close for this bar).
            price = self._config.registry.get("ohlcv_close")
            if price is None or not isinstance(price, (int, float)) or price <= 0:
                # ohlcv_close not yet available (should not happen after first bar,
                # but guard defensively — mirrors master's startup behavior).
                return
            self._last_eval_ms = now_ms

            # ── Exit loop (FR-EXIT-1): BEFORE _evaluate ─────────────────────
            # Check SL/TP/trailing with seg_low → seg_high → seg_close (LOW FIRST
            # so SL beats TP on the same bar — mirrors replay.py:843-852).
            # Prices from registry ohlcv_5m_* (tick-exact, FR-PRICE-1).
            if self._current_position is not None and self._sim is not None:
                seg_low   = self._config.registry.get("ohlcv_5m_low")
                seg_high  = self._config.registry.get("ohlcv_5m_high")
                seg_close = self._config.registry.get("ohlcv_5m_close")
                ts_last   = now_ms  # ts_last = bar close timestamp

                if all(v is not None for v in (seg_low, seg_high, seg_close)):
                    for check_price, check_ts in [
                        (float(seg_low),   ts_last),
                        (float(seg_high),  ts_last),
                        (float(seg_close), ts_last),
                    ]:
                        self._sim.on_price_update(check_price, check_ts)
                        if self._current_position is not None:
                            fully_closed = self._check_exit_at_price(
                                check_price, check_ts
                            )
                            if fully_closed:
                                break

            self._evaluate(now_ms)

        elif bar.bar_type == self._bar_type_4h:
            self._update_context(now_ms)

    # ── Core evaluation ───────────────────────────────────────────────────────

    def _evaluate(self, now_ms: float) -> None:
        """Run one evaluation cycle: context check → per-strategy triggers → signals.

        Price is read from the registry (ohlcv_close → ohlcv_4h_close fallback),
        NOT from tick.price (master engine.py:774-780).
        """
        # FR-POS-1: position gate — no new signals while position is open
        if self._current_position is not None:
            return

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
            # FR-POS-2: in-loop break if position opened by a previous strategy
            if self._current_position is not None:
                break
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
                # FR-POS-3 (entry): open position + feed simulator
                if sig.type in (SignalType.LONG, SignalType.SHORT) and self._sim is not None:
                    exit_config = self._load_exit_config(strategy)
                    self._current_position = OpenPosition.from_signal(sig, exit_config)
                    self._sim.on_signal(sig, price, now_ms)

    def _update_context(self, now_ms: float) -> None:
        """Recalculate ContextState synchronously (FR-SS-2, FR-SC-1)."""
        next_4h = ContextEvaluator.next_4h_close_ms(now_ms)
        self._context = self._context_evaluator.evaluate(now_ms, next_4h)

    # ── Exit helpers (FR-EXIT-2, FR-POS-3, FR-SIM-1) ─────────────────────────

    def _check_exit_at_price(self, price: float, timestamp: float) -> bool:
        """Check ExitManager and process close if signal fires.

        Mirrors replay.py::_check_exit_at_price (synchronous, no DB/callbacks).
        Called after sim.on_price_update() with the same price.

        Returns True if position was FULLY closed (stop iterating prices in this bar).
        Returns False if position is still open or partially closed (TP1).
        """
        pos = self._current_position
        if pos is None:
            return False

        pos.update_extremes(price)
        exit_sig = self._exit_manager.check_exit(
            position=pos,
            current_price=price,
            context=self._context,
            now_ms=float(timestamp),
        )
        if exit_sig is None:
            return False

        self._sim.on_exit_signal(exit_sig, price, timestamp)
        self._process_exit_inline(exit_sig)
        return exit_sig.close_pct >= 100.0

    def _process_exit_inline(self, exit_signal: ExitSignal) -> None:
        """Update position state after an exit (FR-POS-3, sync, no DB/callbacks).

        Mirrors engine.py::_process_exit logic:
          - Full close (close_pct >= 100): _current_position = None
          - Partial (TP1): remaining_pct reduced, tp1_hit = True
        """
        pos = self._current_position
        if pos is None:
            return

        if exit_signal.close_pct >= 100.0:
            self._current_position = None
        else:
            pos.remaining_pct = max(0.0, pos.remaining_pct - exit_signal.close_pct)
            if exit_signal.reason == "take_profit_1":
                pos.tp1_hit = True

    def _load_exit_config(self, strategy: SignalStrategy) -> ExitConfig:
        """Return ExitConfig for strategy, or defaults if not set (engine.py:768-770)."""
        return strategy.exit_config if strategy.exit_config is not None else ExitConfig()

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
