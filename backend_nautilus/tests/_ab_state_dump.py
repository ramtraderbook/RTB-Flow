"""State dump at t+300s and t+600s — Fase 3a extra-signals investigation.

Captures for both OLD and NEW, at exactly eval n=1 (t+300s) and n=2 (t+600s):
  - vwap_session value (float)
  - vwap_session_tap (bool in registry)
  - vwap._tap._last_tap_time (internal state)
  - vwap._last_ts_s (sim clock)
  - ctx_valid, market_mode
  - signal emitted? (True/False)
  - cooldown state

Run with nautilus venv from RTB-Flow-nautilus root:
    .venv-nautilus/Scripts/python.exe backend_nautilus/tests/_ab_state_dump.py
"""
from __future__ import annotations

import json
import sys


def _refuse_legacy_engine() -> None:
    """LB-05: refuse through the shared contract in backend/backtest/retirement.py."""
    try:
        from backend.backtest.retirement import emit_cli_refusal

        rc = emit_cli_refusal()
    except Exception:
        payload = {
            "success": False,
            "status": "retired",
            "code": "legacy_backtest_retired",
            "message": (
                "La ejecución de backtests del motor legacy está RETIRADA. "
                "Usa el motor Nautilus (canónico): scripts/run_backtest_nautilus.py."
            ),
            "replacement": "scripts/run_backtest_nautilus.py",
        }
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
        rc = 2
    raise SystemExit(rc)


if __name__ == "__main__":
# Guard placed BEFORE the module-level sys.path/os.chdir bootstrap below:
# those side effects point at a foreign MASTER_ROOT and would fail (or move
# the process' cwd) before a bottom-of-file guard could run.
    _refuse_legacy_engine()


import logging
import os
import subprocess
from pathlib import Path

logging.basicConfig(level=logging.WARNING)
logging.getLogger("backend_nautilus").setLevel(logging.CRITICAL)
logging.getLogger("signals").setLevel(logging.CRITICAL)

NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
MASTER_ROOT   = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
sys.path.insert(0, NAUTILUS_ROOT)
os.chdir(NAUTILUS_ROOT)

DAY             = "2026-03-10"
STRAT_NAME      = "05152026_diagnostic_vwap_tap_fidelity"
STRAT_DIR       = os.path.join(MASTER_ROOT, "backend/signals/strategies")
DATA_DIR        = Path(MASTER_ROOT) / "data"
AGG_TRADES      = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"
OUT_NEW         = os.path.join(os.path.dirname(__file__), "_dump_new.json")
OUT_OLD_SCRIPT  = os.path.join(os.path.dirname(__file__), "_dump_old_runner.py")
OUT_OLD         = os.path.join(os.path.dirname(__file__), "_dump_old.json")

# 2026-03-10 00:00:00 UTC in ms
REPLAY_START_MS = 1_773_100_800_000
# Capture up to 4h to cover t~18:35 too
FOUR_HOURS_MS   = 4 * 3_600_000
# Number of eval cycles to capture (first 5 is enough for t+300s and t+600s)
MAX_CAPTURES    = 5

_TF_MS = {
    "5m":  300_000, "15m": 900_000, "1h":  3_600_000,
    "4h":  14_400_000, "1D":  86_400_000,
}
_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")


# ---------------------------------------------------------------------------
# OLD runner (via subprocess into master venv)
# ---------------------------------------------------------------------------

