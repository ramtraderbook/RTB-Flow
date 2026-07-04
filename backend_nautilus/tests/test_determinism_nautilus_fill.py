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
MAX_TICKS = 10000
REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{DAY}.parquet",)
# Guard: resolve_data_dir raises only when both local data/ and committed fixture are absent.
# On a standard CI checkout the committed fixture satisfies this automatically.
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = PROJECT_ROOT / "data"  # placeholder — never accessed when _DATA_AVAILABLE=False
    _DATA_AVAILABLE = False
AGG_TRADES = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"

# All determinism tests require replay data — skip cleanly when absent.
pytestmark = pytest.mark.skipif(
    not _DATA_AVAILABLE,
    reason="aggTrades fixture data absent — skip determinism replay (data-free runner)",
)


def _run_native_once(extra_args: tuple[str, ...] = ()) -> tuple[dict, list[dict], list[dict]]:
    with tempfile.TemporaryDirectory() as tmpdir:
        cmd = [
            RUNNER,
            "scripts/run_backtest_nautilus.py",
            "--strategy", STRATEGY,
            "--from", DAY,
            "--to", DAY,
            "--planner-mode", "warn",
            "--max-ticks", str(MAX_TICKS),
            "--execution-mode", "nautilus_trade_fill",
            "--fees-pct", "0.055",
            "--data-dir", str(DATA_DIR),
            "--output", tmpdir,
            *extra_args,
        ]
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(PROJECT_ROOT), env.get("PYTHONPATH", "")])
        result = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=180,
            env=env,
        )
        if result.returncode != 0:
            raise AssertionError(
                f"Native backtest failed ({result.returncode})\nSTDERR:\n{result.stderr[:2000]}"
            )

        metrics = json.loads((Path(tmpdir) / "metrics.json").read_text(encoding="utf-8"))
        trades = json.loads((Path(tmpdir) / "trades.json").read_text(encoding="utf-8"))
        equity = json.loads((Path(tmpdir) / "equity.json").read_text(encoding="utf-8"))
        return metrics, trades, equity


def _stable_metrics(m: dict) -> dict:
    return {
        "execution_mode": m.get("execution_mode"),
        "total_trades": m.get("total_trades"),
        "total_pnl": m.get("total_pnl"),
        "total_pnl_pct": m.get("total_pnl_pct"),
        "final_capital": m.get("final_capital"),
        "winners": m.get("winners"),
        "losers": m.get("losers"),
        "total_fees": m.get("total_fees"),
    }


def test_determinism_triple_run_nautilus_trade_fill_bounded_1d():
    m1, t1, _ = _run_native_once()
    m2, t2, _ = _run_native_once()
    m3, t3, _ = _run_native_once()

    assert _stable_metrics(m1) == _stable_metrics(m2) == _stable_metrics(m3)
    assert t1 == t2 == t3
    assert m1.get("execution_mode") == "nautilus_trade_fill"


def test_determinism_triple_run_native_equity_and_fees():
    m1, _, e1 = _run_native_once()
    m2, _, e2 = _run_native_once()
    m3, _, e3 = _run_native_once()

    assert e1 == e2 == e3
    assert m1.get("total_fees") == m2.get("total_fees") == m3.get("total_fees")
    assert m1.get("native_fills_count") == m2.get("native_fills_count") == m3.get("native_fills_count")
    assert m1.get("commission_events_total") == m2.get("commission_events_total") == m3.get("commission_events_total")


def test_determinism_bracket_mode_triple_run_bounded_1d():
    """Option A (native bracket exits) must be DETERMINISTIC: three identical runs
    with --native-bracket-exits produce bit-identical metrics, trades and equity.
    The bracket path adds native SL/TP/TP2 orders, OCO/cancel-on-close, partial
    splits and trailing-stop modifies — all driven by sim-time, so reproducible."""
    args = ("--native-bracket-exits",)
    m1, t1, e1 = _run_native_once(args)
    m2, t2, e2 = _run_native_once(args)
    m3, t3, e3 = _run_native_once(args)

    assert _stable_metrics(m1) == _stable_metrics(m2) == _stable_metrics(m3)
    assert t1 == t2 == t3
    assert e1 == e2 == e3
    assert m1.get("exit_model") == "native_bracket"


def test_bracket_flag_off_byte_identical_to_baseline():
    """T8 (Option A off-path safety), updated for the ADR-0008 default flip:
    `--native-bracket-exits` is now the DEFAULT, so the legacy bar-close heuristic
    is exercised via the new escape hatch `--legacy-bar-exits`. Running WITH
    `--legacy-bar-exits` must be byte-identical across two runs, even when a
    bracket-mode run (now the plain default, no flags) is interleaved BETWEEN
    them — proving the bracket path cannot leak into the legacy escape-hatch path.

    NOTE (intent preservation): this test originally asserted that the *implicit
    default* (no flags) was the bar-close heuristic and stayed stable when
    interleaved with an explicit `--native-bracket-exits` run. The implicit
    default flipped to native bracket exits (ADR-0008 final step); the ORIGINAL
    INTENT — "the bar-close heuristic path is deterministic and isolated from
    bracket-mode runs interleaved around it" — is preserved by making that path
    explicit via `--legacy-bar-exits` instead of relying on the (now different)
    implicit default. Guards against any new branch accidentally affecting the
    legacy escape-hatch path."""
    base_a = _run_native_once(("--legacy-bar-exits",))  # legacy heuristic (baseline)
    _ = _run_native_once()                              # bracket mode (new default), interleaved
    base_b = _run_native_once(("--legacy-bar-exits",))  # legacy heuristic again

    m_a, t_a, e_a = base_a
    m_b, t_b, e_b = base_b
    assert _stable_metrics(m_a) == _stable_metrics(m_b)
    assert t_a == t_b
    assert e_a == e_b
    # --legacy-bar-exits always selects the bar-close heuristic, never the bracket model.
    assert m_a.get("exit_model") == "bar_close_heuristic"
    assert m_b.get("exit_model") == "bar_close_heuristic"
