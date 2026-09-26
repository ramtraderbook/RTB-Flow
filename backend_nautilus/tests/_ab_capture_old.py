"""OLD engine signal capture — A/B parity real run (Step 1).

Runs master BacktestReplay for 05152026_diagnostic_vwap_tap_fidelity over 2026-03-10.
Captures LONG/SHORT signals -> _signals_old.json (same directory as this file).

Run with SYSTEM python from RTB-Flow-v1.0:
    cd C:/Users/ramir/Desktop/RTB-Flow-v1.0
    python C:/Users/ramir/Desktop/RTB-Flow-v1.0/backend_nautilus/tests/_ab_capture_old.py

LB-05: RETIRED. The legacy BacktestReplay this tool drove no longer exists; the
module body is kept only as a record of the A/B capture and refuses on run.
"""
from __future__ import annotations

import json
import sys


def _refuse_legacy_engine() -> None:
    """Refuse via the shared retirement contract (backend/backtest/retirement.py).

    The fallback keeps this file honest when it is run from a checkout that does
    not have the package importable, which is the case for the foreign
    MASTER_ROOT these ad-hoc tools used to chdir into.
    """
    try:
        from backend.backtest.retirement import emit_cli_refusal
    except ImportError:
        payload = {
            "success": False,
            "status": "retired",
            "code": "legacy_backtest_retired",
            "message": (
                "La ejecución de backtests del motor legacy está RETIRADA. "
                "Usa el motor Nautilus (canónico): "
                "scripts/run_backtest_nautilus.py."
            ),
            "replacement": "scripts/run_backtest_nautilus.py",
        }
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(emit_cli_refusal())


# Guard placed BEFORE the module-level sys.path/os.chdir bootstrap below:
# those side effects point at a foreign MASTER_ROOT and would fail (or move
# the process' cwd) before a bottom-of-file guard could run.
if __name__ == "__main__":
    _refuse_legacy_engine()

import asyncio
import logging
import os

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
    _refuse_legacy_engine()  # LB-05: unreachable — the legacy engine is deleted
    asyncio.run(main())
