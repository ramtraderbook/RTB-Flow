"""Instrumentation script — Fase 3a cadence divergence.

Runs OLD and NEW over the first 2 hours of 2026-03-10 and logs, for every
evaluation cycle, the exact state of the fields that gate signal emission:
  - now_ms
  - price (from _get_current_price)
  - ohlcv_close
  - ohlcv_4h_close
  - vwap_session
  - vwap_session_tap
  - context.is_valid
  - market_mode

OLD: monkeypatches master SignalEngine._evaluate to log.
     Run from RTB-Flow-v1.0 venv via subprocess.
NEW: instruments YAMLSignalStrategy._evaluate directly.

Both capture only the first 100 eval cycles (or 2h of sim-time).

Run with nautilus venv from RTB-Flow-nautilus:
    .venv-nautilus/Scripts/python.exe backend_nautilus/tests/_ab_instrument.py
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
OUT_NEW         = os.path.join(os.path.dirname(__file__), "_instr_new.json")
OUT_OLD_SCRIPT  = os.path.join(os.path.dirname(__file__), "_ab_instrument_old.py")
OUT_OLD         = os.path.join(os.path.dirname(__file__), "_instr_old.json")

# 2026-03-10 00:00:00 UTC in ms
REPLAY_START_MS = 1_773_100_800_000
TWO_HOURS_MS    = 2 * 3_600_000
MAX_EVALS       = 100

_TF_MS = {
    "5m":  300_000, "15m": 900_000, "1h":  3_600_000,
    "4h":  14_400_000, "1D":  86_400_000,
}
_ALL_TFS = ("5m", "15m", "1h", "4h", "1D")


# ---------------------------------------------------------------------------
# Step 1: Write and run OLD instrumentation via subprocess
# ---------------------------------------------------------------------------

OLD_SCRIPT = """
from __future__ import annotations
import asyncio, json, logging, os, sys
logging.basicConfig(level=logging.WARNING)
MASTER_ROOT = {master_root!r}
sys.path.insert(0, MASTER_ROOT)
os.chdir(MASTER_ROOT)

import time

DAY        = {day!r}
STRAT_NAME = {strat_name!r}
STRAT_DIR  = os.path.join(MASTER_ROOT, "backend/signals/strategies")
DATA_DIR   = os.path.join(MASTER_ROOT, "data")
OUT_FILE   = {out_old!r}
REPLAY_START_MS = {replay_start_ms}
TWO_HOURS_MS    = {two_hours_ms}
MAX_EVALS  = {max_evals}

log_entries = []

async def main():
    from backend.backtest.config import BacktestConfig
    from backend.backtest.replay import BacktestReplay
    from backend.signals.engine import SignalEngine

    _orig_evaluate = SignalEngine.evaluate
    eval_count = [0]

    async def _instrumented_evaluate(self, timestamp_ms=None):
        now_ms = timestamp_ms
        if now_ms is None or (now_ms - REPLAY_START_MS) > TWO_HOURS_MS:
            return await _orig_evaluate(self, timestamp_ms)
        if eval_count[0] >= MAX_EVALS:
            return await _orig_evaluate(self, timestamp_ms)

        # Capture state BEFORE calling evaluate
        price_close  = self.registry.get("general", "ohlcv_close")
        price_4h     = self.registry.get("general", "ohlcv_4h_close")
        vwap_sess    = self.registry.get("general", "vwap_session")
        vwap_tap     = self.registry.get("general", "vwap_session_tap")
        ctx_valid    = self._context.is_valid(now_ms) and not self._context.is_stale(now_ms)
        mmode        = getattr(self._context, "market_mode", None)

        # Compute price same as _get_current_price
        price = None
        if price_close and isinstance(price_close, (int, float)) and price_close > 0:
            price = float(price_close)
        elif price_4h and isinstance(price_4h, (int, float)) and price_4h > 0:
            price = float(price_4h)

        entry = {{
            "eval_n":        eval_count[0],
            "now_ms":        now_ms,
            "t_offset_s":   (now_ms - REPLAY_START_MS) / 1000.0,
            "ohlcv_close":  price_close,
            "ohlcv_4h_close": price_4h,
            "price_resolved": price,
            "vwap_session":  vwap_sess,
            "vwap_session_tap": vwap_tap,
            "ctx_valid":    ctx_valid,
            "market_mode":  str(mmode),
            "price_gate":   price is not None and price > 0,
        }}
        log_entries.append(entry)
        eval_count[0] += 1

        return await _orig_evaluate(self, timestamp_ms)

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

    print(f"[OLD] Captured {{len(log_entries)}} eval entries", flush=True)
    for e in log_entries[:5]:
        print(f"  n={{e['eval_n']}} t+{{e['t_offset_s']:.1f}}s price={{e['price_resolved']}} tap={{e['vwap_session_tap']}} ctx={{e['ctx_valid']}}", flush=True)

    with open(OUT_FILE, "w") as f:
        json.dump(log_entries, f, indent=2)
    print(f"[OLD] Written -> {{OUT_FILE}}", flush=True)

