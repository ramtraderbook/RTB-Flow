"""Tests for scripts/run_backtest_nautilus.py CLI.

Smoke tests that validate:
  1. --help flag works and exits 0.
  2. Invalid strategy arg exits with clear error.
  3. End-to-end run on 2026-03-10 (diagnostic strategy) produces output.
  4. Output directory contains expected files.
  5. Metrics are structurally sound (not verifying exact values).

Run with nautilus venv from project root:
    cd C:/Users/ramir/Desktop/RTB-Flow-v1.0
    .venv-nautilus/Scripts/python.exe -m pytest \\
        backend_nautilus/tests/test_run_backtest_nautilus.py -v -s
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from contextlib import contextmanager

# ── Paths ─────────────────────────────────────────────────────────────────────
MASTER_ROOT   = Path(str(Path(__file__).resolve().parents[2]))
NAUTILUS_ROOT = Path(str(Path(__file__).resolve().parents[2]))
CLI_SCRIPT    = MASTER_ROOT / "scripts" / "run_backtest_nautilus.py"
DATA_DIR      = MASTER_ROOT / "data"
STRAT_DIR     = MASTER_ROOT / "backend" / "signals" / "strategies"
DIAG_STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"
TEST_DAY      = "2026-03-10"
AGG_TRADES    = DATA_DIR / "btcusdt" / "aggTrades" / f"{TEST_DAY}.parquet"

# Python executable — prefer current interpreter (should be venv-nautilus)
PYTHON = sys.executable

# Gate summary path for environment-independent CLI tests
FIDELITY_GATES_SUMMARY = MASTER_ROOT / "fidelity_gates_summary.json"


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def tmp_output(tmp_path_factory):
    """Temporary output directory shared across all tests in this module."""
    return str(tmp_path_factory.mktemp("nautilus_test_output"))


# ── Smoke tests ───────────────────────────────────────────────────────────────

def test_cli_help():
    """--help must exit 0 and print usage."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT), "--help"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, f"--help exited {result.returncode}:\n{result.stderr}"
    assert "strategy" in result.stdout.lower(), (
        f"--help output missing 'strategy':\n{result.stdout[:500]}"
    )
    assert "from" in result.stdout.lower(), (
        f"--help output missing 'from':\n{result.stdout[:500]}"
    )


def test_cli_info_without_strategy_or_dates():
    """--info must not require --strategy/--from/--to."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT), "--info"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, (
        f"--info exited {result.returncode}:\nstdout={result.stdout[:300]}\nstderr={result.stderr[:300]}"
    )
    combined = (result.stdout + result.stderr).lower()
    assert "aggtrades" in combined or "no aggtrades" in combined


def test_cli_missing_required_without_info():
    """Without --info, strategy and date args are still required."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT)],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 2
    combined = (result.stdout + result.stderr).lower()
    assert "missing required" in combined
    assert "--strategy" in combined


def test_cli_invalid_strategy():
    """Non-existent strategy should exit non-zero with a clear error."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT),
         "--strategy", "__definitely_not_a_real_strategy_xyz__",
         "--from", TEST_DAY,
         "--to",   TEST_DAY],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0, (
        f"Expected non-zero exit for invalid strategy, got 0.\n"
        f"stdout: {result.stdout[:300]}\nstderr: {result.stderr[:300]}"
    )
    combined = (result.stdout + result.stderr).lower()
    assert "not found" in combined or "error" in combined, (
        f"Expected error message, got:\n{result.stdout[:300]}\n{result.stderr[:300]}"
    )


def test_cli_invalid_date_format():
    """Malformed date should exit non-zero."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT),
         "--strategy", DIAG_STRATEGY,
         "--from", "not-a-date",
         "--to",   TEST_DAY],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0, (
        f"Expected non-zero exit for invalid date, got 0.\n"
        f"stdout: {result.stdout[:300]}"
    )


# ── End-to-end test ───────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def cli_run_result(tmp_output):
    """Run CLI over 2026-03-10 and return (returncode, output_dir)."""
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT),
         "--strategy", DIAG_STRATEGY,
         "--from",     TEST_DAY,
         "--to",       TEST_DAY,
         "--capital",  "500",
         "--leverage", "5",
         "--output",   tmp_output],
        capture_output=True, text=True, timeout=600,
        cwd=str(NAUTILUS_ROOT),
    )
    return result, tmp_output


@pytest.mark.slow
def test_cli_exits_zero(cli_run_result):
    """Full run must exit with code 0."""
    result, _ = cli_run_result
    assert result.returncode == 0, (
        f"CLI exited {result.returncode}\n"
        f"STDOUT:\n{result.stdout[-1000:]}\n"
        f"STDERR:\n{result.stderr[-1000:]}"
    )


def test_output_files_created(cli_run_result):
    """Output directory must contain trades.json, metrics.json, equity.json, report.txt."""
    _, out_dir = cli_run_result
    for fname in ("trades.json", "metrics.json", "equity.json", "report.txt"):
        path = os.path.join(out_dir, fname)
        assert os.path.exists(path), f"Missing output file: {path}"
        assert os.path.getsize(path) > 0, f"Output file is empty: {path}"


def test_metrics_structure(cli_run_result):
    """metrics.json must have expected keys with correct types."""
    _, out_dir = cli_run_result
    with open(os.path.join(out_dir, "metrics.json"), encoding="utf-8") as f:
        m = json.load(f)

    required_keys = [
        "initial_capital", "final_capital", "total_trades",
        "win_rate", "profit_factor", "total_pnl", "total_pnl_pct",
        "max_drawdown_pct", "sharpe_ratio",
    ]
    for key in required_keys:
        assert key in m, f"Missing key in metrics.json: '{key}'"

    # Types
    assert isinstance(m["total_trades"], int), "total_trades should be int"
    assert isinstance(m["win_rate"], (int, float)), "win_rate should be numeric"
    assert 0.0 <= m["win_rate"] <= 100.0, f"win_rate out of range: {m['win_rate']}"
    assert m["initial_capital"] == pytest.approx(500.0), (
        f"initial_capital mismatch: {m['initial_capital']}"
    )
    assert m["final_capital"] > 0, "final_capital should be positive"
    assert m["max_drawdown_pct"] >= 0, f"max_drawdown_pct should be >= 0: {m['max_drawdown_pct']}"

    # Actor plan metadata (migration slice: auditability only)
    assert "actor_plan" in m, "metrics.json missing actor_plan metadata"
    actor_plan = m["actor_plan"]
    assert isinstance(actor_plan, dict), "actor_plan must be an object"
    assert actor_plan.get("plan_source") == "actor_planner.full_actor_plan"
    assert "runtime_plan" in actor_plan
    assert "is_experimental" in actor_plan
    assert "plan" in actor_plan and isinstance(actor_plan["plan"], dict)
    assert isinstance(actor_plan["plan"].get("actors"), list)

    # Execution mode metadata
    assert "execution_mode" in m, "metrics.json missing execution_mode"
    assert m["execution_mode"] == "nautilus_trade_fill", (
        f"execution_mode must be nautilus_trade_fill when default is used "
        f"(native is the canonical default since B1). "
        f"Got: {m['execution_mode']}"
    )


def test_trades_structure(cli_run_result):
    """trades.json must be a list; if non-empty, each entry has required fields."""
    _, out_dir = cli_run_result
    with open(os.path.join(out_dir, "trades.json"), encoding="utf-8") as f:
        trades = json.load(f)

    assert isinstance(trades, list), "trades.json should be a JSON array"

    required_fields = ["direction", "entry_time", "pnl_net"]
    for i, t in enumerate(trades):
        assert isinstance(t, dict), f"Trade #{i} is not a dict"
        for field in required_fields:
            assert field in t, f"Trade #{i} missing field '{field}'"
        assert t["direction"] in ("LONG", "SHORT"), (
            f"Trade #{i} invalid direction: {t['direction']}"
        )

    print(f"\n[CLI test] Trades captured: {len(trades)}")
    if trades:
        pnls = [t.get("pnl_net", 0) or 0 for t in trades]
        print(f"[CLI test] PnL: total={sum(pnls):.2f}, min={min(pnls):.2f}, max={max(pnls):.2f}")


def test_equity_curve_structure(cli_run_result):
    """equity.json must be a list with equity values."""
    _, out_dir = cli_run_result
    with open(os.path.join(out_dir, "equity.json"), encoding="utf-8") as f:
        equity = json.load(f)

    assert isinstance(equity, list), "equity.json should be a JSON array"

    for i, point in enumerate(equity):
        assert isinstance(point, dict), f"Equity point #{i} is not a dict"
        assert "equity" in point, f"Equity point #{i} missing 'equity'"
        assert point["equity"] > 0, f"Equity point #{i} has non-positive equity"


def test_report_txt_content(cli_run_result):
    """report.txt must mention key sections."""
    _, out_dir = cli_run_result
    with open(os.path.join(out_dir, "report.txt"), encoding="utf-8") as f:
        content = f.read()

    assert "Nautilus" in content, "report.txt should mention 'Nautilus'"
    assert DIAG_STRATEGY in content, f"report.txt should mention strategy name"
    assert "Win Rate" in content, "report.txt should include Win Rate"
    assert "PnL" in content, "report.txt should include PnL"
    assert "ACTOR PLAN" in content, "report.txt should include actor plan section"
    assert "Runtime plan" in content, "report.txt should include runtime plan metadata"
    assert "Execution:" in content, "report.txt should include Execution line"
    assert "nautilus_trade_fill" in content, "report.txt should show execution mode as nautilus_trade_fill (native default since B1)"
    assert "NATIVE EXPERIMENTAL" not in content, "report must not include the removed experimental native block"


