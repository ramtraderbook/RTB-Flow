"""Parity gate tests for Nautilus native execution mode.

The parity contract is ordered by severity of semantic divergence:
  1. Trade count (PRIMARY) — semantic divergence = same signals, wrong trade count
  2. Entry timing per trade — validates signal timing consistency (within 1 bar)
  3. Exit reasons per trade — validates strategy semantics preserved
  4. Aggregate parity status (LAST) — PnL, fees, win-rate within tolerances

No MAX_TICKS truncation: full-day replay is required to exercise re-entry logic.
A truncated replay hides tp1_close_pct bugs and exit-cooldown errors.

Two subprocesses are run (compat + native) without --parity-report to avoid
a triple-run (the flag internally spawns another compat baseline), then metrics
are compared directly using the same tolerances as _compare_parity_metrics.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNNER = sys.executable
STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"
DAY = "2026-03-10"
# NO MAX_TICKS — full-day replay required for re-entry logic.
REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{DAY}.parquet",)
DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
AGG_TRADES = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"

# Subprocess timeout per run. Each full-day replay takes ~3-4 min.
RUN_TIMEOUT_S = 540


def _entry_seconds(trade: dict) -> float:
    """Normalize entry_time to seconds regardless of unit (ms vs ns)."""
    v = trade.get("entry_time")
    if v is None:
        return 0.0
    fv = float(v)
    # Nautilus native ts_event ≈ 1.74e18 (nanoseconds); compat ≈ 1.74e12 (ms)
    return fv / 1_000_000_000.0 if fv > 1e15 else fv / 1_000.0


def _safe_float(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _compare_parity(native_metrics: dict, compat_metrics: dict) -> dict:
    """Replicate the _compare_parity_metrics logic from run_backtest_nautilus.py."""
    native_trades = int(native_metrics.get("total_trades", 0) or 0)
    compat_trades = int(compat_metrics.get("total_trades", 0) or 0)
    native_pnl = _safe_float(native_metrics.get("total_pnl"))
    compat_pnl = _safe_float(compat_metrics.get("total_pnl"))
    native_wr = _safe_float(native_metrics.get("win_rate"))
    compat_wr = _safe_float(compat_metrics.get("win_rate"))
    native_fees = _safe_float(native_metrics.get("total_fees"))
    compat_fees = _safe_float(compat_metrics.get("total_fees"))

    trade_count_ok = native_trades == compat_trades
    pnl_tol = max(abs(compat_pnl) * 0.01, 0.01)
    pnl_ok = abs(native_pnl - compat_pnl) <= pnl_tol
    win_rate_ok = abs(native_wr - compat_wr) <= 0.5
    fee_tol = max(compat_trades, 1) * 0.01
    fees_ok = abs(native_fees - compat_fees) <= fee_tol

    checks = {
        "trade_count": {"native": native_trades, "compat": compat_trades, "ok": trade_count_ok},
        "total_pnl": {"native": native_pnl, "compat": compat_pnl, "tolerance": pnl_tol, "ok": pnl_ok},
        "win_rate": {"native": native_wr, "compat": compat_wr, "tolerance_pp": 0.5, "ok": win_rate_ok},
        "total_fees": {"native": native_fees, "compat": compat_fees, "tolerance": fee_tol, "ok": fees_ok},
    }
    passed = all(c["ok"] for c in checks.values())
    return {"status": "pass" if passed else "warning", "checks": checks}


def test_compat_vs_native_parity_full_day():
    """Full-day parity contract: trade_count PRIMARY, then timing, reasons, status.

    Runs compat and native separately (no --parity-report flag to avoid triple-run)
    then compares directly with the same logic as _compare_parity_metrics.
    """
    with tempfile.TemporaryDirectory() as native_dir, \
         tempfile.TemporaryDirectory() as compat_dir:

        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(PROJECT_ROOT), env.get("PYTHONPATH", "")])

        base_cmd = [
            RUNNER,
            str(PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py"),
            "--strategy", STRATEGY,
            "--from", DAY, "--to", DAY,
            "--planner-mode", "warn",
            "--fees-pct", "0.055",
            "--data-dir", str(DATA_DIR),
        ]

        # ── Run compat baseline ────────────────────────────────────────────────
        r_compat = subprocess.run(
            base_cmd + ["--execution-mode", "compat_fixed_slippage", "--output", compat_dir],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=RUN_TIMEOUT_S,
            env=env,
        )
        assert r_compat.returncode == 0, r_compat.stderr[-3000:]

        # ── Run native (no --max-ticks, no --parity-report) ───────────────────
        r_native = subprocess.run(
            base_cmd + [
                "--execution-mode", "nautilus_trade_fill",
                "--allow-native-experimental",
                "--output", native_dir,
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=RUN_TIMEOUT_S,
            env=env,
        )
        assert r_native.returncode == 0, r_native.stderr[-3000:]

        # ── Load outputs ───────────────────────────────────────────────────────
        compat_all = json.loads((Path(compat_dir) / "trades.json").read_text(encoding="utf-8"))
        native_all = json.loads((Path(native_dir) / "trades.json").read_text(encoding="utf-8"))
        native_metrics = json.loads((Path(native_dir) / "metrics.json").read_text(encoding="utf-8"))
        compat_metrics = json.loads((Path(compat_dir) / "metrics.json").read_text(encoding="utf-8"))

        compat_closed = [t for t in compat_all if t.get("status") != "OPEN"]
        native_closed = [t for t in native_all if t.get("status") != "OPEN"]

        # ── ASSERTION 1 (PRIMARY): trade count ────────────────────────────────
        # Fails first when strategy semantics diverge (e.g., tp1_close_pct bug
        # blocks re-entries via FR-POS-1 guard).
        assert len(native_closed) == len(compat_closed), (
            f"Trade count mismatch: native={len(native_closed)}, compat={len(compat_closed)}. "
            f"Semantic divergence detected. Verify ExitConfig propagation in native "
            f"entry path (yaml_signal_strategy.py _evaluate native branch)."
        )

        # ── Sort both lists by entry time for per-trade comparison ─────────────
        nat = sorted(native_closed, key=_entry_seconds)
        cmp = sorted(compat_closed, key=_entry_seconds)

        # ── ASSERTION 2: entry timing per trade (within 1 bar = 300s) ─────────
        # Both engines evaluate on the same 5-minute bar close. Fills may arrive
        # a few seconds later; 300s is one bar, a safe tolerance for bar-granular
        # signal timing.
        BAR_S = 300
        for i, (n, c) in enumerate(zip(nat, cmp)):
            delta = abs(_entry_seconds(n) - _entry_seconds(c))
            assert delta <= BAR_S, (
                f"Trade #{i + 1}: entry time delta {delta:.0f}s exceeds 1 bar ({BAR_S}s). "
                f"native={_entry_seconds(n):.0f}s compat={_entry_seconds(c):.0f}s"
            )

        # ── ASSERTION 3: exit reasons match per trade ─────────────────────────
        # Same strategy YAML must produce the same exit path on the same data.
        for i, (n, c) in enumerate(zip(nat, cmp)):
            n_reason = n.get("exit_reason")
            c_reason = c.get("exit_reason")
            assert n_reason == c_reason, (
                f"Trade #{i + 1}: exit reason mismatch — "
                f"native={n_reason!r}, compat={c_reason!r}. "
                f"Different exit path implies strategy semantics are not equivalent."
            )

        # ── ASSERTION 4 (LAST): aggregate parity status ───────────────────────
        # Requires ALL of: trade_count exact + PnL within 1% + win_rate within
        # 0.5 pp + fees within 0.01/trade. This is the strictest check; it should
        # only be asserted after the three structural checks above pass.
        #
        # Note: if this assertion fails with status="warning" while assertions 1-3
        # pass, the residual divergence is in PnL/fees due to different fill-price
        # semantics (native market fills vs compat fixed slippage), NOT a structural
        # strategy-semantics bug. Tighten fill-price alignment in a future slice.
        parity = _compare_parity(native_metrics, compat_metrics)
        assert parity["status"] == "pass", (
            f"Parity status is {parity['status']!r}, expected 'pass'. "
            f"checks={parity['checks']}. "
            f"If trade_count passes but PnL does not, the divergence is in "
            f"fill-price semantics between native market fills and compat fixed slippage."
        )