OLD_RUNNER = r"""
from __future__ import annotations
import asyncio, json, logging, os, sys
logging.basicConfig(level=logging.WARNING)
MASTER_ROOT = {master_root!r}
sys.path.insert(0, MASTER_ROOT)
os.chdir(MASTER_ROOT)

DAY        = {day!r}
STRAT_NAME = {strat_name!r}
STRAT_DIR  = os.path.join(MASTER_ROOT, "backend/signals/strategies")
DATA_DIR   = os.path.join(MASTER_ROOT, "data")
OUT_FILE   = {out_old!r}
REPLAY_START_MS = {replay_start_ms}
MAX_CAPTURES = {max_captures}

captures = []

async def main():
    from backend.backtest.config import BacktestConfig
    from backend.backtest.replay import BacktestReplay
    from backend.signals.engine import SignalEngine

    _orig_evaluate = SignalEngine.evaluate
    eval_count = [0]

    async def _instrumented_evaluate(self, timestamp_ms=None):
        now_ms = timestamp_ms
        result = await _orig_evaluate(self, timestamp_ms)

        if now_ms is None:
            return result
        if eval_count[0] >= MAX_CAPTURES:
            return result

        eval_count[0] += 1

        # Read from registry
        reg = self.registry
        vwap_sess    = reg.get("general", "vwap_session")
        vwap_tap     = reg.get("general", "vwap_session_tap")
        ohlcv_close  = reg.get("general", "ohlcv_close")
        ohlcv_4h     = reg.get("general", "ohlcv_4h_close")
        ctx_valid    = self._context.is_valid(now_ms) and not self._context.is_stale(now_ms)
        mmode        = str(getattr(self._context, "market_mode", None))

        # Resolve price
        price_resolved = None
        if ohlcv_close and isinstance(ohlcv_close, (int, float)) and ohlcv_close > 0:
            price_resolved = float(ohlcv_close)
        elif ohlcv_4h and isinstance(ohlcv_4h, (int, float)) and ohlcv_4h > 0:
            price_resolved = float(ohlcv_4h)

        # VWAP calculator internals (via module)
        vwap_calc = None
        last_ts_s = None
        last_tap_time = None
        try:
            for module_name in ("general", "_general"):
                m = getattr(self, module_name, None)
                if m is None:
                    try:
                        m = reg._modules.get(module_name)
                    except Exception:
                        pass
                if m is not None:
                    break
            # Try to find vwap via module attributes
            for attr in ("_vwap_multi", "_vwap", "vwap_multi", "vwap"):
                obj = getattr(m, attr, None) if m else None
                if obj is not None:
                    vwap_calc = obj
                    break
            if vwap_calc is not None:
                last_ts_s = getattr(vwap_calc, "_last_ts_s", None)
                tap = getattr(vwap_calc, "_tap", None)
                if tap is not None:
                    last_tap_time = dict(tap._last_tap_time)
        except Exception as e:
            pass

        # Was a signal emitted THIS evaluation? Check last signal time
        strat_key = STRAT_NAME
        last_sig_ms = self._last_signal_time.get(strat_key, 0)
        signal_emitted = (last_sig_ms == now_ms)

        entry = {{
            "eval_n":          eval_count[0] - 1,
            "system":          "OLD",
            "now_ms":          int(now_ms),
            "t_offset_s":      (now_ms - REPLAY_START_MS) / 1000.0,
            "vwap_session":    vwap_sess,
            "vwap_session_tap": vwap_tap,
            "ohlcv_close":     ohlcv_close,
            "ohlcv_4h_close":  ohlcv_4h,
            "price_resolved":  price_resolved,
            "ctx_valid":       ctx_valid,
            "market_mode":     mmode,
            "price_gate":      price_resolved is not None and price_resolved > 0,
            "signal_emitted":  signal_emitted,
            "last_sig_ms":     int(last_sig_ms),
            "vwap_last_ts_s":  last_ts_s,
            "vwap_last_tap_time": last_tap_time,
            "cooldown_elapsed_ms": int(now_ms - last_sig_ms) if last_sig_ms > 0 else None,
        }}
        captures.append(entry)

        print(f"  [OLD] eval={{entry['eval_n']}} t+{{entry['t_offset_s']:.1f}}s "
              f"vwap={{entry['vwap_session']}} tap={{entry['vwap_session_tap']}} "
              f"sig={{entry['signal_emitted']}} ctx={{entry['ctx_valid']}} mode={{entry['market_mode']}}", flush=True)

        return result

    SignalEngine.evaluate = _instrumented_evaluate

    config = BacktestConfig(
        strategy_file=os.path.join(STRAT_DIR, STRAT_NAME + ".yaml"),
        strategy_name=STRAT_NAME,
        date_from=DAY, date_to=DAY,
        mode="precise", data_dir=DATA_DIR,
        initial_capital=500.0, verbose=False,
        save_trades=False, save_equity_curve=False,
    )
    replay = BacktestReplay()
    try:
        await replay.run(config, STRAT_DIR)
    except Exception as exc:
        import traceback; traceback.print_exc()

    SignalEngine.evaluate = _orig_evaluate

    with open(OUT_FILE, "w") as f:
        json.dump(captures, f, indent=2)
    print(f"[OLD] Written {{len(captures)}} captures -> {{OUT_FILE}}", flush=True)

asyncio.run(main())
""".format(
    master_root=MASTER_ROOT,
    day=DAY,
    strat_name=STRAT_NAME,
    out_old=OUT_OLD,
    replay_start_ms=REPLAY_START_MS,
    max_captures=MAX_CAPTURES,
)