def test_annotate_native_execution_metrics_summarizes_fill_deltas():
    """Native metrics must expose fill model, parity status, and average deltas."""
    from scripts.run_backtest_nautilus import _annotate_native_execution_metrics

    metrics = {}
    trades = [
        {"status": "CLOSED", "entry_fill_delta": 10.0, "exit_fill_delta": -2.0},
        {"status": "CLOSED", "entry_fill_delta": 20.0, "exit_fill_delta": 4.0},
        {"status": "OPEN", "entry_fill_delta": 30.0},
    ]

    _annotate_native_execution_metrics(
        metrics=metrics,
        all_trades=trades,
        closed_trades_for_metrics=2,
    )

    assert "native_experimental" not in metrics
    assert metrics["native_fill_model"] == "nautilus_market_matching"
    assert metrics["native_fee_model"] == "instrument_fee_from_cli_config"
    assert "native_parity_status" not in metrics
    assert "native_warning" not in metrics
    assert metrics["native_avg_entry_fill_delta"] == pytest.approx(20.0)
    assert metrics["native_avg_exit_fill_delta"] == pytest.approx(1.0)
    assert metrics["native_total_trades_exported"] == 3
    assert metrics["native_closed_trades_for_metrics"] == 2
    assert metrics["native_open_trades"] == 1


def test_annotate_native_execution_metrics_uses_none_when_no_fill_delta_data():
    """Zero-trade native reports must not imply zero measured slippage."""
    from scripts.run_backtest_nautilus import _annotate_native_execution_metrics

    metrics = {}

    _annotate_native_execution_metrics(
        metrics=metrics,
        all_trades=[],
        closed_trades_for_metrics=0,
    )

    assert metrics["native_avg_entry_fill_delta"] is None
    assert metrics["native_avg_exit_fill_delta"] is None
    assert metrics["native_total_trades_exported"] == 0
    assert metrics["native_closed_trades_for_metrics"] == 0
    assert metrics["native_open_trades"] == 0


def test_report_text_native_mode_omits_experimental_block():
    """B1: Native report must NOT include native experimental block — classification via result_class."""
    from scripts.run_backtest_nautilus import _build_report_text

    report = _build_report_text(
        strategy_name="native_smoke",
        date_from=TEST_DAY,
        date_to=TEST_DAY,
        capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        execution_mode="nautilus_trade_fill",
        metrics={
            "total_trades": 1,
            "win_rate": 100.0,
            "total_pnl": 2.91,
            "total_pnl_pct": 0.58,
            "max_drawdown_pct": 0.0,
            "max_drawdown_abs": 0.0,
            "profit_factor": 999.0,
            "sharpe_ratio": 0.0,
            "sortino_ratio": 0.0,
            "sqn": 0.0,
            "calmar_ratio": 0.0,
            "avg_win": 2.91,
            "avg_loss": 0.0,
            "expectancy": 2.91,
            "avg_rr": 1.0,
            "max_consecutive_wins": 1,
            "max_consecutive_losses": 0,
            "total_fees": 0.0,
            "winners": 0,
            "losers": 0,
            "trade_count": 1,
            "final_capital": 502.91,
            "result_class": "VALIDATED",
            "gate_status": "passed",
            "execution_mode": "nautilus_trade_fill",
            "native_fill_model": "nautilus_market_matching",
            "native_fee_model": "instrument_fee_from_cli_config",
            "native_avg_entry_fill_delta": 31.6,
            "native_avg_exit_fill_delta": -2.6,
        },
        trades=[],
    )

    assert "NATIVE EXPERIMENTAL" not in report
    assert "experimental_not_parity_approved" not in report
    assert "native is experimental" not in report
    assert "Slippage: N/A (native market matching)" in report
    assert "PnL Total:      $+2.91  (+0.58%)" in report
    assert "Result class:" in report
    assert "VALIDATED" in report


def test_report_text_native_mode_shows_result_class_not_native_experimental():
    """B1: Result classification via result_class and gate_status, not native_experimental."""
    from scripts.run_backtest_nautilus import _build_report_text

    report = _build_report_text(
        strategy_name="test",
        date_from=TEST_DAY,
        date_to=TEST_DAY,
        capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        execution_mode="nautilus_trade_fill",
        metrics={
            "total_trades": 0,
            "win_rate": 0.0,
            "total_pnl": 0.0,
            "total_pnl_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "max_drawdown_abs": 0.0,
            "profit_factor": 0.0,
            "sharpe_ratio": 0.0,
            "sortino_ratio": 0.0,
            "sqn": 0.0,
            "calmar_ratio": 0.0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
            "expectancy": 0.0,
            "avg_rr": 0.0,
            "max_consecutive_wins": 0,
            "max_consecutive_losses": 0,
            "total_fees": 0.0,
            "winners": 0,
            "losers": 0,
            "trade_count": 0,
            "final_capital": 500.0,
            "result_class": "EXPERIMENTAL",
            "gate_status": "untested",
            "execution_mode": "nautilus_trade_fill",
        },
        trades=[],
    )

    assert "NATIVE EXPERIMENTAL" not in report
    assert "Result class:  EXPERIMENTAL" in report
    assert "Gate status:   untested" in report


def test_synthetic_close_aggressor_side_matches_long_close_direction():
    """Bounded native smoke close tick should sell into LONG close."""
    from nautilus_trader.model.enums import AggressorSide
    from scripts.run_backtest_nautilus import _synthetic_close_aggressor_side

    assert _synthetic_close_aggressor_side(
        {"entry_side": "BUY"}, AggressorSide
    ) == AggressorSide.SELLER


def test_synthetic_close_aggressor_side_matches_short_close_direction():
    """Bounded native smoke close tick should buy into SHORT close."""
    from nautilus_trader.model.enums import AggressorSide
    from scripts.run_backtest_nautilus import _synthetic_close_aggressor_side

    assert _synthetic_close_aggressor_side(
        {"entry_side": "SELL"}, AggressorSide
    ) == AggressorSide.BUYER


def test_actor_plan_experimental_warning_metadata(monkeypatch):
    """If experimental env gate is enabled, metadata must carry loud warning."""
    import backend_nautilus.backtest.engine_runner as engine_runner
    from scripts.run_backtest_nautilus import _resolve_actor_plan_metadata

    monkeypatch.setenv("RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN", "1")
    monkeypatch.setattr(engine_runner, "_is_vah_minimal_candidate", lambda _indicators: True)
    metadata = _resolve_actor_plan_metadata(
        strategies_dir=str(STRAT_DIR),
        strategy_name=DIAG_STRATEGY,
    )

    assert metadata["is_experimental"] is True
    assert metadata["runtime_plan"] == "vah_minimal_experimental"
    warning = metadata.get("warning") or ""
    assert "EXPERIMENTAL" in warning.upper()
    assert "NOT PARITY-APPROVED" in warning.upper()


def test_actor_plan_includes_advisory_dependency_plan():
    """_resolve_actor_plan_metadata must include advisory dependency plan metadata."""
    from scripts.run_backtest_nautilus import _resolve_actor_plan_metadata

    metadata = _resolve_actor_plan_metadata(
        strategies_dir=str(STRAT_DIR),
        strategy_name=DIAG_STRATEGY,
    )

    assert "advisory_plan" in metadata, "metadata must include advisory_plan key"
    advisory_plan = metadata["advisory_plan"]
    assert isinstance(advisory_plan, dict), "advisory_plan must be a dict"
    assert "actors" in advisory_plan, "advisory_plan must include actors list"
    assert isinstance(advisory_plan["actors"], list)
    assert "unsupported" in advisory_plan, "advisory_plan must include unsupported list"
    assert "advisory_unsupported_count" in metadata
    assert metadata["advisory_unsupported_count"] == len(advisory_plan["unsupported"])
    assert "advisory_unsupported_indicators" in metadata


def test_momentum_long_advisory_unsupported_includes_liq_indicators():
    """momentum_long advisory plan must surface liq_* as unsupported."""
    from scripts.run_backtest_nautilus import _resolve_actor_plan_metadata

    metadata = _resolve_actor_plan_metadata(
        strategies_dir=str(STRAT_DIR),
        strategy_name="momentum_long",
    )

    unsupported_indicators = metadata.get("advisory_unsupported_indicators") or []
    assert len(unsupported_indicators) > 0, (
        "momentum_long references liq_cascade_active + depth indicators — "
        "advisory plan must have unsupported entries"
    )
    liq_entries = [ind for ind in unsupported_indicators if ind.startswith("liq_")]
    assert len(liq_entries) >= 1, (
        f"liq_* indicators must appear in advisory_unsupported_indicators. "
        f"Got: {unsupported_indicators}"
    )
    assert "liq_cascade_active" in unsupported_indicators, (
        "liq_cascade_active must be surfaced as unsupported in advisory metadata"
    )

    warning = metadata.get("warning") or ""
    assert "UNSUPPORTED" in warning.upper(), (
        "Warning must flag unsupported indicators"
    )
    assert "full canonical" in warning.lower(), (
        "Warning must clarify execution still uses full canonical plan"
    )

    advisory_plan = metadata.get("advisory_plan")
    assert isinstance(advisory_plan, dict)
    advisory_unsupported = advisory_plan.get("unsupported") or []
    liq_in_plan = [u for u in advisory_unsupported if isinstance(u, dict) and u.get("key", "").startswith("liq_")]
    assert len(liq_in_plan) >= 1, "liq_* must appear in advisory_plan.unsupported"


def _strategy_references_depth(strat_name: str) -> bool:
    """True if the strategy has ANY condition on the `depth` module. Used to scope
    the advisory depth-actor carve-out to ONLY depth-referencing strategies."""
    from backend_nautilus.signals.strategy_loader import load_strategies

    loaded = load_strategies(str(STRAT_DIR), strategy_name=strat_name)
    strat = loaded.get(strat_name) or next(iter(loaded.values()), None)
    if strat is None:
        return False
    conds = list(strat.required_conditions) + list(strat.exit_conditions)
    if strat.optional_conditions is not None:
        conds += list(strat.optional_conditions.conditions)
    return any(getattr(c, "module", None) == "depth" for c in conds)


