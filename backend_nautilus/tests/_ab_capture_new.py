"""NEW engine (Nautilus) signal capture — A/B parity real run.

Runs ALL 19 Actors + YAMLSignalStrategy over 2026-03-10 real aggTrades.
Captures signals -> _signals_new.json (same directory as this file).

Actors wired (19 total):
  General (8):
    1. VWAPActor              — vwap_session_tap + all VWAP keys
    2. OHLCVActor             — ohlcv_close, ohlcv_4h_close (price source)
    3. BarStatsActor          — bar_stats_4h_history (market mode)
    4. GeneralAccumulatorsActor — volume_percentile, trade_activity
    5. OITrackerActor         — oi_current, oi_percentile_week
    6. VolumeProfileActor     — vpoc_4h, vah_4h, val_4h
    7. VwapMultiperiodActor   — vwap_weekly, vwap_monthly
    8. PriceLevelsActor       — price_high_*, price_low_*

  OrderFlow (11):
    9.  CVDActor              — cvd_divergence_4h (market mode)
    10. DeltaActor            — delta_5m, delta_accum_*
    11. AggressiveOrderTrackerActor — large_buyer_pressure
    12. AbsorptionActor       — absorption_5m
    13. ImbalanceActor        — imbalance_5m
    14. TrappedActor          — trapped_longs_active
    15. SweepActor            — sweep_detected
    16. LevelRejectionActor   — rejection_at_level
    17. OISignalsActor        — oi_squeeze_4h (market mode)
    18. FootprintActor        — footprint_vpoc_5m
    19. YAMLSignalStrategy    — strategy interpreter (registered LAST)

Design:
  - All actors share ONE RegistryAdapter (flat dict, single-threaded).
  - Each actor uses register_base(TestClock, MessageBus, cache, portfolio).
  - Actors are seeded MANUALLY (on_start skipped to avoid subscribe_* calls).
  - Bar objects are constructed manually when period boundaries cross.
  - YAMLSignalStrategy wired manually without Nautilus kernel.

Run with nautilus venv from RTB-Flow-nautilus root:
    cd C:/Users/ramir/Desktop/RTB-Flow-nautilus
    .venv-nautilus/Scripts/python.exe backend_nautilus/tests/_ab_capture_new.py
"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

logging.basicConfig(level=logging.WARNING)
# Silence noisy actor loggers during replay
logging.getLogger("backend_nautilus.indicators.orderflow.footprint").setLevel(logging.CRITICAL)
logging.getLogger("backend_nautilus.indicators").setLevel(logging.CRITICAL)
logging.getLogger("signals").setLevel(logging.CRITICAL)

NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
MASTER_ROOT   = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
sys.path.insert(0, NAUTILUS_ROOT)
os.chdir(NAUTILUS_ROOT)

import pandas as pd

DAY              = "2026-03-10"
STRAT_NAME       = "05152026_diagnostic_vwap_tap_fidelity"
STRAT_DIR        = os.path.join(MASTER_ROOT, "backend/signals/strategies")
DATA_DIR         = Path(MASTER_ROOT) / "data"
AGG_TRADES       = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"
OUT_FILE         = os.path.join(os.path.dirname(__file__), "_signals_new.json")

# 2026-03-10 00:00:00 UTC in ms
REPLAY_START_MS  = 1_773_100_800_000

# TF durations in ms
_TF_MS = {
    "5m":  300_000,
    "15m": 900_000,
    "1h":  3_600_000,
    "4h":  14_400_000,
    "1D":  86_400_000,
}
_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")


# ---------------------------------------------------------------------------
# Bar factory helpers
# ---------------------------------------------------------------------------

def _make_bar_obj(instrument_id, tf: str, ts_close_ns: int, price: float, volume: float = 1.0):
    """Construct a Nautilus Bar object for a given TF close."""
    from nautilus_trader.model.data import Bar, BarType, BarSpecification
    from nautilus_trader.model.enums import BarAggregation, PriceType
    from nautilus_trader.model.objects import Price, Quantity

    _spec_map = {
        "5m":  (5,  BarAggregation.MINUTE),
        "15m": (15, BarAggregation.MINUTE),
        "1h":  (1,  BarAggregation.HOUR),
        "4h":  (4,  BarAggregation.HOUR),
        "1D":  (1,  BarAggregation.DAY),
    }
    step, agg = _spec_map[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    bar_type = BarType(instrument_id, spec)
    p = Price.from_str(f"{price:.2f}")
    q = Quantity.from_str(f"{volume:.8f}")
    return Bar(
        bar_type=bar_type,
        open=p, high=p, low=p, close=p,
        volume=q,
        ts_event=ts_close_ns,
        ts_init=ts_close_ns,
    )


# ---------------------------------------------------------------------------
# Actor setup helpers
# ---------------------------------------------------------------------------

def _make_kernel_stubs(trader_id: str = "AB-001"):
    """Create a shared (clock, msgbus, cache, portfolio) set for register_base."""
    from nautilus_trader.common.component import TestClock, MessageBus
    from nautilus_trader.model.identifiers import TraderId
    from nautilus_trader.test_kit.stubs.component import TestComponentStubs

    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    return clock, msgbus, cache, portfolio


def _register(actor, clock, msgbus, cache, portfolio):
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor


# ---------------------------------------------------------------------------
# Period boundary tracker (drives bar closes during replay)
# ---------------------------------------------------------------------------

class PeriodBoundaryTracker:
    """Tracks 5/15/60/240/1440-min period boundaries and emits bar close calls."""

    def __init__(self, actors_with_bar: list, instrument_id, last_price_ref: dict):
        """
        actors_with_bar: list of actors that have on_bar(Bar) and react to bar closes.
        last_price_ref: mutable dict with key 'price' holding last trade price.
        """
        self._actors = actors_with_bar
        self._instrument_id = instrument_id
        self._last_price = last_price_ref
        # Current period starts: floored to boundaries
        self._period_start: dict[str, int] = {}

    def initialize(self, ts_ms: int) -> None:
        """Set initial period starts from first tick timestamp."""
        for tf, dur_ms in _TF_MS.items():
            self._period_start[tf] = (ts_ms // dur_ms) * dur_ms

    def feed(self, ts_ms: int) -> list[str]:
        """Check if ts_ms crosses a boundary for any TF. Return list of TFs that closed."""
        closed_tfs = []
        for tf in _ALL_TFS:
            dur_ms = _TF_MS[tf]
            new_period = (ts_ms // dur_ms) * dur_ms
            if new_period > self._period_start[tf]:
                closed_tfs.append(tf)
                self._period_start[tf] = new_period
        return closed_tfs

    def emit_bars(self, closed_tfs: list[str], ts_ms: int) -> None:
        """Build Bar objects and call on_bar() for each actor for each closed TF."""
        price = self._last_price.get("price", 95000.0)
        for tf in closed_tfs:
            # Bar ts_event = end of the JUST-closed period (= start of new period * 1_000_000 ns)
            bar_ts_ns = self._period_start[tf] * 1_000_000  # new period start in ns
            bar = _make_bar_obj(self._instrument_id, tf, bar_ts_ns, price)
            for actor in self._actors:
                try:
                    actor.on_bar(bar)
                except Exception as exc:
                    actor_name = actor.__class__.__name__
                    logging.debug("on_bar(%s, %s) error: %s", actor_name, tf, exc)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    from nautilus_trader.model.identifiers import InstrumentId, TradeId
    from nautilus_trader.model.objects import Price, Quantity
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide

    # ── Core imports ──────────────────────────────────────────────────────────
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.market_mode import MarketModeClassifier
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy, YAMLSignalStrategyConfig, _EVAL_THROTTLE_MS,
        _5M_STEP, _5M_AGG,
    )

    # ── Actor imports ─────────────────────────────────────────────────────────
    # General
    from backend_nautilus.indicators.general.vwap_actor import (
        VWAPActor, VWAP_PUBLISH_THROTTLE_MS,
    )
    from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
    from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor
    from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor
    from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
    from backend_nautilus.indicators.general.volume_profile_actor import VolumeProfileActor
    from backend_nautilus.indicators.general.vwap_multiperiod_actor import VwapMultiperiodActor
    from backend_nautilus.indicators.general.price_levels_actor import PriceLevelsActor

    # OrderFlow
    from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor, TIMEFRAMES as CVD_TFS
    from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
    from backend_nautilus.indicators.orderflow.aggressive_actor import AggressiveOrderTrackerActor
    from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor
    from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor
    from backend_nautilus.indicators.orderflow.trapped_actor import TrappedActor
    from backend_nautilus.indicators.orderflow.sweep_actor import SweepActor
    from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
    from backend_nautilus.indicators.orderflow.oi_signals_actor import OISignalsActor
    from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor

    # ── Shared kernel stubs ───────────────────────────────────────────────────
    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    clock, msgbus, cache, portfolio = _make_kernel_stubs("AB-FULL-001")

    def reg(actor):
        return _register(actor, clock, msgbus, cache, portfolio)

    # ── Shared registry ───────────────────────────────────────────────────────
    registry = RegistryAdapter()

    # ── 1. VWAPActor ──────────────────────────────────────────────────────────
    print("[NEW] Seeding VWAPActor...", flush=True)
    vwap_actor = reg(VWAPActor(
        registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS,
    ))
    vwap_actor._seed_from_klines()
    vwap_actor._last_publish_ts_ms = -VWAP_PUBLISH_THROTTLE_MS
    # _bar_type_1d needed for on_bar routing
    from backend_nautilus.indicators.general.vwap_actor import _make_bar_type_1d
    vwap_actor._bar_type_1d = _make_bar_type_1d(INSTRUMENT_ID)

    # ── 2. OHLCVActor ─────────────────────────────────────────────────────────
    print("[NEW] Seeding OHLCVActor...", flush=True)
    ohlcv_actor = reg(OHLCVActor(registry=registry, data_dir=DATA_DIR))
    ohlcv_actor._setup_bar_types()
    for tf in _ALL_TFS:
        ohlcv_actor._is_warmed_up[tf] = True  # pure tick, no kline seed needed

    # ── 3. BarStatsActor ─────────────────────────────────────────────────────
    print("[NEW] Seeding BarStatsActor...", flush=True)
    bar_stats_actor = reg(BarStatsActor(registry=registry, data_dir=DATA_DIR))
    bar_stats_actor._setup_bar_types()
    bar_stats_actor._seed_all()

    # ── 4. GeneralAccumulatorsActor ───────────────────────────────────────────
    print("[NEW] Seeding GeneralAccumulatorsActor...", flush=True)
    gen_accum_actor = reg(GeneralAccumulatorsActor(registry=registry, data_dir=DATA_DIR))
    gen_accum_actor._setup_bar_types()
    gen_accum_actor._seed_all()

    # ── 5. OITrackerActor ────────────────────────────────────────────────────
    print("[NEW] Seeding OITrackerActor...", flush=True)
    oi_tracker_actor = reg(OITrackerActor(
        registry=registry, data_dir=DATA_DIR, date_from_ms=REPLAY_START_MS,
    ))
    oi_tracker_actor._seed_from_oi_lookup()

    # ── 6. VolumeProfileActor ────────────────────────────────────────────────
    print("[NEW] Seeding VolumeProfileActor...", flush=True)
    vol_profile_actor = reg(VolumeProfileActor(
        registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS,
    ))
    try:
        vol_profile_actor._seed()
    except Exception as exc:
        print(f"[NEW] VolumeProfileActor seed WARN: {exc}", flush=True)
    vol_profile_actor._last_publish_ts_ms = 0

    # ── 7. VwapMultiperiodActor ───────────────────────────────────────────────
    print("[NEW] Seeding VwapMultiperiodActor...", flush=True)
    vwap_mp_actor = reg(VwapMultiperiodActor(
        registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS,
    ))
    try:
        vwap_mp_actor._seed()
    except Exception as exc:
        print(f"[NEW] VwapMultiperiodActor seed WARN: {exc}", flush=True)
    # Set last_publish to force first publish
    if hasattr(vwap_mp_actor, '_last_publish_ts_ms'):
        vwap_mp_actor._last_publish_ts_ms = 0

    # ── 8. PriceLevelsActor ──────────────────────────────────────────────────
    print("[NEW] Seeding PriceLevelsActor...", flush=True)
    price_levels_actor = reg(PriceLevelsActor(
        registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS,
    ))
    try:
        price_levels_actor._seed_from_klines()
    except Exception as exc:
        print(f"[NEW] PriceLevelsActor seed WARN: {exc}", flush=True)
    if hasattr(price_levels_actor, '_last_publish_ts_ms'):
        price_levels_actor._last_publish_ts_ms = 0

    # ── 9. CVDActor ───────────────────────────────────────────────────────────
    print("[NEW] Seeding CVDActor...", flush=True)
    cvd_actor = reg(CVDActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    cvd_actor._setup_bar_types()
    cvd_actor._seed_all_from_parquet()

    # ── 10. DeltaActor ────────────────────────────────────────────────────────
    print("[NEW] Seeding DeltaActor...", flush=True)
    delta_actor = reg(DeltaActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    delta_actor._setup_bar_types()
    delta_actor._seed_all()

    # ── 11. AggressiveOrderTrackerActor ───────────────────────────────────────
    print("[NEW] Seeding AggressiveOrderTrackerActor...", flush=True)
    from backend_nautilus.indicators.orderflow.aggressive_actor import (
        _make_bar_type_agg as _agg_make_bar,
    )
    # Only supports 5m/15m/1h bars (not 4h/1D) — uses _SNAPSHOT_TFS
    _AGG_TFS = ("5m", "15m", "1h")
    aggressive_actor = reg(AggressiveOrderTrackerActor(
        registry=registry, data_dir=DATA_DIR, strict_warmup=False,
    ))
    # Does not extend BaseAccumulatorActor → setup bar_types manually
    for tf in _AGG_TFS:
        aggressive_actor._bar_types[tf] = _agg_make_bar(INSTRUMENT_ID, tf)
    # No _is_warmed_up attr — no warmup needed (pure tick accumulator)

    # ── 12. AbsorptionActor ───────────────────────────────────────────────────
    print("[NEW] Seeding AbsorptionActor...", flush=True)
    absorption_actor = reg(AbsorptionActor(registry=registry, data_dir=DATA_DIR))
    # Setup bar types manually
    from backend_nautilus.indicators.orderflow.absorption_actor import (
        _make_bar_type_agg as _abs_make_bar,
    )
    try:
        for tf in _ALL_TFS:
            absorption_actor._bar_types[tf] = _abs_make_bar(INSTRUMENT_ID, tf)
    except Exception:
        pass
    # No kline seed for absorption (it starts from 0)

    # ── 13. ImbalanceActor ────────────────────────────────────────────────────
    print("[NEW] Seeding ImbalanceActor...", flush=True)
    imbalance_actor = reg(ImbalanceActor(registry=registry, data_dir=DATA_DIR))
    # Setup bar types
    try:
        from backend_nautilus.indicators.orderflow.imbalance_actor import (
            _make_bar_type_agg as _imb_make_bar,
        )
        for tf in _ALL_TFS:
            imbalance_actor._bar_types[tf] = _imb_make_bar(INSTRUMENT_ID, tf)
    except Exception:
        pass

    # ── 14. TrappedActor ──────────────────────────────────────────────────────
    print("[NEW] Seeding TrappedActor...", flush=True)
    from backend_nautilus.indicators.orderflow.trapped_actor import (
        _make_bar_type_agg as _trap_make_bar,
    )
    # Only supports 5m/15m/1h — uses _SNAPSHOT_TFS
    _TRAP_TFS = ("5m", "15m", "1h")
    trapped_actor = reg(TrappedActor(registry=registry, data_dir=DATA_DIR))
    for tf in _TRAP_TFS:
        trapped_actor._bar_types[tf] = _trap_make_bar(INSTRUMENT_ID, tf)

    # ── 15. SweepActor ────────────────────────────────────────────────────────
    print("[NEW] Seeding SweepActor...", flush=True)
    from backend_nautilus.indicators.orderflow.sweep_actor import (
        _make_bar_type_agg as _sweep_make_bar,
    )
    # Only supports 5m/15m/1h — uses _SNAPSHOT_TFS
    _SWEEP_TFS = ("5m", "15m", "1h")
    sweep_actor = reg(SweepActor(registry=registry, data_dir=DATA_DIR))
    for tf in _SWEEP_TFS:
        sweep_actor._bar_types[tf] = _sweep_make_bar(INSTRUMENT_ID, tf)

    # ── 16. LevelRejectionActor ───────────────────────────────────────────────
    print("[NEW] Seeding LevelRejectionActor...", flush=True)
    level_rej_actor = reg(LevelRejectionActor(
        registry=registry, data_dir=DATA_DIR, strict_warmup=False,
    ))
    level_rej_actor._setup_bar_types()
    level_rej_actor._seed_all()

    # ── 17. OISignalsActor ────────────────────────────────────────────────────
    print("[NEW] Seeding OISignalsActor...", flush=True)
    oi_signals_actor = reg(OISignalsActor(
        registry=registry, data_dir=DATA_DIR, strict_warmup=False,
    ))
    oi_signals_actor._setup_bar_types()
    oi_signals_actor._seed_all()

    # ── 18. FootprintActor ────────────────────────────────────────────────────
    print("[NEW] Seeding FootprintActor...", flush=True)
    footprint_actor = reg(FootprintActor(
        registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS,
    ))
    # I-B: open_period BEFORE any add_trade (normally done in on_start)
    try:
        footprint_actor._open_all_periods(REPLAY_START_MS)
        footprint_actor._seed_live_bars()
    except Exception as exc:
        print(f"[NEW] FootprintActor seed WARN: {exc}", flush=True)
    # Setup bar_types for on_bar routing
    from backend_nautilus.indicators.orderflow.footprint_actor import (
        _make_bar_type_agg as _fp_make_bar,
    )
    for tf in _ALL_TFS:
        footprint_actor._bar_types[tf] = _fp_make_bar(INSTRUMENT_ID, tf)

    # ── 19. YAMLSignalStrategy (registered LAST) ──────────────────────────────
    print("[NEW] Wiring YAMLSignalStrategy...", flush=True)
    config_strat = YAMLSignalStrategyConfig(
        strategies_dir=STRAT_DIR,
        registry=registry,
        backtest_mode="precise",
    )
    strat = YAMLSignalStrategy(config_strat)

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

    strat._strategies = load_strategies(STRAT_DIR)
    print(f"[NEW] Strategies loaded: {len(strat._strategies)} total", flush=True)

    # Wire bar_type_5m so on_bar routing works in the harness.
    from nautilus_trader.model.data import BarType as _BarType, BarSpecification as _BarSpec
    from nautilus_trader.model.enums import BarAggregation as _BarAgg, PriceType as _PriceType
    strat._bar_type_5m = _BarType(
        INSTRUMENT_ID,
        _BarSpec(_5M_STEP, _5M_AGG, _PriceType.LAST),
    )
    # Wire bar_type_4h (ensure consistency with strategy routing)
    from backend_nautilus.signals.yaml_signal_strategy import _4H_STEP, _4H_AGG
    strat._bar_type_4h = _BarType(
        INSTRUMENT_ID,
        _BarSpec(_4H_STEP, _4H_AGG, _PriceType.LAST),
    )

    # ── All actors/objects list for on_bar routing ─────────────────────────────
    # Order matters: indicator Actors FIRST, strategy LAST.
    # This mirrors real Nautilus registration order: Actors process on_bar before
    # the strategy, so when strategy.on_bar(5min) fires the registry is fully updated.
    actors_with_bar = [
        vwap_actor,         # 1D bar close
        ohlcv_actor,        # all TFs (publishes ohlcv_close — must fire before strategy)
        bar_stats_actor,    # all TFs (bar_stats_4h_history critical for market mode)
        gen_accum_actor,    # all TFs (volume/trade)
        cvd_actor,          # all TFs (cvd_divergence_4h for market mode)
        delta_actor,        # all TFs
        aggressive_actor,   # all TFs
        absorption_actor,   # all TFs
        imbalance_actor,    # all TFs
        trapped_actor,      # all TFs
        sweep_actor,        # all TFs
        level_rej_actor,    # all TFs
        oi_signals_actor,   # all TFs
        footprint_actor,    # all TFs
        vol_profile_actor,  # no explicit on_bar, handles boundary internally
        vwap_mp_actor,      # no on_bar (VwapMultiperiodActor handles boundary internally)
        price_levels_actor, # 5m/15m/1h bar events
        strat,              # LAST: evaluates after all Actors updated the registry
    ]

    # ── Load aggTrades parquet ────────────────────────────────────────────────
    if not AGG_TRADES.exists():
        print(f"[NEW] ERROR: aggTrades file not found: {AGG_TRADES}", flush=True)
        sys.exit(1)

    df = pd.read_parquet(AGG_TRADES)
    df = df.sort_values("timestamp").reset_index(drop=True)
    total = len(df)
    print(f"[NEW] Loaded {total:,} trades for {DAY}", flush=True)

    # ── Period boundary tracker ───────────────────────────────────────────────
    last_price = {"price": 95000.0}
    boundary = PeriodBoundaryTracker(actors_with_bar, INSTRUMENT_ID, last_price)

    # ── Replay loop ───────────────────────────────────────────────────────────
    strat._last_eval_ms = 0.0
    strat._last_day     = -1

    initialized = False

    for i, row in enumerate(df.itertuples(index=False)):
        ts_ms  = int(row.timestamp)
        ts_ns  = ts_ms * 1_000_000
        price  = float(row.price)
        qty    = float(row.quantity)

        is_buyer_maker = bool(row.is_buyer_maker)
        aggressor = AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER

        tick = TradeTick(
            instrument_id=INSTRUMENT_ID,
            price=Price.from_str(f"{price:.2f}"),
            size=Quantity.from_str(f"{qty:.8f}"),
            aggressor_side=aggressor,
            trade_id=TradeId(f"T{i}"),
            ts_event=ts_ns,
            ts_init=ts_ns,
        )

        # Update last price reference for bar construction
        last_price["price"] = price

        # Initialize period boundaries on first tick
        if not initialized:
            boundary.initialize(ts_ms)
            initialized = True

        # ── Check boundary BEFORE feeding actors ─────────────────────────────
        # Matches master's per-segment model: bar close is processed before the
        # first tick of the next segment. boundary.emit_bars sends on_bar() to
        # all objects in actors_with_bar (indicator Actors + strategy, in order).
        # Strategy.on_bar(5min) fires AFTER all Actor.on_bar() calls → registry
        # state is fully updated before _evaluate runs.
        closed_tfs = boundary.feed(ts_ms)
        if closed_tfs:
            boundary.emit_bars(closed_tfs, ts_ms)

        # ── Feed all 18 indicator actors with current tick ────────────────────
        # 1. VWAPActor
        vwap_actor.on_trade_tick(tick)

        # 2. OHLCVActor
        ohlcv_actor.on_trade_tick(tick)

        # 3. BarStatsActor
        bar_stats_actor.on_trade_tick(tick)

        # 4. GeneralAccumulatorsActor
        gen_accum_actor.on_trade_tick(tick)

        # 5. OITrackerActor
        oi_tracker_actor.on_trade_tick(tick)

        # 6. VolumeProfileActor (has its own boundary detection internally)
        vol_profile_actor.on_trade_tick(tick)

        # 7. VwapMultiperiodActor
        vwap_mp_actor.on_trade_tick(tick)

        # 8. PriceLevelsActor
        price_levels_actor.on_trade_tick(tick)

        # 9. CVDActor
        cvd_actor.on_trade_tick(tick)

        # 10. DeltaActor
        delta_actor.on_trade_tick(tick)

        # 11. AggressiveOrderTrackerActor
        aggressive_actor.on_trade_tick(tick)

        # 12. AbsorptionActor
        absorption_actor.on_trade_tick(tick)

        # 13. ImbalanceActor
        imbalance_actor.on_trade_tick(tick)

        # 14. TrappedActor
        trapped_actor.on_trade_tick(tick)

        # 15. SweepActor
        sweep_actor.on_trade_tick(tick)

        # 16. LevelRejectionActor
        level_rej_actor.on_trade_tick(tick)

        # 17. OISignalsActor
        oi_signals_actor.on_trade_tick(tick)

        # 18. FootprintActor
        footprint_actor.on_trade_tick(tick)

        # 19. YAMLSignalStrategy — daily reset only (evaluation is in on_bar(5min))
        strat.on_trade_tick(tick)

        # ── Progress reporting ────────────────────────────────────────────────
        if i % 500_000 == 0 and i > 0:
            vst     = registry.get("vwap_session_tap")
            price_r = registry.get("ohlcv_close") or registry.get("ohlcv_4h_close")
            mode_keys = {
                "bar_hist": bool(registry.get("bar_stats_4h_history")),
                "cvd_div":  registry.get("cvd_divergence_4h"),
                "oi_sq":    registry.get("oi_squeeze_4h"),
            }
            print(
                f"[NEW] {i:,}/{total:,} | signals={len(strat.signals)} "
                f"| vwap_tap={vst} | price={price_r!r} | ctx={mode_keys}",
                flush=True,
            )

    print(f"[NEW] Replay done. {len(strat.signals)} signals captured.", flush=True)

    # ── Diagnostic: key registry state ───────────────────────────────────────
    print("[NEW] Final registry state (key indicators):")
    for key in [
        "vwap_session_tap", "ohlcv_close", "ohlcv_4h_close",
        "bar_stats_4h_history", "cvd_divergence_4h", "oi_squeeze_4h",
        "vah_4h", "val_4h",
    ]:
        val = registry.get(key)
        # Truncate long lists
        if isinstance(val, list):
            val = f"[{len(val)} items]"
        print(f"  {key} = {val!r}", flush=True)

    for s in strat.signals[:5]:
        print(f"  strategy={s.strategy_name} dir={s.type.value} ts={s.timestamp}", flush=True)
    if len(strat.signals) > 5:
        print(f"  ... ({len(strat.signals) - 5} more)", flush=True)

    # ── Write output ─────────────────────────────────────────────────────────
    captured = [
        {
            "strategy":     s.strategy_name,
            "direction":    s.type.value,
            "timestamp_ms": int(s.timestamp),
        }
        for s in strat.signals
    ]

    with open(OUT_FILE, "w") as f:
        json.dump(captured, f, indent=2)
    print(f"[NEW] Written -> {OUT_FILE}", flush=True)


if __name__ == "__main__":
    main()