if __name__ == "__main__":  # unreachable when executed: refusal above exits first
    with open(OUT_OLD_SCRIPT, "w") as f:
        f.write(OLD_RUNNER)


def run_old() -> list[dict]:
    CANDIDATES = [
        "C:/Python314/python.exe",
        os.path.join(MASTER_ROOT, ".venv/Scripts/python.exe"),
    ]
    master_python = sys.executable
    for c in CANDIDATES:
        if os.path.exists(c):
            master_python = c
            break

    print(f"[DUMP] Running OLD with {master_python} ...", flush=True)
    result = subprocess.run(
        [master_python, OUT_OLD_SCRIPT],
        cwd=MASTER_ROOT,
        capture_output=True,
        text=True,
        timeout=600,
    )
    print(result.stdout, flush=True)
    if result.returncode != 0:
        print(f"[OLD STDERR]:\n{result.stderr[:3000]}", flush=True)
    if os.path.exists(OUT_OLD):
        with open(OUT_OLD) as f:
            return json.load(f)
    return []


# ---------------------------------------------------------------------------
# NEW runner (inline)
# ---------------------------------------------------------------------------

def run_new() -> list[dict]:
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
        YAMLSignalStrategy, YAMLSignalStrategyConfig, _EVAL_THROTTLE_MS,
        _5M_STEP, _5M_AGG, _4H_STEP, _4H_AGG,
    )
    from backend_nautilus.indicators.general.vwap_actor import VWAPActor, VWAP_PUBLISH_THROTTLE_MS, _make_bar_type_1d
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

    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("DUMP-NEW-001"), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()

    def reg_actor(actor):
        actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
        return actor

    registry = RegistryAdapter()

    print("[NEW] Setting up actors...", flush=True)
    vwap_actor = reg_actor(VWAPActor(registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS))
    vwap_actor._seed_from_klines()
    vwap_actor._last_publish_ts_ms = -VWAP_PUBLISH_THROTTLE_MS
    vwap_actor._bar_type_1d = _make_bar_type_1d(INSTRUMENT_ID)

    ohlcv_actor = reg_actor(OHLCVActor(registry=registry, data_dir=DATA_DIR))
    ohlcv_actor._setup_bar_types()
    for tf in _ALL_TFS:
        ohlcv_actor._is_warmed_up[tf] = True

    bar_stats_actor = reg_actor(BarStatsActor(registry=registry, data_dir=DATA_DIR))
    bar_stats_actor._setup_bar_types()
    bar_stats_actor._seed_all()

    gen_accum_actor = reg_actor(GeneralAccumulatorsActor(registry=registry, data_dir=DATA_DIR))
    gen_accum_actor._setup_bar_types()
    gen_accum_actor._seed_all()

    oi_tracker_actor = reg_actor(OITrackerActor(registry=registry, data_dir=DATA_DIR, date_from_ms=REPLAY_START_MS))
    oi_tracker_actor._seed_from_oi_lookup()

    vol_profile_actor = reg_actor(VolumeProfileActor(registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS))
    try:
        vol_profile_actor._seed()
    except Exception:
        pass
    vol_profile_actor._last_publish_ts_ms = 0

    vwap_mp_actor = reg_actor(VwapMultiperiodActor(registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS))
    try:
        vwap_mp_actor._seed()
    except Exception:
        pass
    if hasattr(vwap_mp_actor, '_last_publish_ts_ms'):
        vwap_mp_actor._last_publish_ts_ms = 0

    price_levels_actor = reg_actor(PriceLevelsActor(registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS))
    try:
        price_levels_actor._seed_from_klines()
    except Exception:
        pass

    cvd_actor = reg_actor(CVDActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    cvd_actor._setup_bar_types()
    cvd_actor._seed_all_from_parquet()

    delta_actor = reg_actor(DeltaActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    delta_actor._setup_bar_types()
    delta_actor._seed_all()

    aggressive_actor = reg_actor(AggressiveOrderTrackerActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    for tf in ("5m", "15m", "1h"):
        aggressive_actor._bar_types[tf] = _agg_bar(INSTRUMENT_ID, tf)

    absorption_actor = reg_actor(AbsorptionActor(registry=registry, data_dir=DATA_DIR))
    for tf in _ALL_TFS:
        try:
            absorption_actor._bar_types[tf] = _abs_bar(INSTRUMENT_ID, tf)
        except Exception:
            pass

    imbalance_actor = reg_actor(ImbalanceActor(registry=registry, data_dir=DATA_DIR))
    for tf in _ALL_TFS:
        try:
            imbalance_actor._bar_types[tf] = _imb_bar(INSTRUMENT_ID, tf)
        except Exception:
            pass

    trapped_actor = reg_actor(TrappedActor(registry=registry, data_dir=DATA_DIR))
    for tf in ("5m", "15m", "1h"):
        trapped_actor._bar_types[tf] = _trap_bar(INSTRUMENT_ID, tf)

    sweep_actor = reg_actor(SweepActor(registry=registry, data_dir=DATA_DIR))
    for tf in ("5m", "15m", "1h"):
        sweep_actor._bar_types[tf] = _sweep_bar(INSTRUMENT_ID, tf)

    level_rej_actor = reg_actor(LevelRejectionActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    level_rej_actor._setup_bar_types()
    level_rej_actor._seed_all()

    oi_signals_actor = reg_actor(OISignalsActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    oi_signals_actor._setup_bar_types()
    oi_signals_actor._seed_all()

    footprint_actor = reg_actor(FootprintActor(registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS))
    try:
        footprint_actor._open_all_periods(REPLAY_START_MS)
        footprint_actor._seed_live_bars()
    except Exception:
        pass
    for tf in _ALL_TFS:
        footprint_actor._bar_types[tf] = _fp_bar(INSTRUMENT_ID, tf)

    # Wire strategy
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

    # Wire bar types for routing
    strat._bar_type_5m = BarType(INSTRUMENT_ID, BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST))
    strat._bar_type_4h = BarType(INSTRUMENT_ID, BarSpecification(_4H_STEP, _4H_AGG, PriceType.LAST))

    actors_with_bar = [
        vwap_actor, ohlcv_actor, bar_stats_actor, gen_accum_actor,
        cvd_actor, delta_actor, aggressive_actor, absorption_actor,
        imbalance_actor, trapped_actor, sweep_actor, level_rej_actor,
        oi_signals_actor, footprint_actor, vol_profile_actor, vwap_mp_actor,
        price_levels_actor, strat,
    ]

    def make_bar_obj(tf: str, ts_close_ns: int, price: float):
        step, agg = {"5m": (5, BarAggregation.MINUTE), "15m": (15, BarAggregation.MINUTE),
                     "1h": (1, BarAggregation.HOUR), "4h": (4, BarAggregation.HOUR),
                     "1D": (1, BarAggregation.DAY)}[tf]
        spec = BarSpecification(step, agg, PriceType.LAST)
        bar_type = BarType(INSTRUMENT_ID, spec)
        p = Price.from_str(f"{price:.2f}")
        q = Quantity.from_str("1.00000000")
        return Bar(bar_type=bar_type, open=p, high=p, low=p, close=p,
                   volume=q, ts_event=ts_close_ns, ts_init=ts_close_ns)

    period_start: dict[str, int] = {}

    print("[NEW] Loading aggTrades...", flush=True)
    df = pd.read_parquet(str(AGG_TRADES))
    df = df.sort_values("timestamp").reset_index(drop=True)
    print(f"[NEW] {len(df):,} trades loaded", flush=True)

    strat._last_eval_ms = 0.0
    strat._last_day = -1

    captures: list[dict] = []
    eval_count = 0
    initialized = False
    last_price = {"price": 95000.0}

    # Hook into _evaluate to capture state at each 5min bar evaluation
    _orig_evaluate = strat._evaluate
    def _instrumented_evaluate(now_ms: float):
        nonlocal eval_count
        if eval_count >= MAX_CAPTURES:
            return _orig_evaluate(now_ms)

        # Capture state BEFORE original evaluate
        vwap_sess   = registry.get("vwap_session")
        vwap_tap    = registry.get("vwap_session_tap")
        ohlcv_close = registry.get("ohlcv_close")
        ohlcv_4h    = registry.get("ohlcv_4h_close")
        ctx_valid   = (strat._context.is_valid(now_ms) and
                       not strat._context.is_stale(now_ms))
        mmode       = str(getattr(strat._context, "market_mode", None))

        price_resolved = None
        if ohlcv_close and isinstance(ohlcv_close, (int, float)) and ohlcv_close > 0:
            price_resolved = float(ohlcv_close)
        elif ohlcv_4h and isinstance(ohlcv_4h, (int, float)) and ohlcv_4h > 0:
            price_resolved = float(ohlcv_4h)

        # VWAP internals
        vwap_last_ts_s = getattr(vwap_actor._calc, "_last_ts_s", None)
        vwap_last_tap_time = dict(vwap_actor._calc._tap._last_tap_time)

        # Signals before this eval
        sigs_before = len(strat.signals)

        # Cooldown state
        last_sig_ms = strat._last_signal_time.get(STRAT_NAME, 0)

        # Run original evaluate
        _orig_evaluate(now_ms)

        # Signals after
        sigs_after = len(strat.signals)
        signal_emitted = sigs_after > sigs_before

        entry = {
            "eval_n":          eval_count,
            "system":          "NEW",
            "now_ms":          int(now_ms),
            "t_offset_s":      (now_ms - REPLAY_START_MS) / 1000.0,
            "vwap_session":    vwap_sess,
            "vwap_session_tap": vwap_tap,
            "ohlcv_close":     ohlcv_close,
            "ohlcv_4h_close":  ohlcv_4h,
            "price_resolved":  price_resolved,
            "ctx_valid":       ctx_valid,
            "market_mode":     mmode,
            "price_gate":      price_resolved is not None and price_resolved > 0,
            "signal_emitted":  signal_emitted,
            "last_sig_ms_before": int(last_sig_ms),
            "vwap_last_ts_s":  vwap_last_ts_s,
            "vwap_last_tap_time": vwap_last_tap_time,
            "cooldown_elapsed_ms": int(now_ms - last_sig_ms) if last_sig_ms > 0 else None,
        }
        captures.append(entry)

        print(f"  [NEW] eval={entry['eval_n']} t+{entry['t_offset_s']:.1f}s "
              f"vwap={entry['vwap_session']} tap={entry['vwap_session_tap']} "
              f"sig={entry['signal_emitted']} ctx={entry['ctx_valid']} mode={entry['market_mode']} "
              f"tap_times={vwap_last_tap_time} vwap_ts_s={vwap_last_ts_s:.2f}", flush=True)

        eval_count += 1

    strat._evaluate = _instrumented_evaluate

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
        last_price["price"] = price

        if not initialized:
            for tf, dur_ms in _TF_MS.items():
                period_start[tf] = (ts_ms // dur_ms) * dur_ms
            initialized = True

        # Check boundary BEFORE feeding actors
        for tf in _ALL_TFS:
            dur_ms = _TF_MS[tf]
            new_period = (ts_ms // dur_ms) * dur_ms
            if new_period > period_start[tf]:
                period_start[tf] = new_period
                bar_ts_ns = new_period * 1_000_000
                bar = make_bar_obj(tf, bar_ts_ns, last_price["price"])
                for actor in actors_with_bar:
                    try:
                        actor.on_bar(bar)
                    except Exception:
                        pass

        # Feed all actors
        vwap_actor.on_trade_tick(tick)
        ohlcv_actor.on_trade_tick(tick)
        bar_stats_actor.on_trade_tick(tick)
        gen_accum_actor.on_trade_tick(tick)
        oi_tracker_actor.on_trade_tick(tick)
        vol_profile_actor.on_trade_tick(tick)
        vwap_mp_actor.on_trade_tick(tick)
        price_levels_actor.on_trade_tick(tick)
        cvd_actor.on_trade_tick(tick)
        delta_actor.on_trade_tick(tick)
        aggressive_actor.on_trade_tick(tick)
        absorption_actor.on_trade_tick(tick)
        imbalance_actor.on_trade_tick(tick)
        trapped_actor.on_trade_tick(tick)
        sweep_actor.on_trade_tick(tick)
        level_rej_actor.on_trade_tick(tick)
        oi_signals_actor.on_trade_tick(tick)
        footprint_actor.on_trade_tick(tick)

        strat._maybe_daily_reset(float(ts_ms))

        if eval_count >= MAX_CAPTURES:
            break

    with open(OUT_NEW, "w") as f:
        json.dump(captures, f, indent=2)
    print(f"[NEW] Written {len(captures)} captures -> {OUT_NEW}", flush=True)
    return captures


# ---------------------------------------------------------------------------
# Diff and print
# ---------------------------------------------------------------------------

def print_diff(old_data: list[dict], new_data: list[dict]) -> None:
    print("\n" + "="*80)
    print("STATE DUMP COMPARISON — OLD vs NEW at each 5min eval")
    print("="*80)

    all_fields = [
        "now_ms", "t_offset_s", "vwap_session", "vwap_session_tap",
        "ohlcv_close", "ctx_valid", "market_mode", "price_gate",
        "signal_emitted", "last_sig_ms_before", "cooldown_elapsed_ms",
        "vwap_last_ts_s", "vwap_last_tap_time",
    ]

    for n in range(min(len(old_data), len(new_data), MAX_CAPTURES)):
        o = old_data[n]
        nw = new_data[n]
        print(f"\n--- eval_n={n} | OLD t+{o['t_offset_s']:.1f}s | NEW t+{nw['t_offset_s']:.1f}s ---")
        diffs = []
        for field in all_fields:
            ov = o.get(field)
            nv = nw.get(field)
            if ov != nv:
                diffs.append((field, ov, nv))
        if diffs:
            print(f"  DIVERGENCES ({len(diffs)}):")
            for field, ov, nv in diffs:
                print(f"    {field}: OLD={ov!r}  NEW={nv!r}")
        else:
            print("  (no divergence)")
        print(f"  OLD: vwap={o.get('vwap_session')} tap={o.get('vwap_session_tap')} sig={o.get('signal_emitted')} ctx={o.get('ctx_valid')}")
        print(f"  NEW: vwap={nw.get('vwap_session')} tap={nw.get('vwap_session_tap')} sig={nw.get('signal_emitted')} ctx={nw.get('ctx_valid')}")
        print(f"  OLD tap_times={o.get('vwap_last_tap_time')}  NEW tap_times={nw.get('vwap_last_tap_time')}")
        print(f"  OLD vwap_ts_s={o.get('vwap_last_ts_s')}  NEW vwap_ts_s={nw.get('vwap_last_ts_s')}")

    # First divergence in signal_emitted
    print("\n--- Signal emission divergence ---")
    for n in range(min(len(old_data), len(new_data))):
        o_sig = old_data[n].get("signal_emitted", False)
        n_sig = new_data[n].get("signal_emitted", False)
        if o_sig != n_sig:
            print(f"  eval_n={n}: OLD signal={o_sig}  NEW signal={n_sig}")
            print(f"    OLD: t+{old_data[n]['t_offset_s']:.1f}s tap={old_data[n].get('vwap_session_tap')} tap_times={old_data[n].get('vwap_last_tap_time')}")
            print(f"    NEW: t+{new_data[n]['t_offset_s']:.1f}s tap={new_data[n].get('vwap_session_tap')} tap_times={new_data[n].get('vwap_last_tap_time')}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("="*80)
    print("Fase 3a — State Dump: OLD vs NEW (t+300s, t+600s, ...)")
    print("="*80)

    old_data = run_old()
    print(f"\n[DUMP] OLD: {len(old_data)} captures")

    new_data = run_new()
    print(f"\n[DUMP] NEW: {len(new_data)} captures")

    print_diff(old_data, new_data)

    print(f"\n[DUMP] Files: {OUT_OLD} | {OUT_NEW}")