def test_advisory_plan_is_subset_of_runtime_plan():
    """Advisory dependency plan actors must be a subset of the runtime full plan."""
    from scripts.run_backtest_nautilus import _resolve_actor_plan_metadata

    _DEPTH_ACTORS = {
        "DepthSnapshotActor", "WallActor", "StackingActor", "ExhaustionActor",
    }

    for strat_name in ["momentum_long", DIAG_STRATEGY]:
        metadata = _resolve_actor_plan_metadata(
            strategies_dir=str(STRAT_DIR),
            strategy_name=strat_name,
        )

        runtime_actors = set(metadata["plan"].get("actors", []))
        advisory_actors = set(metadata["advisory_plan"].get("actors", []))
        extra = advisory_actors - runtime_actors

        # Depth actors (DepthSnapshotActor/WallActor/StackingActor/ExhaustionActor)
        # are now ported (SCREENING-only) and are OPT-IN ONLY via the dependency
        # (advisory) plan — the `full_canonical` runtime plan deliberately EXCLUDES
        # them (see _abort_if_compat_drops_depth docstring + CLAUDE.md). So for a
        # depth-REFERENCING strategy the advisory plan is a SUPERSET of runtime by
        # exactly those depth actors — intentional, not a leak.
        #
        # TIGHTENED (FIX 6a): the carve-out applies ONLY to strategies that
        # actually reference the depth module. A depth actor leaking into a
        # PURE-ORDERFLOW strategy's advisory plan is a real bug and must still fail
        # — for those strategies the FULL extra set (incl. any depth actor) must
        # be empty.
        if _strategy_references_depth(strat_name):
            non_depth_extra = extra - _DEPTH_ACTORS
            assert not non_depth_extra, (
                f"'{strat_name}': advisory plan has NON-depth actors NOT in runtime "
                f"plan: {non_depth_extra} (depth actors {extra & _DEPTH_ACTORS} are "
                f"opt-in-only and legitimately absent from full_canonical runtime)"
            )
        else:
            assert not extra, (
                f"'{strat_name}' does NOT reference the depth module, so its "
                f"advisory plan must be a strict subset of runtime — no exempted "
                f"actors allowed. Leaked actors: {extra} "
                f"(depth leak: {extra & _DEPTH_ACTORS})"
            )


def test_runtime_plan_always_full_canonical():
    """Without experimental opt-in, runtime_plan is always full_canonical."""
    from scripts.run_backtest_nautilus import _resolve_actor_plan_metadata

    for strat_name in ["momentum_long", DIAG_STRATEGY]:
        metadata = _resolve_actor_plan_metadata(
            strategies_dir=str(STRAT_DIR),
            strategy_name=strat_name,
        )
        assert metadata["runtime_plan"] == "full_canonical", (
            f"'{strat_name}': runtime_plan must be full_canonical — "
            "advisory plan does NOT affect runtime"
        )
        assert metadata["is_experimental"] is False


# ── Gate-summary helpers ───────────────────────────────────────────────────


def _gate_summary(status: str) -> dict:
    """Return a fidelity-gate summary payload with the given status.

    IMPORTANT: key is nautilus_trader_available (not the typo nautitus_trader_available).
    Without this field, get_gate_status() downgrades to untested.
    """
    base = {
        "gate_status": status,
        "failed_gates": [],
        "untested_gates": [],
        "nautilus_trader_available": True,
    }
    if status == "untested":
        base["untested_gates"] = [
            "wall_clock",
            "determinism",
            "signal_parity",
            "trade_parity",
        ]
    return base


@contextmanager
def _temporary_fidelity_gate_summary(summary: dict):
    """Temporarily write project-root fidelity gate summary for subprocess CLI tests.

    Saves the existing file (if any) and restores it in finally.
    """
    original_exists = FIDELITY_GATES_SUMMARY.exists()
    original_bytes = FIDELITY_GATES_SUMMARY.read_bytes() if original_exists else None
    try:
        FIDELITY_GATES_SUMMARY.write_text(json.dumps(summary), encoding="utf-8")
        yield
    finally:
        if original_exists and original_bytes is not None:
            FIDELITY_GATES_SUMMARY.write_bytes(original_bytes)
        else:
            FIDELITY_GATES_SUMMARY.unlink(missing_ok=True)


# ── Execution mode tests ─────────────────────────────────────────────────────

def test_backtest_config_execution_mode_default():
    """B1: BacktestConfig default execution_mode is nautilus_trade_fill."""
    from backend_nautilus.backtest.config import BacktestConfig
    config = BacktestConfig(strategy_file="/nonexistent/yaml")
    assert config.execution_mode == "nautilus_trade_fill"
    assert config.execution_mode != "compat_fixed_slippage"


def test_backtest_config_accepts_explicit_execution_mode():
    """BacktestConfig must accept explicit valid execution_mode values."""
    from backend_nautilus.backtest.config import BacktestConfig
    for mode in ("compat_fixed_slippage", "nautilus_trade_fill", "nautilus_l2_fill"):
        config = BacktestConfig(
            strategy_file="/nonexistent/yaml",
            execution_mode=mode,
        )
        assert config.execution_mode == mode


_EXEC_FAIL_MSG = "not implemented"


def test_cli_execution_mode_nautilus_trade_fill_warns_and_runs(tmp_path):
    """B1: nautilus_trade_fill is default — runs without warning even when gates untested."""
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

    out = str(tmp_path / "native_warning_test")
    with _temporary_fidelity_gate_summary(_gate_summary("untested")):
        result = subprocess.run(
            [PYTHON, str(CLI_SCRIPT),
             "--strategy", DIAG_STRATEGY,
             "--from",     TEST_DAY,
             "--to",       TEST_DAY,
             "--max-ticks", "10000",
             "--execution-mode", "nautilus_trade_fill",
             "--output", out],
            capture_output=True, text=True, timeout=300,
            cwd=str(NAUTILUS_ROOT),
        )
    assert result.returncode == 0, result.stderr[-1000:]
    combined = (result.stdout + result.stderr).lower()
    assert "nautilus_trade_fill" in combined
    # B1: no more warning banner for untested gates — native is default
    # --force-native is no longer in output since it's a no-op
    with open(os.path.join(out, "metrics.json"), encoding="utf-8") as f:
        metrics = json.load(f)
    assert metrics["execution_mode"] == "nautilus_trade_fill"
    assert metrics["_source"] == "event_ledger"


def test_cli_native_no_warning_when_gates_passed(tmp_path):
    """Passed fidelity gates suppress native warning while preserving native execution."""
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

    out = str(tmp_path / "native_passed_gates_test")
    with _temporary_fidelity_gate_summary(_gate_summary("passed")):
        result = subprocess.run(
            [PYTHON, str(CLI_SCRIPT),
             "--strategy", DIAG_STRATEGY,
             "--from",     TEST_DAY,
             "--to",       TEST_DAY,
             "--max-ticks", "10000",
             "--execution-mode", "nautilus_trade_fill",
             "--output", out],
            capture_output=True, text=True, timeout=300,
            cwd=str(NAUTILUS_ROOT),
        )
    assert result.returncode == 0, result.stderr[-1000:]
    combined = (result.stdout + result.stderr).lower()
    assert "use --force-native to suppress this warning" not in combined
    with open(os.path.join(out, "metrics.json"), encoding="utf-8") as f:
        metrics = json.load(f)
    assert metrics["execution_mode"] == "nautilus_trade_fill"
    assert metrics["_source"] == "event_ledger"
    assert metrics["gate_status"] == "passed"


def test_cli_execution_mode_nautilus_l2_fill_fails():
    """--execution-mode nautilus_l2_fill must fail with clear error."""
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT),
         "--strategy", DIAG_STRATEGY,
         "--from",     TEST_DAY,
         "--to",       TEST_DAY,
         "--execution-mode", "nautilus_l2_fill"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0, (
        f"nautilus_l2_fill must exit non-zero, got {result.returncode}\n"
        f"stdout: {result.stdout[:500]}"
    )
    combined = (result.stdout + result.stderr).lower()
    assert _EXEC_FAIL_MSG in combined
    assert "nautilus_l2_fill" in combined


def test_cli_execution_mode_invalid_rejected_by_argparse():
    """Invalid execution mode must be rejected by argparse before any run."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT),
         "--strategy", DIAG_STRATEGY,
         "--from",     TEST_DAY,
         "--to",       TEST_DAY,
         "--execution-mode", "invalid_mode_xyz"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0, f"Invalid mode must exit non-zero, got {result.returncode}"
    combined = (result.stdout + result.stderr).lower()
    assert "invalid choice" in combined, (
        f"argparse must reject invalid mode. Got:\n{result.stdout[:500]}\n{result.stderr[:500]}"
    )


def test_cli_help_shows_execution_mode():
    """--help must document --execution-mode."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT), "--help"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, f"--help exited {result.returncode}:\n{result.stderr}"
    assert "--execution-mode" in result.stdout, (
        f"--help missing --execution-mode:\n{result.stdout[:500]}"
    )


def test_cli_execution_mode_compat_runs_normally(tmp_path):
    """--execution-mode compat_fixed_slippage must succeed like the default."""
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

    out = str(tmp_path / "compat_test")
    os.makedirs(out, exist_ok=True)

    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT),
         "--strategy", DIAG_STRATEGY,
         "--from",     TEST_DAY,
         "--to",       TEST_DAY,
         "--execution-mode", "compat_fixed_slippage",
         "--output",   out],
        capture_output=True, text=True, timeout=600,
        cwd=str(NAUTILUS_ROOT),
    )
    assert result.returncode == 0, (
        f"compat_fixed_slippage must exit 0. Got {result.returncode}\n"
        f"STDOUT:\n{result.stdout[-500:]}\nSTDERR:\n{result.stderr[-500:]}"
    )

    # Verify metrics.json includes execution_mode
    metrics_path = os.path.join(out, "metrics.json")
    assert os.path.exists(metrics_path)
    with open(metrics_path, encoding="utf-8") as f:
        m = json.load(f)
    assert m.get("execution_mode") == "compat_fixed_slippage"

    # Verify report.txt includes execution mode line
    report_path = os.path.join(out, "report.txt")
    assert os.path.exists(report_path)
    with open(report_path, encoding="utf-8") as f:
        content = f.read()
    assert "Execution:" in content
    assert "compat_fixed_slippage" in content


