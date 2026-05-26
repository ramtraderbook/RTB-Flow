"""engine_runner — Shared Nautilus Actor wireup for backtesting.

Extracted from _ab_capture_new.py so that:
  - scripts/run_backtest_nautilus.py (CLI)
  - backend_nautilus/tests/* (A/B harnesses)

...can share the same wiring code without duplication.

Usage:
    from backend_nautilus.backtest.engine_runner import (
        build_registry_and_actors,
        build_strategy,
        run_replay_loop,
        NautilusRunResult,
    )

    registry, actors_with_bar, actors_tick = build_registry_and_actors(
        data_dir=DATA_DIR,
        replay_start_ms=REPLAY_START_MS,
        instrument_id=INSTRUMENT_ID,
        trader_id="CLI-001",
    )

    strat = build_strategy(
        registry=registry,
        instrument_id=INSTRUMENT_ID,
        strategies_dir=STRAT_DIR,
        backtest_config=config,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
    )

    result = run_replay_loop(
        df_trades=df,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
        instrument_id=INSTRUMENT_ID,
        strategy=strat,
        verbose=True,
    )

    trades = result.trade_history
    signals = result.signals
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ── Timeframe constants ────────────────────────────────────────────────────────

_TF_MS: Dict[str, int] = {
    "5m":  300_000,
    "15m": 900_000,
    "1h":  3_600_000,
    "4h":  14_400_000,
    "1D":  86_400_000,
}
_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")
_AGG_TFS = ("5m", "15m", "1h")   # Actors that only support 5m/15m/1h (snapshot-based)


# ── Result container ───────────────────────────────────────────────────────────

@dataclass
class NautilusRunResult:
    """Output of run_replay_loop().

    trade_history: list of SimulatedTrade dicts (from strat._sim.trade_history)
    signals:       list of Signal objects (from strat.signals)
    final_capital: float — final equity after replay
    equity_curve:  list of equity curve dicts (from strat._sim.equity_curve)
    """
    trade_history: List[Dict[str, Any]] = field(default_factory=list)
    signals: List[Any] = field(default_factory=list)
    final_capital: float = 0.0
    equity_curve: List[Dict[str, Any]] = field(default_factory=list)


# ── Period boundary tracker ────────────────────────────────────────────────────

class PeriodBoundaryTracker:
    """Tracks 5/15/60/240/1440-min period boundaries and emits bar close calls.

    Identical logic to _ab_capture_new.py — extracted here so both the CLI
    and the test harnesses share the same implementation.
    """

    def __init__(self, actors_with_bar: list, instrument_id: Any, last_price_ref: dict):
        self._actors = actors_with_bar
        self._instrument_id = instrument_id
        self._last_price = last_price_ref
        self._period_start: Dict[str, int] = {}

    def initialize(self, ts_ms: int) -> None:
        for tf, dur_ms in _TF_MS.items():
            self._period_start[tf] = (ts_ms // dur_ms) * dur_ms

    def feed(self, ts_ms: int) -> List[str]:
        closed: List[str] = []
        for tf in _ALL_TFS:
            dur_ms = _TF_MS[tf]
            new_period = (ts_ms // dur_ms) * dur_ms
            if new_period > self._period_start[tf]:
                closed.append(tf)
                self._period_start[tf] = new_period
        return closed

    def emit_bars(self, closed_tfs: List[str], ts_ms: int) -> None:
        from nautilus_trader.model.data import Bar, BarSpecification, BarType
        from nautilus_trader.model.enums import BarAggregation, PriceType
        from nautilus_trader.model.objects import Price, Quantity

        _spec_map = {
            "5m":  (5,  BarAggregation.MINUTE),
            "15m": (15, BarAggregation.MINUTE),
            "1h":  (1,  BarAggregation.HOUR),
            "4h":  (4,  BarAggregation.HOUR),
            "1D":  (1,  BarAggregation.DAY),
        }
        price_f = self._last_price.get("price", 95000.0)

        for tf in closed_tfs:
            bar_ts_ns = self._period_start[tf] * 1_000_000
            step, agg = _spec_map[tf]
            spec = BarSpecification(step, agg, PriceType.LAST)
            bar_type = BarType(self._instrument_id, spec)
            p = Price.from_str(f"{price_f:.2f}")
            q = Quantity.from_str("1.00000000")
            bar = Bar(
                bar_type=bar_type,
                open=p, high=p, low=p, close=p,
                volume=q,
                ts_event=bar_ts_ns,
                ts_init=bar_ts_ns,
            )
            for actor in self._actors:
                try:
                    actor.on_bar(bar)
                except Exception as exc:
                    logger.debug("on_bar(%s, %s) error: %s", actor.__class__.__name__, tf, exc)


# ── Kernel stub factory ────────────────────────────────────────────────────────

def _make_kernel_stubs(trader_id: str = "RUNNER-001"):
    """Create shared (clock, msgbus, cache, portfolio) set for register_base."""
    from nautilus_trader.common.component import TestClock, MessageBus
    from nautilus_trader.model.identifiers import TraderId
    from nautilus_trader.test_kit.stubs.component import TestComponentStubs

    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    return clock, msgbus, cache, portfolio


# ── Actor wiring ───────────────────────────────────────────────────────────────

def build_registry_and_actors(
    data_dir: Path,
    replay_start_ms: int,
    instrument_id: Any,
    trader_id: str = "RUNNER-001",
    verbose: bool = False,
) -> tuple:
    """Instantiate, register, and seed all 18 Actors.

    Returns:
        (registry, actors_with_bar, actors_tick)

        actors_with_bar: ordered list for bar-close routing (indicator Actors first).
                         Includes TechnicalIndicatorsActor (Módulo 3.3, Actor #19).
        actors_tick:     ordered list for on_trade_tick routing (includes strategy slot
                         — filled by build_strategy() after calling this).
    """
    # Suppress noise unless verbose
    if not verbose:
        logging.getLogger("backend_nautilus.indicators.orderflow.footprint").setLevel(logging.CRITICAL)
        logging.getLogger("backend_nautilus.indicators").setLevel(logging.CRITICAL)
        logging.getLogger("signals").setLevel(logging.CRITICAL)

    # ── Core imports ──────────────────────────────────────────────────────────
    from backend_nautilus.registry.adapter import RegistryAdapter

    # General Actors
    from backend_nautilus.indicators.general.vwap_actor import (
        VWAPActor, VWAP_PUBLISH_THROTTLE_MS, _make_bar_type_1d,
    )
    from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
    from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor
    from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor
    from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
    from backend_nautilus.indicators.general.volume_profile_actor import VolumeProfileActor
    from backend_nautilus.indicators.general.vwap_multiperiod_actor import VwapMultiperiodActor
    from backend_nautilus.indicators.general.price_levels_actor import PriceLevelsActor

    # Technical Indicators Actor (Módulo 3.3)
    from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor

    # OrderFlow Actors
    from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
    from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
    from backend_nautilus.indicators.orderflow.aggressive_actor import (
        AggressiveOrderTrackerActor, _make_bar_type_agg as _agg_bar,
    )
    from backend_nautilus.indicators.orderflow.absorption_actor import (
        AbsorptionActor, _make_bar_type_agg as _abs_bar,
    )
    from backend_nautilus.indicators.orderflow.imbalance_actor import (
        ImbalanceActor, _make_bar_type_agg as _imb_bar,
    )
    from backend_nautilus.indicators.orderflow.trapped_actor import (
        TrappedActor, _make_bar_type_agg as _trap_bar,
    )
    from backend_nautilus.indicators.orderflow.sweep_actor import (
        SweepActor, _make_bar_type_agg as _sweep_bar,
    )
    from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
    from backend_nautilus.indicators.orderflow.oi_signals_actor import OISignalsActor
    from backend_nautilus.indicators.orderflow.footprint_actor import (
        FootprintActor, _make_bar_type_agg as _fp_bar,
    )

    clock, msgbus, cache, portfolio = _make_kernel_stubs(trader_id)

    def reg(actor):
        actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
        return actor

    registry = RegistryAdapter()

    # ── 1. VWAPActor ──────────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding VWAPActor...", flush=True)
    vwap_actor = reg(VWAPActor(
        registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms,
    ))
    vwap_actor._seed_from_klines()
    vwap_actor._last_publish_ts_ms = -VWAP_PUBLISH_THROTTLE_MS
    vwap_actor._bar_type_1d = _make_bar_type_1d(instrument_id)

    # ── 2. OHLCVActor ─────────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding OHLCVActor...", flush=True)
    ohlcv_actor = reg(OHLCVActor(registry=registry, data_dir=data_dir))
    ohlcv_actor._setup_bar_types()
    for tf in _ALL_TFS:
        ohlcv_actor._is_warmed_up[tf] = True

    # ── 3. BarStatsActor ──────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding BarStatsActor...", flush=True)
    bar_stats_actor = reg(BarStatsActor(registry=registry, data_dir=data_dir))
    bar_stats_actor._setup_bar_types()
    bar_stats_actor._seed_all()

    # ── 4. GeneralAccumulatorsActor ───────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding GeneralAccumulatorsActor...", flush=True)
    gen_accum_actor = reg(GeneralAccumulatorsActor(registry=registry, data_dir=data_dir))
    gen_accum_actor._setup_bar_types()
    gen_accum_actor._seed_all()

    # ── 5. OITrackerActor ─────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding OITrackerActor...", flush=True)
    oi_tracker_actor = reg(OITrackerActor(
        registry=registry, data_dir=data_dir, date_from_ms=replay_start_ms,
    ))
    oi_tracker_actor._seed_from_oi_lookup()

    # ── 6. VolumeProfileActor ─────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding VolumeProfileActor...", flush=True)
    vol_profile_actor = reg(VolumeProfileActor(
        registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms,
    ))
    try:
        vol_profile_actor._seed()
    except Exception as exc:
        logger.debug("VolumeProfileActor seed warn: %s", exc)
    vol_profile_actor._last_publish_ts_ms = 0

    # ── 7. VwapMultiperiodActor ───────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding VwapMultiperiodActor...", flush=True)
    vwap_mp_actor = reg(VwapMultiperiodActor(
        registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms,
    ))
    try:
        vwap_mp_actor._seed()
    except Exception as exc:
        logger.debug("VwapMultiperiodActor seed warn: %s", exc)
    if hasattr(vwap_mp_actor, "_last_publish_ts_ms"):
        vwap_mp_actor._last_publish_ts_ms = 0

    # ── 8. PriceLevelsActor ───────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding PriceLevelsActor...", flush=True)
    price_levels_actor = reg(PriceLevelsActor(
        registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms,
    ))
    try:
        price_levels_actor._seed_from_klines()
    except Exception as exc:
        logger.debug("PriceLevelsActor seed warn: %s", exc)
    if hasattr(price_levels_actor, "_last_publish_ts_ms"):
        price_levels_actor._last_publish_ts_ms = 0

    # ── 9. CVDActor ───────────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding CVDActor...", flush=True)
    cvd_actor = reg(CVDActor(registry=registry, data_dir=data_dir, strict_warmup=False))
    cvd_actor._setup_bar_types()
    cvd_actor._seed_all_from_parquet()

    # ── 10. DeltaActor ────────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding DeltaActor...", flush=True)
    delta_actor = reg(DeltaActor(registry=registry, data_dir=data_dir, strict_warmup=False))
    delta_actor._setup_bar_types()
    delta_actor._seed_all()

    # ── 11. AggressiveOrderTrackerActor ───────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding AggressiveOrderTrackerActor...", flush=True)
    aggressive_actor = reg(AggressiveOrderTrackerActor(
        registry=registry, data_dir=data_dir, strict_warmup=False,
    ))
    for tf in _AGG_TFS:
        aggressive_actor._bar_types[tf] = _agg_bar(instrument_id, tf)

    # ── 12. AbsorptionActor ───────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding AbsorptionActor...", flush=True)
    absorption_actor = reg(AbsorptionActor(registry=registry, data_dir=data_dir))
    try:
        for tf in _ALL_TFS:
            absorption_actor._bar_types[tf] = _abs_bar(instrument_id, tf)
    except Exception:
        pass

    # ── 13. ImbalanceActor ────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding ImbalanceActor...", flush=True)
    imbalance_actor = reg(ImbalanceActor(registry=registry, data_dir=data_dir))
    try:
        for tf in _ALL_TFS:
            imbalance_actor._bar_types[tf] = _imb_bar(instrument_id, tf)
    except Exception:
        pass

    # ── 14. TrappedActor ──────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding TrappedActor...", flush=True)
    trapped_actor = reg(TrappedActor(registry=registry, data_dir=data_dir))
    for tf in _AGG_TFS:
        trapped_actor._bar_types[tf] = _trap_bar(instrument_id, tf)

    # ── 15. SweepActor ────────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding SweepActor...", flush=True)
    sweep_actor = reg(SweepActor(registry=registry, data_dir=data_dir))
    for tf in _AGG_TFS:
        sweep_actor._bar_types[tf] = _sweep_bar(instrument_id, tf)

    # ── 16. LevelRejectionActor ───────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding LevelRejectionActor...", flush=True)
    level_rej_actor = reg(LevelRejectionActor(
        registry=registry, data_dir=data_dir, strict_warmup=False,
    ))
    level_rej_actor._setup_bar_types()
    level_rej_actor._seed_all()

    # ── 17. OISignalsActor ────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding OISignalsActor...", flush=True)
    oi_signals_actor = reg(OISignalsActor(
        registry=registry, data_dir=data_dir, strict_warmup=False,
    ))
    oi_signals_actor._setup_bar_types()
    oi_signals_actor._seed_all()

    # ── 18. FootprintActor ────────────────────────────────────────────────────
    if verbose:
        print("[RUNNER] Seeding FootprintActor...", flush=True)
    footprint_actor = reg(FootprintActor(
        registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms,
    ))
    try:
        footprint_actor._open_all_periods(replay_start_ms)
        footprint_actor._seed_live_bars()
    except Exception as exc:
        logger.debug("FootprintActor seed warn: %s", exc)
    for tf in _ALL_TFS:
        footprint_actor._bar_types[tf] = _fp_bar(instrument_id, tf)

    # ── 19. TechnicalIndicatorsActor (Módulo 3.3) ─────────────────────────────
    if verbose:
        print("[RUNNER] Wiring TechnicalIndicatorsActor (Módulo 3.3)...", flush=True)
    technical_actor = reg(TechnicalIndicatorsActor(registry=registry, data_dir=data_dir))
    # Pre-build bar_type_map without calling on_start() (no msgbus available here)
    from backend_nautilus.indicators.technical.technical_actor import _TF_TO_BAR_SPEC
    for tf_key, (step, agg) in _TF_TO_BAR_SPEC.items():
        from nautilus_trader.model.data import BarSpecification, BarType
        from nautilus_trader.model.enums import PriceType
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(instrument_id, spec)
        technical_actor._bar_type_map[str(bt)] = tf_key

    # ── Actor lists ───────────────────────────────────────────────────────────
    # Order: indicator Actors FIRST; strategy appended by build_strategy().
    actors_with_bar = [
        vwap_actor,         # 1D bar close
        ohlcv_actor,        # all TFs (must fire before strategy)
        bar_stats_actor,    # all TFs (bar_stats_4h_history critical for market mode)
        gen_accum_actor,    # all TFs
        cvd_actor,          # all TFs (cvd_divergence_4h for market mode)
        delta_actor,        # all TFs
        aggressive_actor,
        absorption_actor,
        imbalance_actor,
        trapped_actor,
        sweep_actor,
        level_rej_actor,
        oi_signals_actor,
        footprint_actor,
        vol_profile_actor,  # internal boundary detection
        vwap_mp_actor,      # internal boundary detection
        price_levels_actor,
        technical_actor,    # Módulo 3.3 — bar-based technical indicators (fire before strategy)
        # strategy appended last by build_strategy()
    ]

    actors_tick = [
        vwap_actor,
        ohlcv_actor,
        bar_stats_actor,
        gen_accum_actor,
        oi_tracker_actor,
        vol_profile_actor,
        vwap_mp_actor,
        price_levels_actor,
        cvd_actor,
        delta_actor,
        aggressive_actor,
        absorption_actor,
        imbalance_actor,
        trapped_actor,
        sweep_actor,
        level_rej_actor,
        oi_signals_actor,
        footprint_actor,
        # technical_actor is bar-based only — NOT in actors_tick (no on_trade_tick needed)
        # strategy appended last by build_strategy()
    ]

    return registry, actors_with_bar, actors_tick


def build_strategy(
    registry: Any,
    instrument_id: Any,
    strategies_dir: str,
    backtest_config: Any,
    actors_with_bar: list,
    actors_tick: list,
) -> Any:
    """Wire YAMLSignalStrategy (Actor 19) and append it to both actor lists.

    Mutates actors_with_bar and actors_tick in-place (appends strategy last).

    Returns the wired YAMLSignalStrategy instance.
    """
    from nautilus_trader.model.data import BarType, BarSpecification
    from nautilus_trader.model.enums import BarAggregation, PriceType

    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.exit_manager import ExitManager
    from backend_nautilus.signals.market_mode import MarketModeClassifier
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy, YAMLSignalStrategyConfig,
        _5M_STEP, _5M_AGG, _4H_STEP, _4H_AGG,
    )
    from backend_nautilus.backtest.simulator import TradeSimulator

    config_strat = YAMLSignalStrategyConfig(
        strategies_dir=strategies_dir,
        registry=registry,
        backtest_mode="precise",
        backtest_config=backtest_config,
    )
    strat = YAMLSignalStrategy(config_strat)

    # Wire sub-components manually (no Nautilus kernel)
    bridge = RegistryBridge(registry, mode="precise")
    strat._bridge = bridge

    mm = MarketModeClassifier(bridge)
    mm._backtest_mode = True
    strat._market_mode = mm

    ce = ContextEvaluator(bridge, mm)
    ce._backtest_mode = True
    strat._context_evaluator = ce

    te = TriggerEvaluator(bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    strat._trigger_evaluator = te

    strat._strategies = load_strategies(strategies_dir)

    # Bar type routing
    strat._bar_type_5m = BarType(
        instrument_id, BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST),
    )
    strat._bar_type_4h = BarType(
        instrument_id, BarSpecification(_4H_STEP, _4H_AGG, PriceType.LAST),
    )

    # Wire TradeSimulator and ExitManager
    strat._sim = TradeSimulator(backtest_config)
    strat._exit_manager = ExitManager(registry=bridge, freshness_tracker=None)
    strat._exit_manager._backtest_mode = True
    strat._current_position = None
    strat._last_eval_ms = 0.0
    strat._last_day = -1

    # Append strategy LAST to both actor lists
    actors_with_bar.append(strat)
    actors_tick.append(strat)

    return strat


# ── Replay loop ────────────────────────────────────────────────────────────────

def run_replay_loop(
    df_trades: Any,
    actors_with_bar: list,
    actors_tick: list,
    instrument_id: Any,
    strategy: Any,
    verbose: bool = False,
    progress_every: int = 500_000,
) -> NautilusRunResult:
    """Execute the tick-by-tick replay loop over a pre-loaded aggTrades DataFrame.

    Args:
        df_trades:      pandas DataFrame with columns [timestamp, price, quantity,
                        is_buyer_maker], sorted ascending by timestamp.
        actors_with_bar: ordered actor list for on_bar routing.
        actors_tick:    ordered actor list for on_trade_tick routing.
        instrument_id:  Nautilus InstrumentId for tick/bar construction.
        strategy:       wired YAMLSignalStrategy (last element of both actor lists).
        verbose:        print progress every progress_every rows.
        progress_every: how often to print progress (default 500_000).

    Returns:
        NautilusRunResult with trade_history, signals, final_capital, equity_curve.
    """
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Price, Quantity
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide

    total = len(df_trades)
    last_price: dict = {"price": 95000.0}
    boundary = PeriodBoundaryTracker(actors_with_bar, instrument_id, last_price)
    initialized = False

    for i, row in enumerate(df_trades.itertuples(index=False)):
        ts_ms = int(row.timestamp)
        ts_ns = ts_ms * 1_000_000
        price = float(row.price)
        qty   = float(row.quantity)
        is_bm = bool(row.is_buyer_maker)
        aggressor = AggressorSide.SELLER if is_bm else AggressorSide.BUYER

        tick = TradeTick(
            instrument_id=instrument_id,
            price=Price.from_str(f"{price:.2f}"),
            size=Quantity.from_str(f"{qty:.8f}"),
            aggressor_side=aggressor,
            trade_id=TradeId(f"T{i}"),
            ts_event=ts_ns,
            ts_init=ts_ns,
        )
        last_price["price"] = price

        if not initialized:
            boundary.initialize(ts_ms)
            initialized = True

        closed_tfs = boundary.feed(ts_ms)
        if closed_tfs:
            boundary.emit_bars(closed_tfs, ts_ms)

        for actor in actors_tick:
            actor.on_trade_tick(tick)

        if verbose and i > 0 and i % progress_every == 0:
            registry = strategy._config.registry
            price_r = registry.get("ohlcv_close") or registry.get("ohlcv_4h_close")
            print(
                f"[RUNNER] {i:,}/{total:,} | signals={len(strategy.signals)} "
                f"| trades={len(strategy._sim.trade_history)} | price={price_r!r}",
                flush=True,
            )

    # Force-close any open position
    strategy.on_stop()

    sim = strategy._sim
    return NautilusRunResult(
        trade_history=[t.to_dict() for t in sim.trade_history],
        signals=strategy.signals,
        final_capital=sim.capital,
        equity_curve=sim.equity_curve,
    )
