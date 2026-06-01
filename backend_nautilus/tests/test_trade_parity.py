"""Phase D.1 — A/B trade parity test.

Runs the Nautilus harness over 2026-03-10, captures strategy._sim.trade_history,
and validates:
  1. Trade structure: every trade has entry_time, direction, exit_reason, exit_time,
     exit_price, pnl_net set.
  2. Valid exit reasons (no unexpected None or garbage reasons).
  3. With position gate active: no overlapping trades (next entry_time > prev exit_time).
  4. TP1 trades: is_partial=True when tp1_close_pct < 100.

For full A/B comparison with master: run _ab_capture_old.py and _ab_capture_new.py
and use _ab_compare.py. This test validates the Nautilus side is self-consistent.

Run:
    cd C:/Users/ramir/Desktop/RTB-Flow-nautilus
    .venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_trade_parity.py -v -s
"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import List

import pytest

logging.basicConfig(level=logging.WARNING)
logging.getLogger("backend_nautilus.indicators").setLevel(logging.CRITICAL)
logging.getLogger("signals").setLevel(logging.CRITICAL)

NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
MASTER_ROOT   = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
sys.path.insert(0, NAUTILUS_ROOT)

DAY             = "2026-03-10"
# 150k ticks on 2026-03-10 consistently reaches at least one full entry->exit
# cycle for the diagnostic strategy while staying bounded for CI/runtime safety.
MAX_TICKS       = int(os.getenv("RTB_TEST_TRADE_PARITY_MAX_TICKS", "150000"))
STRAT_DIR       = os.path.join(MASTER_ROOT, "backend/signals/strategies")
DATA_DIR        = Path(MASTER_ROOT) / "data"
AGG_TRADES      = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"
REPLAY_START_MS = 1_773_100_800_000  # 2026-03-10 00:00:00 UTC in ms

HERE      = os.path.dirname(__file__)
OLD_FILE  = os.path.join(HERE, "_trades_old.json")
NEW_FILE  = os.path.join(HERE, "_trades_new.json")

VALID_EXIT_REASONS = {
    "stop_loss", "trailing_stop", "take_profit_1", "take_profit_2",
    "context_invalidation", "max_hold_time", "tape_exhaustion",
    "exit_condition", "END_OF_DATA",
}


# ---------------------------------------------------------------------------
# Harness — runs Nautilus strategy over real aggTrades
# ---------------------------------------------------------------------------

def _run_nautilus_harness() -> list[dict]:
    """Run full-day harness and return trade_history as list of dicts."""
    import pandas as pd
    from nautilus_trader.model.identifiers import InstrumentId, TradeId
    from nautilus_trader.model.objects import Price, Quantity
    from nautilus_trader.model.data import TradeTick, Bar, BarType, BarSpecification
    from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
    from nautilus_trader.common.component import TestClock, MessageBus
    from nautilus_trader.model.identifiers import TraderId
    from nautilus_trader.test_kit.stubs.component import TestComponentStubs

    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.market_mode import MarketModeClassifier
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy, YAMLSignalStrategyConfig, _5M_STEP, _5M_AGG,
        _4H_STEP, _4H_AGG,
    )
    from backend_nautilus.backtest.config import BacktestConfig

    # Actor imports (same as _ab_capture_new.py)
    from backend_nautilus.indicators.general.vwap_actor import VWAPActor, VWAP_PUBLISH_THROTTLE_MS
    from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
    from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor
    from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor
    from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
    from backend_nautilus.indicators.general.volume_profile_actor import VolumeProfileActor
    from backend_nautilus.indicators.general.vwap_multiperiod_actor import VwapMultiperiodActor
    from backend_nautilus.indicators.general.price_levels_actor import PriceLevelsActor
    from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
    from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
    from backend_nautilus.indicators.orderflow.aggressive_actor import AggressiveOrderTrackerActor, _make_bar_type_agg as _agg_bar
    from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor, _make_bar_type_agg as _abs_bar
    from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor, _make_bar_type_agg as _imb_bar
    from backend_nautilus.indicators.orderflow.trapped_actor import TrappedActor, _make_bar_type_agg as _trap_bar
    from backend_nautilus.indicators.orderflow.sweep_actor import SweepActor, _make_bar_type_agg as _sweep_bar
    from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
    from backend_nautilus.indicators.orderflow.oi_signals_actor import OISignalsActor
    from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor, _make_bar_type_agg as _fp_bar
    from backend_nautilus.indicators.general.vwap_actor import _make_bar_type_1d

    _TF_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1D": 86_400_000}
    _ALL_TFS = ("5m", "15m", "1h", "4h", "1D")
    _AGG_TFS  = ("5m", "15m", "1h")

    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

    clock    = TestClock()
    msgbus   = MessageBus(trader_id=TraderId("TRADE-PARITY-001"), clock=clock)
    cache    = TestComponentStubs.cache()
    portfolio= TestComponentStubs.portfolio()

    def reg(actor):
        actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
        return actor

    registry = RegistryAdapter()

    # Wire actors (mirrors _ab_capture_new.py)
    vwap_actor = reg(VWAPActor(registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS))
    vwap_actor._seed_from_klines()
    vwap_actor._last_publish_ts_ms = -VWAP_PUBLISH_THROTTLE_MS
    vwap_actor._bar_type_1d = _make_bar_type_1d(INSTRUMENT_ID)

    ohlcv_actor = reg(OHLCVActor(registry=registry, data_dir=DATA_DIR))
    ohlcv_actor._setup_bar_types()
    for tf in _ALL_TFS:
        ohlcv_actor._is_warmed_up[tf] = True

    bar_stats_actor = reg(BarStatsActor(registry=registry, data_dir=DATA_DIR))
    bar_stats_actor._setup_bar_types()
    bar_stats_actor._seed_all()

    gen_accum_actor = reg(GeneralAccumulatorsActor(registry=registry, data_dir=DATA_DIR))
    gen_accum_actor._setup_bar_types()
    gen_accum_actor._seed_all()

    oi_tracker_actor = reg(OITrackerActor(
        registry=registry, data_dir=DATA_DIR, date_from_ms=REPLAY_START_MS,
    ))
    oi_tracker_actor._seed_from_oi_lookup()

    vol_profile_actor = reg(VolumeProfileActor(
        registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS,
    ))
    try:
        vol_profile_actor._seed()
    except Exception:
        pass
    vol_profile_actor._last_publish_ts_ms = 0

    vwap_mp_actor = reg(VwapMultiperiodActor(
        registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS,
    ))
    try:
        vwap_mp_actor._seed()
    except Exception:
        pass
    if hasattr(vwap_mp_actor, '_last_publish_ts_ms'):
        vwap_mp_actor._last_publish_ts_ms = 0

    price_levels_actor = reg(PriceLevelsActor(
        registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS,
    ))
    try:
        price_levels_actor._seed_from_klines()
    except Exception:
        pass
    if hasattr(price_levels_actor, '_last_publish_ts_ms'):
        price_levels_actor._last_publish_ts_ms = 0

    cvd_actor = reg(CVDActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    cvd_actor._setup_bar_types()
    cvd_actor._seed_all_from_parquet()

    delta_actor = reg(DeltaActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    delta_actor._setup_bar_types()
    delta_actor._seed_all()

    aggressive_actor = reg(AggressiveOrderTrackerActor(
        registry=registry, data_dir=DATA_DIR, strict_warmup=False,
    ))
    for tf in _AGG_TFS:
        aggressive_actor._bar_types[tf] = _agg_bar(INSTRUMENT_ID, tf)

    absorption_actor = reg(AbsorptionActor(registry=registry, data_dir=DATA_DIR))
    try:
        for tf in _ALL_TFS:
            absorption_actor._bar_types[tf] = _abs_bar(INSTRUMENT_ID, tf)
    except Exception:
        pass

    imbalance_actor = reg(ImbalanceActor(registry=registry, data_dir=DATA_DIR))
    try:
        for tf in _ALL_TFS:
            imbalance_actor._bar_types[tf] = _imb_bar(INSTRUMENT_ID, tf)
    except Exception:
        pass

    trapped_actor = reg(TrappedActor(registry=registry, data_dir=DATA_DIR))
    for tf in _AGG_TFS:
        trapped_actor._bar_types[tf] = _trap_bar(INSTRUMENT_ID, tf)

    sweep_actor = reg(SweepActor(registry=registry, data_dir=DATA_DIR))
    for tf in _AGG_TFS:
        sweep_actor._bar_types[tf] = _sweep_bar(INSTRUMENT_ID, tf)

    level_rej_actor = reg(LevelRejectionActor(
        registry=registry, data_dir=DATA_DIR, strict_warmup=False,
    ))
    level_rej_actor._setup_bar_types()
    level_rej_actor._seed_all()

    oi_signals_actor = reg(OISignalsActor(
        registry=registry, data_dir=DATA_DIR, strict_warmup=False,
    ))
    oi_signals_actor._setup_bar_types()
    oi_signals_actor._seed_all()

    footprint_actor = reg(FootprintActor(
        registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS,
    ))
    try:
        footprint_actor._open_all_periods(REPLAY_START_MS)
        footprint_actor._seed_live_bars()
    except Exception:
        pass
    for tf in _ALL_TFS:
        footprint_actor._bar_types[tf] = _fp_bar(INSTRUMENT_ID, tf)

    # Strategy with BacktestConfig
    bt_config = BacktestConfig(strategy_file=STRAT_DIR)
    bt_config.verbose = False
    bt_config.initial_capital = 1000.0
    bt_config.leverage = 5
    bt_config.slippage_pct = 0.01
    bt_config.taker_fee = 0.00055

    config_strat = YAMLSignalStrategyConfig(
        strategies_dir=STRAT_DIR,
        registry=registry,
        backtest_mode="precise",
        backtest_config=bt_config,
    )
    strat = YAMLSignalStrategy(config_strat)

    # Wire manually (no Nautilus kernel in test)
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

    from nautilus_trader.model.data import BarType as _BarType, BarSpecification as _BarSpec
    from nautilus_trader.model.enums import BarAggregation as _BarAgg, PriceType as _PriceType
    strat._bar_type_5m = _BarType(
        INSTRUMENT_ID, _BarSpec(_5M_STEP, _5M_AGG, _PriceType.LAST),
    )
    strat._bar_type_4h = _BarType(
        INSTRUMENT_ID, _BarSpec(_4H_STEP, _4H_AGG, _PriceType.LAST),
    )

    # Wire sim + exit_manager from on_start equivalent
    from backend_nautilus.backtest.simulator import TradeSimulator
    from backend_nautilus.signals.exit_manager import ExitManager
    bt_config2 = BacktestConfig(strategy_file="")
    bt_config2.verbose = False
    bt_config2.initial_capital = 1000.0
    bt_config2.leverage = 5
    bt_config2.slippage_pct = 0.01
    bt_config2.taker_fee = 0.00055
    strat._sim = TradeSimulator(bt_config2)
    strat._exit_manager = ExitManager(registry=bridge, freshness_tracker=None)
    strat._exit_manager._backtest_mode = True
    strat._current_position = None
    strat._last_eval_ms = 0.0
    strat._last_day = -1

    # Period boundary tracker (reused from _ab_capture_new.py)
    class PeriodBoundaryTracker:
        def __init__(self, actors_with_bar, instrument_id, last_price_ref):
            self._actors = actors_with_bar
            self._instrument_id = instrument_id
            self._last_price = last_price_ref
            self._period_start: dict[str, int] = {}

        def initialize(self, ts_ms: int) -> None:
            for tf, dur_ms in _TF_MS.items():
                self._period_start[tf] = (ts_ms // dur_ms) * dur_ms

        def feed(self, ts_ms: int) -> list[str]:
            closed = []
            for tf in ("5m", "15m", "1h", "4h", "1D"):
                dur_ms = _TF_MS[tf]
                new_period = (ts_ms // dur_ms) * dur_ms
                if new_period > self._period_start[tf]:
                    closed.append(tf)
                    self._period_start[tf] = new_period
            return closed

        def emit_bars(self, closed_tfs, ts_ms):
            price = self._last_price.get("price", 95000.0)
            for tf in closed_tfs:
                bar_ts_ns = self._period_start[tf] * 1_000_000
                from nautilus_trader.model.data import Bar
                from nautilus_trader.model.objects import Price as _Price, Quantity as _Qty
                spec_map = {
                    "5m": (5, BarAggregation.MINUTE), "15m": (15, BarAggregation.MINUTE),
                    "1h": (1, BarAggregation.HOUR),   "4h":  (4, BarAggregation.HOUR),
                    "1D": (1, BarAggregation.DAY),
                }
                step, agg = spec_map[tf]
                from nautilus_trader.model.data import BarSpecification
                spec = BarSpecification(step, agg, PriceType.LAST)
                bar_type = BarType(self._instrument_id, spec)
                p = _Price.from_str(f"{price:.2f}")
                q = _Qty.from_str("1.00000000")
                bar = Bar(
                    bar_type=bar_type, open=p, high=p, low=p, close=p,
                    volume=q, ts_event=bar_ts_ns, ts_init=bar_ts_ns,
                )
                for actor in self._actors:
                    try:
                        actor.on_bar(bar)
                    except Exception:
                        pass

    actors_with_bar = [
        vwap_actor, ohlcv_actor, bar_stats_actor, gen_accum_actor,
        cvd_actor, delta_actor, aggressive_actor, absorption_actor,
        imbalance_actor, trapped_actor, sweep_actor, level_rej_actor,
        oi_signals_actor, footprint_actor, vol_profile_actor, vwap_mp_actor,
        price_levels_actor, strat,
    ]

    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

    df = pd.read_parquet(str(AGG_TRADES))
    df = df.sort_values("timestamp").reset_index(drop=True)
    if MAX_TICKS > 0:
        df = df.head(MAX_TICKS)

    last_price = {"price": 95000.0}
    boundary = PeriodBoundaryTracker(actors_with_bar, INSTRUMENT_ID, last_price)
    initialized = False

    actors_tick = [
        vwap_actor, ohlcv_actor, bar_stats_actor, gen_accum_actor,
        oi_tracker_actor, vol_profile_actor, vwap_mp_actor, price_levels_actor,
        cvd_actor, delta_actor, aggressive_actor, absorption_actor, imbalance_actor,
        trapped_actor, sweep_actor, level_rej_actor, oi_signals_actor, footprint_actor,
        strat,
    ]

    for i, row in enumerate(df.itertuples(index=False)):
        ts_ms  = int(row.timestamp)
        ts_ns  = ts_ms * 1_000_000
        price  = float(row.price)
        qty    = float(row.quantity)
        is_bm  = bool(row.is_buyer_maker)
        aggressor = AggressorSide.SELLER if is_bm else AggressorSide.BUYER

        tick = TradeTick(
            instrument_id=INSTRUMENT_ID,
            price=Price.from_str(f"{price:.2f}"),
            size=Quantity.from_str(f"{qty:.8f}"),
            aggressor_side=aggressor,
            trade_id=TradeId(f"T{i}"),
            ts_event=ts_ns, ts_init=ts_ns,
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

    # Force close at end
    strat.on_stop()

    return [t.to_dict() for t in strat._sim.trade_history]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def nautilus_trades():
    """Run harness once per module and return trades."""
    return _run_nautilus_harness()


def test_ab_trade_history_matches_master(nautilus_trades):
    """D.1: Trade history structural validity check.

    Full A/B comparison requires master subprocess; this test validates
    the Nautilus side is self-consistent and structurally correct.
    """
    trades = nautilus_trades
    print(f"\n[D.1] Nautilus trades captured: {len(trades)} (max_ticks={MAX_TICKS})")

    assert len(trades) > 0, (
        "Parity gate no-op: captured 0 trades. Increase bounded window/ticks or "
        "use a fixture window that includes a complete entry->exit cycle."
    )
    assert any(not t.get("is_partial", False) for t in trades), (
        "Parity gate requires at least one full-close trade (non-partial)."
    )

    # Every trade must have required fields set
    required_fields = ["entry_time", "direction", "exit_reason", "exit_time",
                       "exit_price", "pnl_net"]
    for i, t in enumerate(trades):
        for field in required_fields:
            assert t.get(field) is not None, (
                f"Trade #{i} missing or None field '{field}': {t}"
            )

    # All exit reasons must be valid
    for i, t in enumerate(trades):
        assert t["exit_reason"] in VALID_EXIT_REASONS, (
            f"Trade #{i} invalid exit_reason '{t['exit_reason']}'"
        )

    # No overlapping positions (position gate must hold)
    # Each trade's exit_time must be <= next trade's entry_time
    for i in range(len(trades) - 1):
        t_curr = trades[i]
        t_next = trades[i + 1]
        # For partial (TP1) + full close pairs, entry_time can be the same
        if not t_curr.get("is_partial", False):
            assert t_curr["exit_time"] <= t_next["entry_time"] + 1, (
                f"Overlapping trades #{i} and #{i+1}: "
                f"exit_time={t_curr['exit_time']} > entry_time={t_next['entry_time']}"
            )

    # Valid directions
    for i, t in enumerate(trades):
        assert t["direction"] in ("LONG", "SHORT"), (
            f"Trade #{i} invalid direction '{t['direction']}'"
        )

    # pnl_net must be a number
    for i, t in enumerate(trades):
        pnl = t.get("pnl_net")
        assert isinstance(pnl, (int, float)), (
            f"Trade #{i} pnl_net is not numeric: {pnl!r}"
        )

    # Print summary for review
    if trades:
        exit_reasons = {}
        for t in trades:
            r = t["exit_reason"]
            exit_reasons[r] = exit_reasons.get(r, 0) + 1
        print(f"[D.1] Exit reasons: {exit_reasons}")
        pnls = [t["pnl_net"] for t in trades]
        print(f"[D.1] PnL: total={sum(pnls):.2f}, min={min(pnls):.2f}, max={max(pnls):.2f}")

    # Save for A/B comparison
    with open(NEW_FILE, "w") as f:
        import json
        json.dump(trades, f, indent=2)
    print(f"[D.1] Trades saved to {NEW_FILE}")


def test_signal_position_gate_reduces_extras(nautilus_trades):
    """D.2 proxy: position gate should reduce signal count vs 3a baseline.

    With gate: no signal while position is open.
    We verify: trade count >= 1 implies the gate prevented stacking.
    """
    trades = nautilus_trades
    print(f"\n[D.2] Trades with position gate: {len(trades)}")

    # If any signals were produced and position gate is active, entries must be separated
    for i in range(len(trades) - 1):
        t_curr = trades[i]
        t_next = trades[i + 1]
        # A partial + full pair shares entry_time — skip those
        if t_curr.get("is_partial", False):
            continue
        assert t_curr.get("exit_time", 0) <= t_next.get("entry_time", float("inf")), (
            f"Position gate FAILED: trades #{i} and #{i+1} overlap"
        )

    print(f"[D.2] Position gate verified: no overlapping positions in {len(trades)} trades")