def test_cli_execution_mode_does_not_silently_fallback(tmp_path):
    """nautilus_trade_fill must run native and expose event-ledger metadata."""
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

    out = str(tmp_path / "native_no_fallback_test")
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT),
         "--strategy", DIAG_STRATEGY,
         "--from",     TEST_DAY,
         "--to",       TEST_DAY,
         "--max-ticks", "10000",
         "--execution-mode", "nautilus_trade_fill",
         "--force-native",
         "--output", out],
        capture_output=True, text=True, timeout=300,
        cwd=str(NAUTILUS_ROOT),
    )
    assert result.returncode == 0, result.stderr[-1000:]
    with open(os.path.join(out, "metrics.json"), encoding="utf-8") as f:
        metrics = json.load(f)
    assert metrics["execution_mode"] == "nautilus_trade_fill"
    assert metrics["_source"] == "event_ledger"
    assert metrics["native_fills_count"] > 0


def test_cli_help_shows_native_warning_flags():
    """B1: --help documents force-native as no-op; allow-native-experimental removed."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT), "--help"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0
    assert "--force-native" in result.stdout
    # B1: --allow-native-experimental removed
    assert "--allow-native-experimental" not in result.stdout


def test_cli_help_shows_max_ticks():
    """--help must document bounded smoke tick limit."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT), "--help"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0
    assert "--max-ticks" in result.stdout


# ── Native fidelity gate metadata ────────────────────────────────────────────


def test_execution_metadata_untested_gates_warning_allow(tmp_path):
    """Missing gate summary: native runs proceed with untested+EXPERIMENTAL (B1)."""
    from scripts.run_backtest_nautilus import get_gate_status, _native_reconciliation_metadata

    status = get_gate_status(tmp_path / "missing_summary.json")
    assert status["gate_status"] == "untested"
    assert "wall_clock" in status["untested_gates"]
    metadata = _native_reconciliation_metadata(status)
    assert metadata == {
        "gate_status": "untested",
        "failed_gates": [],
        "untested_gates": ["wall_clock", "determinism", "signal_parity", "trade_parity"],
    }


def test_execution_metadata_invalid_json_is_untested(tmp_path):
    """Invalid gate summaries are not authoritative blockers."""
    from scripts.run_backtest_nautilus import get_gate_status

    summary = tmp_path / "fidelity_gates_summary.json"
    summary.write_text("{not json", encoding="utf-8")

    status = get_gate_status(summary)
    assert status["gate_status"] == "untested"
    assert status["failed_gates"] == []
    assert status["untested_gates"] == ["fidelity_gates_summary"]
    assert "error" in status


def test_execution_metadata_legacy_summary_without_env_metadata_is_untested(tmp_path):
    """Old summaries without environment metadata cannot hard-block native mode."""
    from scripts.run_backtest_nautilus import get_gate_status

    summary = tmp_path / "fidelity_gates_summary.json"
    summary.write_text(json.dumps({
        "gate_status": "failed",
        "failed_gates": ["signal_parity"],
        "untested_gates": [],
    }), encoding="utf-8")

    status = get_gate_status(summary)
    assert status["gate_status"] == "untested"
    assert status["failed_gates"] == []
    assert status["untested_gates"] == ["wall_clock", "determinism", "signal_parity", "trade_parity"]
    assert status["warning"] == "summary_missing_environment_metadata"


def test_execution_metadata_wrong_env_summary_is_untested(tmp_path):
    """Non-Nautilus Python summaries are downgraded to untested."""
    from scripts.run_backtest_nautilus import get_gate_status

    summary = tmp_path / "fidelity_gates_summary.json"
    summary.write_text(json.dumps({
        "gate_status": "failed",
        "failed_gates": ["signal_parity"],
        "untested_gates": [],
        "nautilus_trader_available": False,
        "python_executable": "C:/Python/python.exe",
    }), encoding="utf-8")

    status = get_gate_status(summary)
    assert status["gate_status"] == "untested"
    assert status["failed_gates"] == []
    assert status["warning"] == "summary_generated_without_nautilus_trader"
    assert status["python_executable"] == "C:/Python/python.exe"
    assert status["nautilus_trader_available"] is False


def test_execution_metadata_failed_gates_hard_reject(tmp_path):
    """Failed gate summary from Nautilus-capable Python remains hard-reject metadata."""
    from scripts.run_backtest_nautilus import get_gate_status, _native_reconciliation_metadata

    summary = tmp_path / "fidelity_gates_summary.json"
    summary.write_text(json.dumps({
        "gate_status": "failed",
        "failed_gates": ["signal_parity"],
        "untested_gates": [],
        "nautilus_trader_available": True,
        # Fresh timestamp so the freshness guard does not demote to "untested".
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    }), encoding="utf-8")

    status = get_gate_status(summary)
    assert status["gate_status"] == "failed"
    assert status["failed_gates"] == ["signal_parity"]
    assert _native_reconciliation_metadata(status)["failed_gates"] == ["signal_parity"]


def test_execution_metadata_passed_gates_no_warning(tmp_path):
    """Passed gate summary from Nautilus-capable Python is promotion-ready metadata."""
    from scripts.run_backtest_nautilus import get_gate_status, _native_reconciliation_metadata

    summary = tmp_path / "fidelity_gates_summary.json"
    summary.write_text(json.dumps({
        "gate_status": "passed",
        "failed_gates": [],
        "untested_gates": [],
        "nautilus_trader_available": True,
        # Fresh timestamp so the freshness guard does not demote to "untested".
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    }), encoding="utf-8")

    status = get_gate_status(summary)
    assert status["gate_status"] == "passed"
    assert status["failed_gates"] == []
    assert _native_reconciliation_metadata(status) == {
        "gate_status": "passed",
        "failed_gates": [],
        "untested_gates": [],
    }


def test_classify_result_marks_cache_as_screening():
    from scripts.run_backtest_nautilus import RESULT_SCREENING, _classify_result

    assert _classify_result(
        execution_mode="nautilus_trade_fill",
        used_cache=True,
        gate_status={"gate_status": "passed"},
    ) == RESULT_SCREENING


def test_classify_result_marks_fresh_native_passed_as_validated():
    from scripts.run_backtest_nautilus import RESULT_VALIDATED, _classify_result

    assert _classify_result(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status={"gate_status": "passed"},
    ) == RESULT_VALIDATED


def test_classify_result_marks_fresh_native_untested_as_experimental():
    from scripts.run_backtest_nautilus import RESULT_EXPERIMENTAL, _classify_result

    assert _classify_result(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status={"gate_status": "untested"},
    ) == RESULT_EXPERIMENTAL


def test_classify_result_marks_fresh_compat_as_compat():
    # ADR-2: compat_fixed_slippage uses TradeSimulator — must be RESULT_COMPAT, not VALIDATED.
    from scripts.run_backtest_nautilus import RESULT_COMPAT, _classify_result

    assert _classify_result(
        execution_mode="compat_fixed_slippage",
        used_cache=False,
        gate_status={"gate_status": "untested"},
    ) == RESULT_COMPAT


def test_annotate_result_class_writes_metrics_metadata():
    from scripts.run_backtest_nautilus import RESULT_SCREENING, _annotate_result_class

    metrics = {"total_trades": 3}
    gate_status = {"gate_status": "passed", "failed_gates": [], "untested_gates": []}

    _annotate_result_class(
        metrics,
        execution_mode="compat_fixed_slippage",
        used_cache=True,
        cache_source="legacy_indicator_bridge",
        gate_status=gate_status,
    )

    assert metrics["result_class"] == RESULT_SCREENING
    assert metrics["gate_status"] == "passed"
    assert metrics["gate_metadata"] == gate_status
    assert metrics["cache_source"] == "legacy_indicator_bridge"


def test_parse_args_accepts_nautilus_cache_dir_override(monkeypatch):
    """--cache-dir is explicit operator input for Nautilus-native cache mode."""
    from scripts.run_backtest_nautilus import parse_args

    cache_dir = str(Path("C:/tmp/rtb-nautilus-cache"))
    monkeypatch.setattr(sys, "argv", [
        "run_backtest_nautilus.py",
        "--strategy", DIAG_STRATEGY,
        "--from", TEST_DAY,
        "--to", TEST_DAY,
        "--use-nautilus-cache",
        "--cache-dir", cache_dir,
    ])

    args = parse_args()

    assert args.use_nautilus_cache is True
    assert args.cache_dir == cache_dir


def test_cli_rejects_native_execution_with_nautilus_cache_before_writing_outputs(tmp_path):
    """Slice A cache screening only supports compat_fixed_slippage execution mode."""
    # Same real-data gate as this file's other subprocess CLI tests (e.g.
    # test_cli_execution_mode_nautilus_trade_fill_warns_and_runs above): the
    # CLI's own "no aggTrades data available" check runs before this guard
    # can be observed, so on a data-free checkout the subprocess exits for a
    # DIFFERENT (also legitimate) reason than the one this test asserts on.
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

    out = tmp_path / "native_cache_rejected"
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT),
         "--strategy", DIAG_STRATEGY,
         "--from", TEST_DAY,
         "--to", TEST_DAY,
         "--execution-mode", "nautilus_trade_fill",
         "--force-native",
         "--use-nautilus-cache",
         "--cache-dir", str(tmp_path / "cache"),
         "--output", str(out)],
        capture_output=True, text=True, timeout=60,
        cwd=str(NAUTILUS_ROOT),
    )

    combined = (result.stdout + result.stderr).lower()
    assert result.returncode != 0
    assert "nautilus cache" in combined or "nautilus-native cache" in combined
    assert "compat_fixed_slippage" in combined
    assert "nautilus_trade_fill" in combined
    assert not (out / "metrics.json").exists()


# ── Internal strategy guard tests (second safety layer) ──────────────────────

from unittest.mock import MagicMock, patch


def _make_strat_config(execution_mode: str) -> object:
    """Build a YAMLSignalStrategyConfig with given execution_mode and defaults."""
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategyConfig
    from backend_nautilus.registry.adapter import RegistryAdapter
    return YAMLSignalStrategyConfig(
        strategies_dir=str(STRAT_DIR),
        registry=RegistryAdapter(),
        backtest_mode="precise",
        execution_mode=execution_mode,
    )


def test_yaml_strategy_config_default_execution_mode():
    """YAMLSignalStrategyConfig default is compat_fixed_slippage."""
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategyConfig
    from backend_nautilus.registry.adapter import RegistryAdapter
    config = YAMLSignalStrategyConfig(
        strategies_dir=str(STRAT_DIR),
        registry=RegistryAdapter(),
    )
    assert config.execution_mode == "compat_fixed_slippage"


