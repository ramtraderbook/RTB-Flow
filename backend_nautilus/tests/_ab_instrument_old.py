
from __future__ import annotations
import asyncio, json, logging, os, sys
logging.basicConfig(level=logging.WARNING)
MASTER_ROOT = 'C:/Users/ramir/Desktop/RTB-Flow-v1.0'
sys.path.insert(0, MASTER_ROOT)
os.chdir(MASTER_ROOT)

import time

DAY        = '2026-03-10'
STRAT_NAME = '05152026_diagnostic_vwap_tap_fidelity'
STRAT_DIR  = os.path.join(MASTER_ROOT, "backend/signals/strategies")
DATA_DIR   = os.path.join(MASTER_ROOT, "data")
OUT_FILE   = 'C:\\Users\\ramir\\Desktop\\RTB-Flow-v1.0\\.claude\\worktrees\\audit+indicators-reaudit\\backend_nautilus\\tests\\_instr_old.json'
REPLAY_START_MS = 1773100800000
TWO_HOURS_MS    = 7200000
MAX_EVALS  = 100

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

        entry = {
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
        }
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

    print(f"[OLD] Captured {len(log_entries)} eval entries", flush=True)
    for e in log_entries[:5]:
        print(f"  n={e['eval_n']} t+{e['t_offset_s']:.1f}s price={e['price_resolved']} tap={e['vwap_session_tap']} ctx={e['ctx_valid']}", flush=True)

    with open(OUT_FILE, "w") as f:
        json.dump(log_entries, f, indent=2)
    print(f"[OLD] Written -> {OUT_FILE}", flush=True)

asyncio.run(main())
