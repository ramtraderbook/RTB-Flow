"""OLD engine signal capture — A/B parity real run (Step 1).

Runs master BacktestReplay for 05152026_diagnostic_vwap_tap_fidelity over 2026-03-10.
Captures LONG/SHORT signals -> _signals_old.json (same directory as this file).

Run with SYSTEM python from RTB-Flow-v1.0:
    cd C:/Users/ramir/Desktop/RTB-Flow-v1.0
    python C:/Users/ramir/Desktop/RTB-Flow-nautilus/backend_nautilus/tests/_ab_capture_old.py
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys

logging.basicConfig(level=logging.WARNING)

MASTER_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
sys.path.insert(0, MASTER_ROOT)
os.chdir(MASTER_ROOT)

DAY         = "2026-03-10"
STRAT_NAME  = "05152026_diagnostic_vwap_tap_fidelity"
STRAT_DIR   = os.path.join(MASTER_ROOT, "backend/signals/strategies")
DATA_DIR    = os.path.join(MASTER_ROOT, "data")
OUT_FILE    = os.path.join(os.path.dirname(__file__), "_signals_old.json")


async def main() -> None:
    from backend.backtest.config import BacktestConfig
    from backend.backtest.replay import BacktestReplay
    from backend.signals.engine import SignalEngine

    captured: list[dict] = []

    # Patch SignalEngine.__init__ to inject our capture callback right after setup.
    _orig_init = SignalEngine.__init__

    def _patched_init(self, *args, **kwargs):
        _orig_init(self, *args, **kwargs)
        # Append a capture callback that runs before the sim callback
        async def _capture(signal):
            sig_type = signal.type.value if hasattr(signal.type, "value") else str(signal.type)
            if sig_type in ("LONG", "SHORT"):
                captured.append({
                    "strategy":     signal.strategy_name,
                    "direction":    sig_type,
                    "timestamp_ms": int(signal.timestamp),
                })
        self._signal_callbacks.append(_capture)

    SignalEngine.__init__ = _patched_init

    config = BacktestConfig(
        strategy_file=os.path.join(STRAT_DIR, STRAT_NAME + ".yaml"),
        strategy_name=STRAT_NAME,
        date_from=DAY,
        date_to=DAY,
        mode="precise",
        data_dir=DATA_DIR,
        initial_capital=500.0,
        verbose=False,
        save_trades=False,
        save_equity_curve=False,
    )

    replay = BacktestReplay()
    print(f"[OLD] Running BacktestReplay for {DAY} ...", flush=True)
    try:
        await replay.run(config, STRAT_DIR)
    except Exception as exc:
        import traceback
        print(f"[OLD] FAILED: {exc}", flush=True)
        traceback.print_exc()
        sys.exit(1)
    finally:
        SignalEngine.__init__ = _orig_init

    print(f"[OLD] Captured {len(captured)} LONG/SHORT signals.", flush=True)
    for s in captured[:5]:
        print(f"  {s}", flush=True)
    if len(captured) > 5:
        print(f"  ... ({len(captured) - 5} more)", flush=True)

    with open(OUT_FILE, "w") as f:
        json.dump(captured, f, indent=2)
    print(f"[OLD] Written -> {OUT_FILE}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