def test_yaml_strategy_config_accepts_explicit_execution_mode():
    """YAMLSignalStrategyConfig must accept explicit valid execution_mode values."""
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategyConfig
    from backend_nautilus.registry.adapter import RegistryAdapter
    for mode in ("compat_fixed_slippage", "nautilus_trade_fill", "nautilus_l2_fill"):
        config = YAMLSignalStrategyConfig(
            strategies_dir=str(STRAT_DIR),
            registry=RegistryAdapter(),
            execution_mode=mode,
        )
        assert config.execution_mode == mode


def test_on_start_compat_mode_creates_trade_simulator():
    """compat_fixed_slippage on_start() creates TradeSimulator (current behavior)."""
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    from backend_nautilus.registry.adapter import RegistryAdapter

    config = _make_strat_config("compat_fixed_slippage")
    strat = YAMLSignalStrategy(config)

    # Mock subscriptions so on_start() doesn't require a Nautilus kernel.
    with patch.object(strat, "subscribe_bars"), \
         patch.object(strat, "subscribe_trade_ticks"), \
         patch("backend_nautilus.signals.yaml_signal_strategy.load_strategies") as mock_load:
        mock_load.return_value = {}
        strat.on_start()

    assert strat._sim is not None, (
        "compat mode must create TradeSimulator in on_start()"
    )


def test_on_start_nautilus_trade_fill_no_simulator():
    """nautilus_trade_fill on_start() succeeds without creating TradeSimulator."""
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    config = _make_strat_config("nautilus_trade_fill")
    strat = YAMLSignalStrategy(config)

    with patch.object(strat, "subscribe_bars"), \
         patch.object(strat, "subscribe_trade_ticks"), \
         patch("backend_nautilus.signals.yaml_signal_strategy.load_strategies") as mock_load:
        mock_load.return_value = {}
        strat.on_start()

    assert strat._sim is None, (
        "nautilus_trade_fill must NOT create TradeSimulator"
    )
    assert strat._exit_manager is not None, (
        "nautilus_trade_fill must create ExitManager for native SL/TP decisions"
    )
    assert strat._bridge is not None, (
        "nautilus_trade_fill must still wire signal evaluation sub-components"
    )
    assert strat._trigger_evaluator is not None, (
        "nautilus_trade_fill must still wire TriggerEvaluator"
    )


def test_on_start_nautilus_l2_fill_raises_not_implemented():
    """nautilus_l2_fill on_start() raises NotImplementedError BEFORE creating sim."""
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    config = _make_strat_config("nautilus_l2_fill")
    strat = YAMLSignalStrategy(config)

    with patch.object(strat, "subscribe_bars"), \
         patch.object(strat, "subscribe_trade_ticks"), \
         patch("backend_nautilus.signals.yaml_signal_strategy.load_strategies") as mock_load:
        mock_load.return_value = {}
        with pytest.raises(NotImplementedError) as exc_info:
            strat.on_start()

    assert "not implemented" in str(exc_info.value).lower()
    assert "nautilus_l2_fill" in str(exc_info.value)
    assert strat._sim is None, (
        "native mode must NOT create TradeSimulator"
    )


def test_native_mode_on_start_does_not_silently_fallback():
    """Native mode on_start() must NOT instantiate TradeSimulator at all."""
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    from backend_nautilus.backtest.simulator import TradeSimulator

    config = _make_strat_config("nautilus_trade_fill")
    strat = YAMLSignalStrategy(config)

    # Patch TradeSimulator at the module level so we can detect if it's
    # ever instantiated during on_start().
    orig_sim_path = "backend_nautilus.signals.yaml_signal_strategy.TradeSimulator"
    with patch.object(strat, "subscribe_bars"), \
         patch.object(strat, "subscribe_trade_ticks"), \
         patch("backend_nautilus.signals.yaml_signal_strategy.load_strategies") as mock_load, \
         patch(orig_sim_path, wraps=TradeSimulator) as mock_sim:
        mock_load.return_value = {}
        strat.on_start()

    # TradeSimulator() must NEVER have been called.
    assert mock_sim.call_count == 0, (
        "Native mode must not instantiate TradeSimulator — "
        "silent fallback would violate fidelity"
    )
    assert strat._sim is None, (
        "Native mode must leave _sim as None — no TradeSimulator"
    )


# ── Native entry submission tests (nautilus_trade_fill first slice) ──────────

from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.models import (
    EvaluationResult,
    Signal,
    SignalCondition,
    SignalType,
    Strategy as SignalStrategy,
    PositionSizeConfig,
    ExitConfig,
)
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy


