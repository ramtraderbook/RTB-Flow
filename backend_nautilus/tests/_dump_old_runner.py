
"""RETIRED (LB-05) ad-hoc legacy-engine A/B tool: drives the deleted legacy
BacktestReplay. Kept as a record of the old-side capture; refuses when run.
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


import asyncio, os
import logging

logging.basicConfig(level=logging.WARNING)
MASTER_ROOT = 'C:/Users/ramir/Desktop/RTB-Flow-v1.0'
sys.path.insert(0, MASTER_ROOT)
os.chdir(MASTER_ROOT)

DAY        = '2026-03-10'
STRAT_NAME = '05152026_diagnostic_vwap_tap_fidelity'
STRAT_DIR  = os.path.join(MASTER_ROOT, "backend/signals/strategies")
DATA_DIR   = os.path.join(MASTER_ROOT, "data")
OUT_FILE   = 'C:\\Users\\ramir\\Desktop\\RTB-Flow-v1.0\\.claude\\worktrees\\audit+indicators-reaudit\\backend_nautilus\\tests\\_dump_old.json'
REPLAY_START_MS = 1773100800000
MAX_CAPTURES = 5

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

        entry = {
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
        }
        captures.append(entry)

        print(f"  [OLD] eval={entry['eval_n']} t+{entry['t_offset_s']:.1f}s "
              f"vwap={entry['vwap_session']} tap={entry['vwap_session_tap']} "
              f"sig={entry['signal_emitted']} ctx={entry['ctx_valid']} mode={entry['market_mode']}", flush=True)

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
    print(f"[OLD] Written {len(captures)} captures -> {OUT_FILE}", flush=True)


if __name__ == "__main__":  # unreachable: the refusal above exits first
    asyncio.run(main())