asyncio.run(main())
""".format(
    master_root=MASTER_ROOT,
    day=DAY,
    strat_name=STRAT_NAME,
    out_old=OUT_OLD,
    replay_start_ms=REPLAY_START_MS,
    two_hours_ms=TWO_HOURS_MS,
    max_evals=MAX_EVALS,
)

if __name__ == "__main__":  # unreachable when executed: refusal above exits first
    with open(OUT_OLD_SCRIPT, "w") as f:
        f.write(OLD_SCRIPT)
    print(f"[INSTR] OLD script written -> {OUT_OLD_SCRIPT}", flush=True)


# ---------------------------------------------------------------------------
# Step 2: Run OLD via master venv Python
# ---------------------------------------------------------------------------

def run_old() -> list[dict]:
    """Run OLD instrumentation via master venv."""
    # Python 3.14 system install has pydantic_settings + pyarrow + aiosqlite
    CANDIDATES = [
        "C:/Python314/python.exe",
        os.path.join(MASTER_ROOT, ".venv/Scripts/python.exe"),
    ]
    master_python = sys.executable
    for c in CANDIDATES:
        if os.path.exists(c):
            master_python = c
            break
    else:
        print(f"[INSTR] No suitable master python found, using: {master_python}", flush=True)

    print(f"[INSTR] Running OLD instrumentation ...", flush=True)
    result = subprocess.run(
        [master_python, OUT_OLD_SCRIPT],
        cwd=MASTER_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    print(result.stdout, flush=True)
    if result.returncode != 0:
        print(f"[OLD STDERR]:\n{result.stderr}", flush=True)
    if os.path.exists(OUT_OLD):
        with open(OUT_OLD) as f:
            return json.load(f)
    return []


# ---------------------------------------------------------------------------
# Step 3: Run NEW instrumentation inline
# ---------------------------------------------------------------------------

def run_new() -> list[dict]:
    """Run NEW system instrumentation."""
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
    msgbus = MessageBus(trader_id=TraderId("AB-INSTR-001"), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()

    def reg(actor):
        actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
        return actor

    registry = RegistryAdapter()

    # Setup all 19 actors (same as _ab_capture_new.py)
    print("[NEW] Setting up actors...", flush=True)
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

    oi_tracker_actor = reg(OITrackerActor(registry=registry, data_dir=DATA_DIR, date_from_ms=REPLAY_START_MS))
    oi_tracker_actor._seed_from_oi_lookup()

    vol_profile_actor = reg(VolumeProfileActor(registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS))
    try:
        vol_profile_actor._seed()
    except Exception:
        pass
    vol_profile_actor._last_publish_ts_ms = 0

    vwap_mp_actor = reg(VwapMultiperiodActor(registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS))
    try:
        vwap_mp_actor._seed()
    except Exception:
        pass
    if hasattr(vwap_mp_actor, '_last_publish_ts_ms'):
        vwap_mp_actor._last_publish_ts_ms = 0

    price_levels_actor = reg(PriceLevelsActor(registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS))
    try:
        price_levels_actor._seed_from_klines()
    except Exception:
        pass

    cvd_actor = reg(CVDActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    cvd_actor._setup_bar_types()
    cvd_actor._seed_all_from_parquet()

    delta_actor = reg(DeltaActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    delta_actor._setup_bar_types()
    delta_actor._seed_all()

    aggressive_actor = reg(AggressiveOrderTrackerActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    for tf in ("5m", "15m", "1h"):
        aggressive_actor._bar_types[tf] = _agg_bar(INSTRUMENT_ID, tf)

    absorption_actor = reg(AbsorptionActor(registry=registry, data_dir=DATA_DIR))
    for tf in _ALL_TFS:
        try:
            absorption_actor._bar_types[tf] = _abs_bar(INSTRUMENT_ID, tf)
        except Exception:
            pass

    imbalance_actor = reg(ImbalanceActor(registry=registry, data_dir=DATA_DIR))
    for tf in _ALL_TFS:
        try:
            imbalance_actor._bar_types[tf] = _imb_bar(INSTRUMENT_ID, tf)
        except Exception:
            pass

    trapped_actor = reg(TrappedActor(registry=registry, data_dir=DATA_DIR))
    for tf in ("5m", "15m", "1h"):
        trapped_actor._bar_types[tf] = _trap_bar(INSTRUMENT_ID, tf)

    sweep_actor = reg(SweepActor(registry=registry, data_dir=DATA_DIR))
    for tf in ("5m", "15m", "1h"):
        sweep_actor._bar_types[tf] = _sweep_bar(INSTRUMENT_ID, tf)

    level_rej_actor = reg(LevelRejectionActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    level_rej_actor._setup_bar_types()
    level_rej_actor._seed_all()

    oi_signals_actor = reg(OISignalsActor(registry=registry, data_dir=DATA_DIR, strict_warmup=False))
    oi_signals_actor._setup_bar_types()
    oi_signals_actor._seed_all()

    footprint_actor = reg(FootprintActor(registry=registry, data_dir=DATA_DIR, replay_start_ms=REPLAY_START_MS))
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

    actors_with_bar = [
        vwap_actor, ohlcv_actor, bar_stats_actor, gen_accum_actor,
        cvd_actor, delta_actor, aggressive_actor, absorption_actor,
        imbalance_actor, trapped_actor, sweep_actor, level_rej_actor,
        oi_signals_actor, footprint_actor, vol_profile_actor, vwap_mp_actor,
        price_levels_actor,
    ]

    # Helpers for PeriodBoundaryTracker (inline)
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

    # Load data
    print("[NEW] Loading aggTrades...", flush=True)
    import pandas as pd
    df = pd.read_parquet(str(AGG_TRADES))
    df = df.sort_values("timestamp").reset_index(drop=True)
    print(f"[NEW] {len(df):,} trades loaded", flush=True)

    strat._last_eval_ms = 0.0
    strat._last_day = -1

    log_entries: list[dict] = []
    eval_count = 0
    initialized = False
    last_price = {"price": 95000.0}

    for i, row in enumerate(df.itertuples(index=False)):
        ts_ms  = int(row.timestamp)
        ts_ns  = ts_ms * 1_000_000
        price  = float(row.price)
        qty    = float(row.quantity)

        # Stop after 2 hours
        if ts_ms - REPLAY_START_MS > TWO_HOURS_MS:
            break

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

        # Daily reset
        now_ms = float(ts_ms)
        strat._maybe_daily_reset(now_ms)

        # Startup gate (same as _ab_capture_new.py)
        if not strat._ohlcv_close_seen:
            ohlcv_close_val = registry.get("ohlcv_close")
            if ohlcv_close_val and isinstance(ohlcv_close_val, (int, float)) and ohlcv_close_val > 0:
                strat._ohlcv_close_seen = True
                strat._last_eval_ms = now_ms
            else:
                continue

        if (now_ms - strat._last_eval_ms) >= _EVAL_THROTTLE_MS:
            # Capture state BEFORE evaluate (same as what evaluate will see)
            price_close = registry.get("ohlcv_close")
            price_4h    = registry.get("ohlcv_4h_close")
            vwap_sess   = registry.get("vwap_session")
            vwap_tap    = registry.get("vwap_session_tap")
            ctx_valid   = (strat._context.is_valid(now_ms) and
                           not strat._context.is_stale(now_ms))
            mmode       = getattr(strat._context, "market_mode", None)

            price_resolved = None
            if price_close and isinstance(price_close, (int, float)) and price_close > 0:
                price_resolved = float(price_close)
            elif price_4h and isinstance(price_4h, (int, float)) and price_4h > 0:
                price_resolved = float(price_4h)

            entry = {
                "eval_n":           eval_count,
                "now_ms":           ts_ms,
                "t_offset_s":       (ts_ms - REPLAY_START_MS) / 1000.0,
                "ohlcv_close":      price_close,
                "ohlcv_4h_close":   price_4h,
                "price_resolved":   price_resolved,
                "vwap_session":     vwap_sess,
                "vwap_session_tap": vwap_tap,
                "ctx_valid":        ctx_valid,
                "market_mode":      str(mmode),
                "price_gate":       price_resolved is not None and price_resolved > 0,
            }
            log_entries.append(entry)
            eval_count += 1

            strat._last_eval_ms = now_ms
            strat._evaluate(now_ms)

            if eval_count >= MAX_EVALS:
                print(f"[NEW] Reached MAX_EVALS={MAX_EVALS}, stopping", flush=True)
                break

    print(f"[NEW] Captured {len(log_entries)} eval entries", flush=True)
    for e in log_entries[:5]:
        print(f"  n={e['eval_n']} t+{e['t_offset_s']:.1f}s price={e['price_resolved']} tap={e['vwap_session_tap']} ctx={e['ctx_valid']}", flush=True)

    with open(OUT_NEW, "w") as f:
        json.dump(log_entries, f, indent=2)
    print(f"[NEW] Written -> {OUT_NEW}", flush=True)
    return log_entries


# ---------------------------------------------------------------------------
# Step 4: Compare and print diff report
# ---------------------------------------------------------------------------

def compare(old: list[dict], new: list[dict]) -> None:
    print("\n" + "="*70)
    print("INSTRUMENTATION COMPARISON — first eval cycles")
    print("="*70)

    def fmt(e: dict) -> str:
        return (
            f"n={e['eval_n']:3d} | t+{e['t_offset_s']:8.1f}s | "
            f"price_gate={e['price_gate']} | ohlcv_close={e.get('ohlcv_close')!r:12} | "
            f"ohlcv_4h_close={e.get('ohlcv_4h_close')!r:12} | "
            f"vwap_tap={e.get('vwap_session_tap')!r:6} | "
            f"ctx={e['ctx_valid']} | mode={e['market_mode']}"
        )

    print("\n--- OLD (master) first 15 evals ---")
    for e in old[:15]:
        print("  " + fmt(e))

    print("\n--- NEW (nautilus) first 15 evals ---")
    for e in new[:15]:
        print("  " + fmt(e))

    # Find first divergence
    print("\n--- First divergence ---")
    n = min(len(old), len(new))
    found = False
    for i in range(n):
        o, nw = old[i], new[i]
        diffs = []
        for field in ["price_gate", "ohlcv_close", "ohlcv_4h_close",
                      "vwap_session_tap", "ctx_valid", "market_mode"]:
            if o.get(field) != nw.get(field):
                diffs.append(f"{field}: OLD={o.get(field)!r} NEW={nw.get(field)!r}")
        if diffs:
            print(f"  FIRST DIVERGENCE at eval_n={i}:")
            print(f"    OLD t+{o['t_offset_s']:.1f}s: {', '.join(diffs)}")
            found = True
            break
    if not found:
        print("  No divergence in first", n, "evals")

    # Show when price_gate first becomes True
    print("\n--- price_gate True timing ---")
    old_first = next((e for e in old if e['price_gate']), None)
    new_first = next((e for e in new if e['price_gate']), None)
    print(f"  OLD: first price_gate=True at eval_n={old_first['eval_n'] if old_first else 'NEVER'} t+{old_first['t_offset_s']:.1f}s" if old_first else "  OLD: price_gate never True in sample")
    print(f"  NEW: first price_gate=True at eval_n={new_first['eval_n'] if new_first else 'NEVER'} t+{new_first['t_offset_s']:.1f}s" if new_first else "  NEW: price_gate never True in sample")

    # Show when vwap_session_tap first becomes True
    print("\n--- vwap_session_tap True timing ---")
    old_tap = next((e for e in old if e.get('vwap_session_tap')), None)
    new_tap = next((e for e in new if e.get('vwap_session_tap')), None)
    print(f"  OLD: first tap=True at eval_n={old_tap['eval_n'] if old_tap else 'NEVER'} t+{old_tap['t_offset_s']:.1f}s" if old_tap else "  OLD: vwap_tap never True in sample")
    print(f"  NEW: first tap=True at eval_n={new_tap['eval_n'] if new_tap else 'NEVER'} t+{new_tap['t_offset_s']:.1f}s" if new_tap else "  NEW: vwap_tap never True in sample")

    print("\n--- ctx_valid timing ---")
    old_ctx = next((e for e in old if e['ctx_valid']), None)
    new_ctx = next((e for e in new if e['ctx_valid']), None)
    print(f"  OLD: first ctx_valid=True at eval_n={old_ctx['eval_n'] if old_ctx else 'NEVER'} t+{old_ctx['t_offset_s']:.1f}s" if old_ctx else "  OLD: ctx_valid never True in sample")
    print(f"  NEW: first ctx_valid=True at eval_n={new_ctx['eval_n'] if new_ctx else 'NEVER'} t+{new_ctx['t_offset_s']:.1f}s" if new_ctx else "  NEW: ctx_valid never True in sample")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("="*70)
    print("Fase 3a — Instrumentation: OLD vs NEW startup cadence")
    print("="*70)

    old_data = run_old()
    new_data = run_new()

    compare(old_data, new_data)

    print(f"\n[INSTR] OLD entries: {len(old_data)} | NEW entries: {len(new_data)}")
    print(f"[INSTR] OLD file: {OUT_OLD}")
    print(f"[INSTR] NEW file: {OUT_NEW}")