def _make_wired_native_strategy() -> YAMLSignalStrategy:
    """Build a YAMLSignalStrategy with nautilus_trade_fill execution_mode
    and sub-components wired manually (no Nautilus kernel).
    """
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategyConfig
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.market_mode import MarketModeClassifier
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

    adapter = RegistryAdapter()
    config = YAMLSignalStrategyConfig(
        strategies_dir=str(STRAT_DIR),
        registry=adapter,
        backtest_mode="precise",
        execution_mode="nautilus_trade_fill",
    )
    strat = YAMLSignalStrategy(config)

    strat._bridge = RegistryBridge(adapter, mode="precise")
    mm = MarketModeClassifier(strat._bridge)
    mm._backtest_mode = True
    strat._market_mode = mm

    ce = ContextEvaluator(strat._bridge, mm)
    ce._backtest_mode = True
    strat._context_evaluator = ce

    te = TriggerEvaluator(strat._bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    strat._trigger_evaluator = te
    strat._freshness_tracker = None

    return strat


def _make_wired_compat_strategy() -> YAMLSignalStrategy:
    """Build a YAMLSignalStrategy with compat_fixed_slippage execution_mode
    and sub-components and TradeSimulator wired manually (no Nautilus kernel).
    """
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategyConfig
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.market_mode import MarketModeClassifier
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.signals.exit_manager import ExitManager
    from backend_nautilus.backtest.simulator import TradeSimulator
    from backend_nautilus.backtest.config import BacktestConfig

    adapter = RegistryAdapter()
    config = YAMLSignalStrategyConfig(
        strategies_dir=str(STRAT_DIR),
        registry=adapter,
        backtest_mode="precise",
        execution_mode="compat_fixed_slippage",
    )
    strat = YAMLSignalStrategy(config)

    strat._bridge = RegistryBridge(adapter, mode="precise")
    mm = MarketModeClassifier(strat._bridge)
    mm._backtest_mode = True
    strat._market_mode = mm

    ce = ContextEvaluator(strat._bridge, mm)
    ce._backtest_mode = True
    strat._context_evaluator = ce

    te = TriggerEvaluator(strat._bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    strat._trigger_evaluator = te
    strat._freshness_tracker = None

    bt_config = BacktestConfig(strategy_file="")
    strat._sim = TradeSimulator(bt_config)
    strat._exit_manager = ExitManager(registry=strat._bridge, freshness_tracker=None)
    strat._exit_manager._backtest_mode = True

    return strat


def _make_minimal_long_strategy() -> SignalStrategy:
    """Return a minimal strategy that always triggers LONG.

    Uses one required condition (price > 0) that is always true in test setups.
    """
    return SignalStrategy(
        name="test_native_long",
        version="1.0",
        description="native entry test",
        direction="LONG",
        enabled=True,
        required_conditions=[
            SignalCondition(
                module="general",
                indicator="ohlcv_close",
                operator=">",
                value=0,
                description="price always > 0 in test",
            )
        ],
        optional_conditions=None,
        position_size=PositionSizeConfig(base_pct=5.0, max_pct=10.0),
        allowed_market_modes=["RANGE", "TRENDING_BULLISH", "TRENDING_BEARISH", "TRANSITION"],
        cooldown_seconds=0,
        max_daily_trades=100,
        exit_config=ExitConfig(),
    )


def _make_minimal_short_strategy() -> SignalStrategy:
    """Return a minimal strategy that always triggers SHORT.

    Uses one required condition (price > 0) that is always true in test setups.
    """
    return SignalStrategy(
        name="test_native_short",
        version="1.0",
        description="native entry test",
        direction="SHORT",
        enabled=True,
        required_conditions=[
            SignalCondition(
                module="general",
                indicator="ohlcv_close",
                operator=">",
                value=0,
                description="price always > 0 in test",
            )
        ],
        optional_conditions=None,
        position_size=PositionSizeConfig(base_pct=5.0, max_pct=10.0),
        allowed_market_modes=["RANGE", "TRENDING_BULLISH", "TRENDING_BEARISH", "TRANSITION"],
        cooldown_seconds=0,
        max_daily_trades=100,
        exit_config=ExitConfig(),
    )


def _make_valid_context(now_ms: float) -> ContextState:
    """Return a valid ContextState for now_ms."""
    ctx = ContextState()
    ctx.evaluated_at = now_ms
    ctx.valid_until = now_ms + 4 * 3600 * 1000
    ctx.market_mode = "RANGE"
    ctx.long_context_allowed = True
    ctx.short_context_allowed = True
    return ctx


def test_native_mode_long_signal_submits_entry():
    """A LONG signal in native mode must call _submit_native_entry."""
    strat = _make_wired_native_strategy()
    strat._strategies = {"test_native_long": _make_minimal_long_strategy()}
    strat._bridge._adapter.set("ohlcv_close", 50000.0)

    now_ms: float = 1_000_000.0
    strat._context = _make_valid_context(now_ms)

    submit_calls = []
    with patch.object(strat, "_submit_native_entry") as mock_submit:
        # D1: _submit_native_entry now returns True on an ACCEPTED entry; the
        # signal/daily/cooldown consumption is gated on that return. Return True
        # so this exercises the accepted path (the mock append itself returns
        # None → would be treated as a REFUSED entry and no signal booked).
        mock_submit.side_effect = lambda sig, price, ts: (
            submit_calls.append((sig.type, price, ts)) or True
        )
        strat._evaluate(now_ms)

    assert len(submit_calls) == 1, (
        f"Expected 1 _submit_native_entry call for LONG signal, got {len(submit_calls)}"
    )
    sig_type, price, ts = submit_calls[0]
    assert sig_type == SignalType.LONG, f"Expected LONG signal, got {sig_type}"
    assert price == 50000.0, f"Expected price 50000.0, got {price}"
    assert strat._current_position is not None, (
        "Native entry must set _current_position for position gate"
    )
    assert len(strat.signals) == 1, "Expected 1 signal emitted"


def test_native_mode_short_signal_submits_entry():
    """A SHORT signal in native mode must call _submit_native_entry."""
    strat = _make_wired_native_strategy()
    strat._strategies = {"test_native_short": _make_minimal_short_strategy()}
    strat._bridge._adapter.set("ohlcv_close", 50000.0)

    now_ms: float = 1_000_000.0
    strat._context = _make_valid_context(now_ms)

    submit_calls = []
    with patch.object(strat, "_submit_native_entry") as mock_submit:
        # D1: return True so the entry counts as ACCEPTED (see LONG test note).
        mock_submit.side_effect = lambda sig, price, ts: (
            submit_calls.append((sig.type, price, ts)) or True
        )
        strat._evaluate(now_ms)

    assert len(submit_calls) == 1, (
        f"Expected 1 _submit_native_entry call for SHORT signal, got {len(submit_calls)}"
    )
    sig_type, price, ts = submit_calls[0]
    assert sig_type == SignalType.SHORT, f"Expected SHORT signal, got {sig_type}"


def test_native_mode_position_gate_blocks_second_entry():
    """Once a native entry opens a position, subsequent signals must be blocked (FR-POS-1)."""
    strat = _make_wired_native_strategy()
    strat._strategies = {"test_native_long": _make_minimal_long_strategy()}
    strat._bridge._adapter.set("ohlcv_close", 50000.0)

    now_ms: float = 1_000_000.0
    strat._context = _make_valid_context(now_ms)

    submit_calls = []
    with patch.object(strat, "_submit_native_entry") as mock_submit:
        # D1: return True so the first entry is ACCEPTED and opens the position
        # gate; the second entry must then be blocked by _current_position.
        mock_submit.side_effect = lambda sig, price, ts: (submit_calls.append(1) or True)

        # First evaluation — should submit one entry
        strat._evaluate(now_ms)
        assert len(submit_calls) == 1

        # Second evaluation — position gate must block
        strat._evaluate(now_ms + 300_000)  # +5 min later
        assert len(submit_calls) == 1, (
            "Position gate must block second entry while _current_position is open"
        )


def test_compat_mode_uses_simulator_path():
    """Compat mode must still call _sim.on_signal() for entries."""
    strat = _make_wired_compat_strategy()
    strat._strategies = {"test_native_long": _make_minimal_long_strategy()}
    strat._bridge._adapter.set("ohlcv_close", 50000.0)

    now_ms: float = 1_000_000.0
    strat._context = _make_valid_context(now_ms)

    with patch.object(strat._sim, "on_signal") as mock_on_signal:
        strat._evaluate(now_ms)
        assert mock_on_signal.called, (
            "Compat mode MUST call TradeSimulator.on_signal()"
        )
        assert len(strat.signals) == 1, "Expected 1 signal emitted"


def test_native_mode_does_not_use_simulator_path():
    """Native mode must NOT call _sim.on_signal() — uses _submit_native_entry instead."""
    strat = _make_wired_native_strategy()
    strat._strategies = {"test_native_long": _make_minimal_long_strategy()}
    strat._bridge._adapter.set("ohlcv_close", 50000.0)

    now_ms: float = 1_000_000.0
    strat._context = _make_valid_context(now_ms)

    with patch.object(strat, "_submit_native_entry") as mock_submit:
        strat._evaluate(now_ms)
        assert mock_submit.called, (
            "Native mode must call _submit_native_entry instead of TradeSimulator"
        )
        assert len(strat.signals) == 1, "Expected 1 signal emitted"


def test_nautilus_l2_fill_on_start_still_raises():
    """nautilus_l2_fill on_start() must still raise NotImplementedError."""
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    config = _make_strat_config("nautilus_l2_fill")
    strat = YAMLSignalStrategy(config)

    with patch.object(strat, "subscribe_bars"), \
         patch.object(strat, "subscribe_trade_ticks"), \
         patch("backend_nautilus.signals.yaml_signal_strategy.load_strategies") as mock_load:
        mock_load.return_value = {}
        with pytest.raises(NotImplementedError) as exc_info:
            strat.on_start()

    assert "not implemented" in str(exc_info.value).lower()
    assert "nautilus_l2_fill" in str(exc_info.value)
    assert strat._sim is None, "l2 mode must NOT create TradeSimulator"


# ── Native event ledger tests (nautilus_trade_fill second slice) ─────────────

def test_native_order_filled_records_ledger_without_simulator():
    """OrderFilled event must create native ledger rows without TradeSimulator."""
    from types import SimpleNamespace

    strat = _make_wired_native_strategy()
    assert strat._sim is None

    event = SimpleNamespace(
        ts_event=1_700_000_000_000_000_000,
        client_order_id="C-1",
        order_id="O-1",
        position_id="P-1",
        order_side="BUY",
        last_px=50_000.0,
        last_qty=0.001,
        commission=0.01,
        instrument_id="BTCUSDT-PERP.BINANCE",
    )

    strat.on_order_filled(event)

    assert len(strat.native_order_events) == 1
    assert strat.native_order_events[0]["event_type"] == "order_filled"
    assert strat.native_order_events[0]["price"] == 50_000.0
    assert strat.native_order_events[0]["quantity"] == 0.001
    assert len(strat.native_trade_history) == 1
    assert strat.native_trade_history[0]["status"] == "OPEN"
    assert strat.native_trade_history[0]["entry_price"] == 50_000.0
    assert strat._native_open_trade is strat.native_trade_history[0]


def test_native_position_events_update_and_close_ledger():
    """PositionOpened/Closed events must update and close the native ledger row."""
    from types import SimpleNamespace

    strat = _make_wired_native_strategy()
    strat.on_order_filled(SimpleNamespace(
        ts_event=1_000,
        client_order_id="C-1",
        order_id="O-1",
        position_id="P-1",
        order_side="BUY",
        last_px=50_000.0,
        last_qty=0.001,
    ))

    strat.on_position_opened(SimpleNamespace(
        ts_event=1_100,
        position_id="P-1",
        avg_px_open=50_000.0,
    ))
    assert len(strat.native_position_events) == 1
    assert strat.native_trade_history[0]["position_id"] == "P-1"
    assert strat.native_trade_history[0]["status"] == "OPEN"

    strat.on_position_changed(SimpleNamespace(
        ts_event=1_500,
        position_id="P-1",
        signed_qty=0.0005,
    ))
    assert len(strat.native_position_events) == 2
    assert strat.native_position_events[-1]["event_type"] == "position_changed"

    strat.on_position_closed(SimpleNamespace(
        ts_event=2_000,
        position_id="P-1",
        avg_px_close=50_100.0,
        realized_pnl=0.10,
    ))

    assert len(strat.native_position_events) == 3
    trade = strat.native_trade_history[0]
    assert trade["status"] == "CLOSED"
    assert trade["exit_time"] == 2_000
    assert trade["exit_price"] == 50_100.0
    assert trade["realized_pnl"] == 0.10
    assert strat._native_open_trade is None


def test_native_event_ledger_is_separate_from_compat_trade_history():
    """Native event ledger must not populate or require TradeSimulator state."""
    from types import SimpleNamespace

    strat = _make_wired_native_strategy()
    assert strat._sim is None

    strat.on_order_filled(SimpleNamespace(
        ts_event=1_000,
        client_order_id="C-1",
        order_id="O-1",
        position_id="P-1",
        side="SELL",
        price=49_900.0,
        quantity=0.002,
    ))

    assert len(strat.native_trade_history) == 1
    assert strat.native_trade_history[0]["entry_side"] == "SELL"
    assert not hasattr(strat, "trade_history"), (
        "Native ledger must stay explicit; do not masquerade as compat simulator history"
    )


def test_native_trade_fill_kernel_emits_fill_events_to_yaml_ledger():
    """BacktestEngine must deliver native OrderFilled/Position events to YAML ledger.

    This is the first kernel-backed proof for nautilus_trade_fill. It does NOT
    enable CLI native metrics yet; it only proves Strategy.submit_order →
    SimulatedExchange → callbacks reaches YAMLSignalStrategy's native ledger.
    """
    from decimal import Decimal

    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.models import Signal, SignalType
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        YAMLSignalStrategyConfig,
    )
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    instrument = make_instrument()

    class OneShotNativeEntryStrategy(YAMLSignalStrategy):
        """Submit one native LONG on the first tick; inherited callbacks record fills."""

        def __init__(self, config):
            super().__init__(config)
            self.submitted = False

        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            if self.submitted:
                return
            self.submitted = True
            self._submit_native_entry(
                Signal(
                    type=SignalType.LONG,
                    strategy_name="kernel_native_smoke",
                    timestamp=tick.ts_event // 1_000_000,
                    price=float(tick.price),
                ),
                price=float(tick.price),
                now_ms=tick.ts_event // 1_000_000,
            )

    strategy = OneShotNativeEntryStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir=str(STRAT_DIR),
            registry=RegistryAdapter(),
            execution_mode="nautilus_trade_fill",
            strategy_name=DIAG_STRATEGY,
        )
    )

    engine = BacktestEngine(
        BacktestEngineConfig(
            trader_id=TraderId("RTB-NATIVE-LEDGER-TEST"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    # G1 fix: production fill-model kwargs (bar_execution=False,
    # trade_execution=True) — see backend_nautilus/tests/_venue_helpers.py.
    # This engine is fed only TradeTicks (no Bars), so the flip is a no-op
    # here in practice; applied for consistency with the other native
    # fidelity engines.
    add_fidelity_venue(
        engine,
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(500, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)
    engine.add_strategy(strategy)

    ticks = [
        TradeTick(
            instrument_id=instrument.id,
            price=instrument.make_price(50_000.0),
            size=instrument.make_qty(0.01),
            aggressor_side=AggressorSide.BUYER,
            trade_id=TradeId("KERNEL-T1"),
            ts_event=1_700_000_000_000_000_000,
            ts_init=1_700_000_000_000_000_000,
        ),
        TradeTick(
            instrument_id=instrument.id,
            price=instrument.make_price(50_001.0),
            size=instrument.make_qty(0.01),
            aggressor_side=AggressorSide.BUYER,
            trade_id=TradeId("KERNEL-T2"),
            ts_event=1_700_000_001_000_000_000,
            ts_init=1_700_000_001_000_000_000,
        ),
    ]

    engine.add_data(ticks)
    engine.run()
    engine.end()

    assert strategy.submitted is True
    assert strategy._sim is None, "Native kernel path must not create TradeSimulator"
    assert len(strategy.native_order_events) >= 1, (
        "Expected Nautilus OrderFilled callback to populate native_order_events"
    )
    assert len(strategy.native_position_events) >= 1, (
        "Expected Nautilus position callback to populate native_position_events"
    )
    assert len(strategy.native_trade_history) >= 1
    assert strategy.native_trade_history[0]["entry_price"] is not None
    assert strategy.native_trade_history[0]["source"] == "nautilus_order_filled"


def test_native_trade_fill_kernel_can_close_position_into_ledger():
    """Kernel-backed native path must record CLOSED trade after close_all_positions."""
    from decimal import Decimal

    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.models import Signal, SignalType
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        YAMLSignalStrategyConfig,
    )
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    instrument = make_instrument()

    class OpenThenCloseNativeStrategy(YAMLSignalStrategy):
        """Open on first tick, request close after native ledger sees open fill."""

        def __init__(self, config):
            super().__init__(config)
            self.submitted = False
            self.close_requested = False

        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            if not self.submitted:
                self.submitted = True
                self._submit_native_entry(
                    Signal(
                        type=SignalType.LONG,
                        strategy_name="kernel_native_close_smoke",
                        timestamp=tick.ts_event // 1_000_000,
                        price=float(tick.price),
                    ),
                    price=float(tick.price),
                    now_ms=tick.ts_event // 1_000_000,
                )
                return

            if self.native_trade_history and not self.close_requested:
                self.close_requested = True
                self.close_all_positions(self._instrument_id)

    strategy = OpenThenCloseNativeStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir=str(STRAT_DIR),
            registry=RegistryAdapter(),
            execution_mode="nautilus_trade_fill",
            strategy_name=DIAG_STRATEGY,
        )
    )

    engine = BacktestEngine(
        BacktestEngineConfig(
            trader_id=TraderId("RTB-NATIVE-CLOSE-TEST"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    # G1 fix: production fill-model kwargs — see backend_nautilus/tests/_venue_helpers.py.
    add_fidelity_venue(
        engine,
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(500, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)
    engine.add_strategy(strategy)

    ticks = []
    base_ns = 1_700_000_100_000_000_000
    for i, price in enumerate([50_000.0, 50_050.0, 50_100.0, 50_150.0]):
        ts_ns = base_ns + i * 1_000_000_000
        ticks.append(
            TradeTick(
                instrument_id=instrument.id,
                price=instrument.make_price(price),
                size=instrument.make_qty(0.01),
                aggressor_side=AggressorSide.BUYER,
                trade_id=TradeId(f"KERNEL-CLOSE-{i}"),
                ts_event=ts_ns,
                ts_init=ts_ns,
            )
        )

    engine.add_data(ticks)
    engine.run()
    engine.end()

    assert strategy.submitted is True
    assert strategy.close_requested is True
    assert strategy._sim is None
    assert len(strategy.native_order_events) >= 2, (
        "Expected entry and exit OrderFilled events in native_order_events"
    )
    assert len(strategy.native_position_events) >= 2
    assert len(strategy.native_trade_history) >= 1
    trade = strategy.native_trade_history[0]
    assert trade["status"] == "CLOSED"
    assert trade["exit_time"] is not None
    assert trade["exit_source"] == "nautilus_position_closed"
    assert "realized_pnl" in trade


def test_native_trades_for_metrics_exports_closed_trade_shape():
    """native_trades_for_metrics returns report-friendly closed trade dicts."""
    from types import SimpleNamespace

    strat = _make_wired_native_strategy()
    strat.on_order_filled(SimpleNamespace(
        ts_event=1_000_000_000,
        client_order_id="C-1",
        order_id="O-1",
        position_id="P-1",
        order_side="BUY",
        last_px=50_000.0,
        last_qty=0.002,
    ))
    strat.on_position_closed(SimpleNamespace(
        ts_event=4_000_000_000,
        position_id="P-1",
        avg_px_close=50_100.0,
        realized_pnl=0.20,
    ))

    trades = strat.native_trades_for_metrics()

    assert len(trades) == 1
    trade = trades[0]
    assert trade["direction"] == "LONG"
    assert trade["entry_time"] == 1_000_000_000
    assert trade["entry_price"] == 50_000.0
    assert trade["exit_time"] == 4_000_000_000
    assert trade["exit_price"] == 50_100.0
    assert trade["pnl_net"] == 0.20
    assert trade["duration_seconds"] == pytest.approx(3.0)
    assert trade["position_size_usdt"] == pytest.approx(100.0)
    assert trade["status"] == "CLOSED"


def test_native_trades_for_metrics_prefers_logical_exit_reason():
    """Native export should preserve ExitManager's logical exit reason."""
    from types import SimpleNamespace
    from backend_nautilus.signals.exit_manager import ExitSignal

    strat = _make_wired_native_strategy()
    strat.on_order_filled(SimpleNamespace(
        ts_event=1_000_000_000,
        client_order_id="C-1",
        order_id="O-1",
        position_id="P-1",
        order_side="BUY",
        last_px=50_000.0,
        last_qty=0.002,
    ))

    with patch.object(strat, "close_all_positions") as mock_close:
        strat._submit_native_exit(
            ExitSignal(reason="take_profit_1", exit_price=50_100.0, close_pct=100.0),
            price=50_100.0,
            now_ms=4_000,
        )
        assert mock_close.called

    strat.on_position_closed(SimpleNamespace(
        ts_event=4_000_000_000,
        position_id="P-1",
        avg_px_close=50_100.0,
        realized_pnl=0.20,
    ))

    trades = strat.native_trades_for_metrics()
    assert trades[0]["exit_reason"] == "take_profit_1"


def test_native_trades_for_metrics_exports_entry_and_exit_fees():
    """Native export should include commissions from entry/exit OrderFilled events."""
    from types import SimpleNamespace

    strat = _make_wired_native_strategy()
    strat.on_order_filled(SimpleNamespace(
        ts_event=1_000_000_000,
        client_order_id="C-ENTRY",
        order_id="O-ENTRY",
        position_id="P-1",
        order_side="BUY",
        last_px=50_000.0,
        last_qty=0.002,
        commission="0.055 USDT",
    ))
    strat.on_order_filled(SimpleNamespace(
        ts_event=4_000_000_000,
        client_order_id="C-EXIT",
        order_id="O-EXIT",
        position_id="P-1",
        order_side="SELL",
        last_px=50_100.0,
        last_qty=0.002,
        commission="0.056 USDT",
    ))
    strat.on_position_closed(SimpleNamespace(
        ts_event=4_000_000_000,
        position_id="P-1",
        avg_px_close=50_100.0,
        realized_pnl=0.20,
    ))

    # Fees are exported as raw float values (percent magnitude, e.g. 0.055),
    # NOT as unit-tagged strings. The Nautilus commission "0.055 USDT" is parsed
    # to its numeric value via _native_float.
    trade = strat.native_trades_for_metrics()[0]
    assert trade["entry_fee"] == pytest.approx(0.055)
    assert trade["exit_fee"] == pytest.approx(0.056)


def test_native_trades_for_metrics_exports_intended_prices_and_fill_deltas():
    """Native export should include intended prices to diagnose fill/slippage deltas."""
    from types import SimpleNamespace
    from backend_nautilus.signals.exit_manager import ExitSignal
    from backend_nautilus.signals.models import Signal, SignalType

    strat = _make_wired_native_strategy()
    strat._pending_native_entry = {
        "strategy_name": "native_delta_test",
        "intended_price": 50_000.0,
        "intended_time": 1_000,
        "convergence_score": 2,
        "market_mode": "RANGE",
    }
    strat.on_order_filled(SimpleNamespace(
        ts_event=1_000_000_000,
        client_order_id="C-ENTRY",
        order_id="O-ENTRY",
        position_id="P-1",
        order_side="BUY",
        last_px=50_010.0,
        last_qty=0.002,
    ))

    with patch.object(strat, "close_all_positions"):
        strat._submit_native_exit(
            ExitSignal(reason="take_profit_1", exit_price=50_100.0, close_pct=100.0),
            price=50_095.0,
            now_ms=4_000,
        )
    strat.on_order_filled(SimpleNamespace(
        ts_event=4_000_000_000,
        client_order_id="C-EXIT",
        order_id="O-EXIT",
        position_id="P-1",
        order_side="SELL",
        last_px=50_090.0,
        last_qty=0.002,
    ))
    strat.on_position_closed(SimpleNamespace(
        ts_event=4_000_000_000,
        position_id="P-1",
        avg_px_close=50_090.0,
        realized_pnl=0.10,
    ))

    trade = strat.native_trades_for_metrics()[0]
    assert trade["entry_intended_price"] == 50_000.0
    assert trade["entry_fill_delta"] == pytest.approx(10.0)
    assert trade["exit_intended_price"] == 50_095.0
    assert trade["exit_fill_delta"] == pytest.approx(-5.0)


def test_native_trades_for_metrics_exports_open_trade_without_fake_pnl():
    """Open native trades must export without fake exit/PnL values."""
    from types import SimpleNamespace

    strat = _make_wired_native_strategy()
    strat.on_order_filled(SimpleNamespace(
        ts_event=1_000_000_000,
        client_order_id="C-1",
        order_id="O-1",
        position_id="P-1",
        order_side="SELL",
        last_px=49_000.0,
        last_qty=0.001,
    ))

    trades = strat.native_trades_for_metrics()

    assert len(trades) == 1
    trade = trades[0]
    assert trade["direction"] == "SHORT"
    assert trade["exit_time"] is None
    assert trade["exit_price"] is None
    assert trade["pnl_net"] is None
    assert trade["duration_seconds"] is None
    assert trade["position_size_usdt"] == pytest.approx(49.0)
    assert trade["status"] == "OPEN"


def test_native_direction_from_side_handles_nautilus_enum_values():
    """Direction parser must handle enum strings and numeric OrderSide values."""
    from nautilus_trader.model.enums import OrderSide
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    assert YAMLSignalStrategy._native_direction_from_side("BUY") == "LONG"
    assert YAMLSignalStrategy._native_direction_from_side("OrderSide.BUY") == "LONG"
    assert YAMLSignalStrategy._native_direction_from_side(OrderSide.BUY) == "LONG"
    assert YAMLSignalStrategy._native_direction_from_side(1) == "LONG"

    assert YAMLSignalStrategy._native_direction_from_side("SELL") == "SHORT"
    assert YAMLSignalStrategy._native_direction_from_side("OrderSide.SELL") == "SHORT"
    assert YAMLSignalStrategy._native_direction_from_side(OrderSide.SELL) == "SHORT"
    assert YAMLSignalStrategy._native_direction_from_side(2) == "SHORT"


def test_native_entry_quantity_uses_signal_percent_sizing():
    """Native quantity mirrors compat percent sizing: capital * pct * leverage / price."""
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.signals.models import Signal, SignalType
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategyConfig, YAMLSignalStrategy
    from backend_nautilus.registry.adapter import RegistryAdapter

    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5, max_position_size_pct=50.0)
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(STRAT_DIR),
        registry=RegistryAdapter(),
        backtest_config=cfg,
        execution_mode="nautilus_trade_fill",
    ))
    sig = Signal(
        type=SignalType.LONG,
        strategy_name="sizing_pct",
        timestamp=0,
        price=50_000.0,
        position_size_pct=10.0,
        sizing_mode="convergence",
    )

    assert strat._native_entry_quantity(sig, 50_000.0) == pytest.approx(0.01)


def test_native_entry_quantity_uses_fixed_usd_signal_sizing():
    """Native quantity mirrors compat fixed_usd signal sizing."""
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.signals.models import Signal, SignalType
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategyConfig, YAMLSignalStrategy
    from backend_nautilus.registry.adapter import RegistryAdapter

    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=3)
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(STRAT_DIR),
        registry=RegistryAdapter(),
        backtest_config=cfg,
        execution_mode="nautilus_trade_fill",
    ))
    sig = Signal(
        type=SignalType.LONG,
        strategy_name="sizing_fixed",
        timestamp=0,
        price=30_000.0,
        sizing_mode="fixed_usd",
        fixed_usd_amount=200.0,
    )

    assert strat._native_entry_quantity(sig, 30_000.0) == pytest.approx(0.02)


