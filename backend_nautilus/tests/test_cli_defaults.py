"""TDD: CLI default is nautilus_trade_fill and --allow-native-experimental is removed (B1)."""
import sys
import os
from pathlib import Path

import pytest

# Ensure script path is importable
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SCRIPTS_DIR = os.path.join(_PROJECT_ROOT, "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
if _NAUTILUS_ROOT not in sys.path:
    sys.path.insert(0, _NAUTILUS_ROOT)


def test_cli_defaults_to_nautilus_trade_fill():
    """1.4 spec: GIVEN no --execution-mode, THEN defaults to nautilus_trade_fill."""
    from run_backtest_nautilus import _parse_args

    args = _parse_args(
        ["--strategy", "test_strategy", "--from", "2026-03-10", "--to", "2026-03-10"]
    )
    assert (
        args.execution_mode == "nautilus_trade_fill"
    ), f"Expected nautilus_trade_fill as default, got {args.execution_mode}"


def test_cli_rejects_allow_native_experimental():
    """1.4 spec: GIVEN --allow-native-experimental, THEN parser rejects as unknown."""
    from run_backtest_nautilus import _parse_args

    with pytest.raises(SystemExit):
        _parse_args(
            [
                "--strategy",
                "test",
                "--from",
                "2026-03-10",
                "--to",
                "2026-03-10",
                "--allow-native-experimental",
            ]
        )


def test_cli_explicit_compat_fallback():
    """Compat mode remains selectable as explicit --execution-mode."""
    from run_backtest_nautilus import _parse_args

    args = _parse_args(
        [
            "--strategy",
            "test",
            "--from",
            "2026-03-10",
            "--to",
            "2026-03-10",
            "--execution-mode",
            "compat_fixed_slippage",
        ]
    )
    assert args.execution_mode == "compat_fixed_slippage"


def test_cli_force_native_accepts_no_error():
    """--force-native is accepted (it's just a flag, not removed — unlike the tasks
    spec which originally called for removal, we keep it for backward compat but
    it's now a no-op since native is default)."""
    from run_backtest_nautilus import _parse_args

    args = _parse_args(
        [
            "--strategy",
            "test",
            "--from",
            "2026-03-10",
            "--to",
            "2026-03-10",
            "--force-native",
        ]
    )
    assert args.execution_mode == "nautilus_trade_fill"


# ── FIX #8: _classify_result truth table — validation_status vs result_class ──

def test_classify_result_validated_strategy_stays_validated():
    """VALIDATED strategy + passed gates + no cache → VALIDATED."""
    from run_backtest_nautilus import _classify_result, RESULT_VALIDATED

    result = _classify_result(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status={"gate_status": "passed"},
        validation_status="VALIDATED",
    )
    assert result == RESULT_VALIDATED


def test_classify_result_warning_strategy_demoted_from_validated():
    """FIX #8: WARNING strategy (unmapped indicators) must NOT be VALIDATED even
    when gates passed — must be demoted to EXPERIMENTAL."""
    from run_backtest_nautilus import _classify_result, RESULT_EXPERIMENTAL, RESULT_VALIDATED

    result = _classify_result(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status={"gate_status": "passed"},
        validation_status="WARNING",
    )
    assert result == RESULT_EXPERIMENTAL, (
        f"WARNING validation_status should be EXPERIMENTAL, got {result!r}"
    )
    assert result != RESULT_VALIDATED


def test_classify_result_cache_always_screening():
    """Cache path is always SCREENING regardless of validation_status or gate."""
    from run_backtest_nautilus import _classify_result, RESULT_SCREENING

    for vs in ("VALIDATED", "WARNING", None):
        result = _classify_result(
            execution_mode="nautilus_trade_fill",
            used_cache=True,
            gate_status={"gate_status": "passed"},
            validation_status=vs,
        )
        assert result == RESULT_SCREENING


def test_classify_result_untested_gates_stay_experimental():
    """Untested gates → EXPERIMENTAL regardless of validation_status."""
    from run_backtest_nautilus import _classify_result, RESULT_EXPERIMENTAL

    for vs in ("VALIDATED", "WARNING", None):
        result = _classify_result(
            execution_mode="nautilus_trade_fill",
            used_cache=False,
            gate_status={"gate_status": "untested"},
            validation_status=vs,
        )
        assert result == RESULT_EXPERIMENTAL


# ── FIX #1: get_gate_status staleness guard ────────────────────────────────────

import json
import tempfile
import time
from datetime import datetime, timezone, timedelta


def _write_gate_summary(path: Path, gate_status: str = "passed", age_days: float = 0) -> None:
    """Write a minimal gate summary JSON to path with a controlled timestamp."""
    ts = datetime.now(timezone.utc) - timedelta(days=age_days)
    data = {
        "gate_status": gate_status,
        "failed_gates": [],
        "untested_gates": [],
        "nautilus_trader_available": True,
        "python_executable": sys.executable,
        "generated_at_utc": ts.isoformat(),
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def test_gate_status_fresh_summary_passes():
    """A recently generated (today) passed summary returns gate_status=passed."""
    from run_backtest_nautilus import get_gate_status

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "fidelity_gates_summary.json"
        _write_gate_summary(p, gate_status="passed", age_days=0)
        result = get_gate_status(p)
    assert result["gate_status"] == "passed"


def test_gate_status_stale_summary_returns_untested():
    """FIX #1: A summary older than _GATE_STALENESS_DAYS must return 'untested',
    not 'passed'. A stale summary cannot grant VALIDATED."""
    from run_backtest_nautilus import get_gate_status, _GATE_STALENESS_DAYS

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "fidelity_gates_summary.json"
        _write_gate_summary(p, gate_status="passed", age_days=_GATE_STALENESS_DAYS + 1)
        result = get_gate_status(p)
    assert result["gate_status"] == "untested", (
        f"Stale gate summary should be 'untested', got {result['gate_status']!r}"
    )
    assert "stale" in result.get("warning", "").lower() or "gate_summary_stale" in result.get("warning", "")


def test_gate_status_missing_timestamp_returns_untested():
    """FIX #1: A summary without generated_at_utc cannot be trusted → untested."""
    from run_backtest_nautilus import get_gate_status

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "fidelity_gates_summary.json"
        data = {
            "gate_status": "passed",
            "failed_gates": [],
            "untested_gates": [],
            "nautilus_trader_available": True,
            "python_executable": sys.executable,
            # No generated_at_utc field
        }
        p.write_text(json.dumps(data), encoding="utf-8")
        result = get_gate_status(p)
    assert result["gate_status"] == "untested"
    assert "timestamp" in result.get("warning", "")


def test_gate_status_within_staleness_window_passes():
    """A summary within the staleness window (e.g. 3 days old) still passes."""
    from run_backtest_nautilus import get_gate_status, _GATE_STALENESS_DAYS

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "fidelity_gates_summary.json"
        _write_gate_summary(p, gate_status="passed", age_days=max(0, _GATE_STALENESS_DAYS - 1))
        result = get_gate_status(p)
    assert result["gate_status"] == "passed"