def test_native_entry_quantity_honors_config_fixed_usd_override():
    """Native quantity mirrors compat config fixed_usd override."""
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.signals.models import Signal, SignalType
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategyConfig, YAMLSignalStrategy
    from backend_nautilus.registry.adapter import RegistryAdapter

    cfg = BacktestConfig(
        strategy_file="",
        initial_capital=500.0,
        leverage=4,
        sizing_mode_override="fixed_usd",
        fixed_usd_amount_override=100.0,
    )
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(STRAT_DIR),
        registry=RegistryAdapter(),
        backtest_config=cfg,
        execution_mode="nautilus_trade_fill",
    ))
    sig = Signal(
        type=SignalType.LONG,
        strategy_name="sizing_override",
        timestamp=0,
        price=40_000.0,
        position_size_pct=99.0,
    )

    assert strat._native_entry_quantity(sig, 40_000.0) == pytest.approx(0.01)


# ── COMPAT/non-VALIDATED depth-drop guard (PR4, B4) ──────────────────────────
#
# `dependency_plan_active = (planner_mode != COMPAT and validation_status ==
# VALIDATED)` drives `actor_plan=plan if dependency_plan_active else None`
# (see run_backtest_nautilus.py ~:1324/1601). When `actor_plan=None`, the
# engine builds the FULL canonical actor set MINUS depth — depth actors
# (DepthSnapshotActor/WallActor/StackingActor/ExhaustionActor) are opt-in
# ONLY via an explicit actor_plan (engine_runner.py ~:997-1080). So a
# depth-referencing strategy run in `--planner-mode compat` (or with a
# non-VALIDATED plan) silently loses its depth feed with no signal at all —
# `dom_*`/wall/stacking/exhaustion registry keys stay None for the whole run.
# `_abort_if_compat_drops_depth` fails fast, consistent with A1's
# depth-aware activation and the existing B5 cache guard.

_COMPAT_DEPTH_STRATEGY_NAME = "compat_guard_depth_probe"
_COMPAT_DEPTH_STRATEGY_YAML = """\
name: "Compat_Guard_Depth_Probe"
version: "2.0"
description: "Test-only strategy — proves the COMPAT depth-drop guard aborts (PR4 B4)."
direction: "LONG"
enabled: true
primary_timeframe: "5m"
cooldown_seconds: 300
max_daily_trades: 10

stop_loss:
  type: "fixed_pct"
  value: 0.5

required_conditions:
  - module: "depth"
    indicator: "dom_mid_price"
    operator: ">"
    value: 0
    description: "COMPAT guard probe — requires DepthSnapshotActor in the plan"
"""

_COMPAT_NON_DEPTH_STRATEGY_NAME = "compat_guard_non_depth_control"
_COMPAT_NON_DEPTH_STRATEGY_YAML = """\
name: "Compat_Guard_Non_Depth_Control"
version: "2.0"
description: "Test-only control strategy — COMPAT depth-drop guard must never fire for it."
direction: "LONG"
enabled: true
primary_timeframe: "5m"
cooldown_seconds: 300
max_daily_trades: 10

stop_loss:
  type: "fixed_pct"
  value: 0.5

required_conditions:
  - module: "general"
    indicator: "ohlcv_close"
    operator: ">"
    value: 0
    description: "Harmless always-supported condition"
"""


def _build_compat_guard_plan(tmp_path: Path, yaml_name: str, yaml_text: str, planner_mode):
    from backend_nautilus.backtest.actor_planner import plan_for_strategies
    from backend_nautilus.signals.strategy_loader import load_strategies

    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir(parents=True, exist_ok=True)
    (strategies_dir / f"{yaml_name}.yaml").write_text(yaml_text, encoding="utf-8")
    loaded = load_strategies(str(strategies_dir), strategy_name=yaml_name)
    return plan_for_strategies(loaded.values(), mode="precise", planner_mode=planner_mode)


class TestCompatDepthDropGuard:
    """Task 4.1 (RED) / 4.2 (GREEN) — fail-fast when COMPAT/non-VALIDATED would
    silently drop depth actors instead of building them."""

    def test_compat_mode_with_depth_plan_aborts_before_evaluation(self, tmp_path, capsys):
        from backend_nautilus.backtest.actor_planner import PlannerMode
        from scripts.run_backtest_nautilus import _abort_if_compat_drops_depth

        plan = _build_compat_guard_plan(
            tmp_path, _COMPAT_DEPTH_STRATEGY_NAME, _COMPAT_DEPTH_STRATEGY_YAML,
            planner_mode=PlannerMode.COMPAT,
        )
        assert bool(plan.actor_trust_tiers), (
            f"Expected a depth actor trust tier, got: {plan.actor_trust_tiers}"
        )
        # Mirrors the production predicate at run_backtest_nautilus.py ~:1324.
        dependency_plan_active = (
            PlannerMode.COMPAT != PlannerMode.COMPAT and plan.validation_status == "VALIDATED"
        )
        assert dependency_plan_active is False

        with pytest.raises(SystemExit) as exc_info:
            _abort_if_compat_drops_depth(plan, dependency_plan_active)

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "--planner-mode compat" in captured.out or "compat" in captured.out.lower()
        assert "DepthSnapshotActor" in captured.out

    def test_dependency_plan_active_with_depth_plan_is_unaffected(self, tmp_path):
        """When the dependency plan IS the one driving actor construction
        (planner not COMPAT, validation_status VALIDATED), depth actors are
        built normally — the guard must never fire."""
        from backend_nautilus.backtest.actor_planner import PlannerMode
        from scripts.run_backtest_nautilus import _abort_if_compat_drops_depth

        plan = _build_compat_guard_plan(
            tmp_path, _COMPAT_DEPTH_STRATEGY_NAME, _COMPAT_DEPTH_STRATEGY_YAML,
            planner_mode=PlannerMode.WARN,
        )
        assert bool(plan.actor_trust_tiers)
        dependency_plan_active = (
            PlannerMode.WARN != PlannerMode.COMPAT and plan.validation_status == "VALIDATED"
        )
        assert dependency_plan_active is True

        # Must not raise.
        _abort_if_compat_drops_depth(plan, dependency_plan_active)

    def test_compat_mode_without_depth_plan_is_unaffected(self, tmp_path):
        from backend_nautilus.backtest.actor_planner import PlannerMode
        from scripts.run_backtest_nautilus import _abort_if_compat_drops_depth

        plan = _build_compat_guard_plan(
            tmp_path, _COMPAT_NON_DEPTH_STRATEGY_NAME, _COMPAT_NON_DEPTH_STRATEGY_YAML,
            planner_mode=PlannerMode.COMPAT,
        )
        # Assert on the DEPTH-only subset (`depth_actor_trust_tiers`) — the exact
        # predicate the guard uses — not the general `actor_trust_tiers`. A non-depth
        # strategy still pulls the canonical ChangepointActor, which is SCREENING-tier
        # for promotion-honesty but is NOT a depth actor, so `actor_trust_tiers` is no
        # longer empty. What matters here is that NO depth actor is present, hence the
        # guard has nothing to drop and must never fire.
        assert not plan.depth_actor_trust_tiers
        dependency_plan_active = False

        # Must not raise — no depth to drop.
        _abort_if_compat_drops_depth(plan, dependency_plan_active)
