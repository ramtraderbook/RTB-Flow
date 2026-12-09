"""Unit tests for scripts/latency_stress_sweep.py — pure stdlib, no nautilus import.

The sweep script imports no nautilus_trader (it shells out to a subprocess for the
actual backtester run), so its verdict/degradation logic is importable and testable
under the plain (non -nautilus) pytest environment.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
MODULE_PATH = ROOT / "scripts" / "latency_stress_sweep.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("latency_stress_sweep", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


sweep = _load_module()


def _cell(latency_ms, total_pnl, total_pnl_pct=None, total_trades=10, win_rate=50.0,
          profit_factor=1.5, sharpe_ratio=1.0, result_class="VALIDATED",
          cache_source="none", gate_status="passed"):
    return {
        "latency_ms": latency_ms,
        "latency_applied": latency_ms,
        "total_pnl": total_pnl,
        "total_pnl_pct": total_pnl_pct if total_pnl_pct is not None else total_pnl,
        "total_trades": total_trades,
        "win_rate": win_rate,
        "profit_factor": profit_factor,
        "sharpe_ratio": sharpe_ratio,
        "max_drawdown_pct": 5.0,
        "avg_roundtrip_slippage_bps": 1.0,
        "result_class": result_class,
        "cache_source": cache_source,
        "gate_status": gate_status,
    }


# ---------------------------------------------------------------------------
# _degradation
# ---------------------------------------------------------------------------

class TestDegradation:
    def test_normal_retention(self):
        base = _cell(0, total_pnl=100.0)
        cell = _cell(80, total_pnl=80.0)
        d = sweep._degradation(base, cell)
        assert d["pnl_retention"] == pytest.approx(0.8)
        assert d["sign_flip"] is False

    def test_sign_flip(self):
        base = _cell(0, total_pnl=100.0)
        cell = _cell(80, total_pnl=-10.0)
        d = sweep._degradation(base, cell)
        assert d["sign_flip"] is True

    def test_zero_base_pnl_retention_is_none(self):
        base = _cell(0, total_pnl=0.0)
        cell = _cell(80, total_pnl=5.0)
        d = sweep._degradation(base, cell)
        assert d["pnl_retention"] is None


# ---------------------------------------------------------------------------
# _verdict
# ---------------------------------------------------------------------------

class TestVerdict:
    def test_pass(self):
        base = _cell(0, total_pnl=100.0)
        cells = [base, _cell(80, total_pnl=90.0)]
        degr = {80: sweep._degradation(base, cells[1])}
        v = sweep._verdict(base, cells, degr)
        assert v["passes_latency_gate"] is True
        assert v["inconclusive"] is False

    def test_sign_flip_fails(self):
        base = _cell(0, total_pnl=100.0)
        cells = [base, _cell(80, total_pnl=-5.0)]
        degr = {80: sweep._degradation(base, cells[1])}
        v = sweep._verdict(base, cells, degr)
        assert v["passes_latency_gate"] is False
        assert any("flip" in r for r in v["fail_reasons"])

    def test_retention_below_50pct_fails(self):
        base = _cell(0, total_pnl=100.0)
        cells = [base, _cell(80, total_pnl=30.0)]  # 30% retention < 50%
        degr = {80: sweep._degradation(base, cells[1])}
        v = sweep._verdict(base, cells, degr)
        assert v["passes_latency_gate"] is False
        assert any("retention" in r for r in v["fail_reasons"])

    def test_zero_trade_baseline_is_inconclusive(self):
        base = _cell(0, total_pnl=0.0, total_trades=0)
        cells = [base, _cell(80, total_pnl=0.0, total_trades=0)]
        degr = {}
        v = sweep._verdict(base, cells, degr)
        assert v["passes_latency_gate"] is None
        assert v["inconclusive"] is True

    def test_nonpositive_baseline_pnl_with_trades_is_inconclusive(self):
        # Baseline has trades but breakeven/negative net PnL — retention is meaningless.
        base = _cell(0, total_pnl=0.0, total_trades=10)
        cells = [base, _cell(80, total_pnl=-3.0, total_trades=10)]
        degr = {}
        v = sweep._verdict(base, cells, degr)
        assert v["passes_latency_gate"] is None
        assert v["inconclusive"] is True

        base_neg = _cell(0, total_pnl=-50.0, total_trades=10)
        v2 = sweep._verdict(base_neg, [base_neg], {})
        assert v2["passes_latency_gate"] is None
        assert v2["inconclusive"] is True


# ---------------------------------------------------------------------------
# main() argument validation: latencies-only-0 must error
# ---------------------------------------------------------------------------

class TestMainLatenciesValidation:
    def _args(self, latencies: str) -> list[str]:
        return [
            "latency_stress_sweep.py",
            "--strategy", "dummy_strategy",
            "--from", "2026-03-01",
            "--to", "2026-03-01",
            "--latencies", latencies,
        ]

    def test_latencies_only_zero_errors(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", self._args("0"))
        rc = sweep.main()
        assert rc == 2
        captured = capsys.readouterr()
        assert "must include at least one latency > 0" in captured.err

    def test_latencies_missing_zero_errors(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", self._args("30,80"))
        rc = sweep.main()
        assert rc == 2
        captured = capsys.readouterr()
        assert "must include 0" in captured.err

    def test_latencies_below_conservative_tier_errors(self, monkeypatch, capsys):
        """JD Round 3 G1.2: --latencies 0,30 has a latency > 0 (30ms) but it is
        BELOW CONSERVATIVE_TIER_MS (50ms). Before the fix, main() accepted this
        and _verdict silently judged the verdict at 30ms ("no cell >= 50ms;
        judged at highest run") — a promotion-grade PASS could be emitted on
        evidence weaker than the policy requires. main() must now reject this
        combination outright (exit 2), never a silent downgrade-and-PASS."""
        monkeypatch.setattr(sys, "argv", self._args("0,30"))
        rc = sweep.main()
        assert rc == 2
        captured = capsys.readouterr()
        assert "CONSERVATIVE_TIER_MS" in captured.err
        assert str(int(sweep.CONSERVATIVE_TIER_MS)) in captured.err


# ---------------------------------------------------------------------------
# Exit code mapping: PASS=0 / FAIL=1 / INCONCLUSIVE=3
# ---------------------------------------------------------------------------

class TestExitCodeMapping:
    """Exercises the REAL mapping used by main() — no local re-implementation."""

    def test_pass_maps_to_zero(self):
        verdict = {"passes_latency_gate": True}
        assert sweep._exit_code_for_verdict(verdict) == 0

    def test_fail_maps_to_one(self):
        verdict = {"passes_latency_gate": False}
        assert sweep._exit_code_for_verdict(verdict) == 1

    def test_inconclusive_maps_to_three(self):
        verdict = {"passes_latency_gate": None}
        assert sweep._exit_code_for_verdict(verdict) == 3


# ---------------------------------------------------------------------------
# _fingerprint_mismatch (--skip-existing validation)
# ---------------------------------------------------------------------------

class TestFingerprintMismatch:
    def _args(self, native_bracket_exits=False, leverage=None, strategy=None, capital=None):
        return argparse.Namespace(
            date_from="2026-03-01",
            date_to="2026-03-02",
            native_bracket_exits=native_bracket_exits,
            leverage=leverage,
            strategy=strategy,
            capital=capital,
        )

    def test_matching_metrics_pass(self):
        args = self._args()
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is None

    def test_latency_mismatch_detected(self):
        args = self._args()
        m = {
            "latency_model_ms": {"base": 30.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is not None

    def test_exit_model_mismatch_detected(self):
        args = self._args(native_bracket_exits=True)
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",  # requested run wants native_bracket
            "days_requested": 2,
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is not None

    def test_days_requested_mismatch_detected(self):
        args = self._args()
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 99,  # window is only 2 days
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is not None

    def test_leverage_absent_in_metrics_is_not_a_mismatch(self):
        # metrics.json does not record leverage today — absence must not crash or fail.
        args = self._args(leverage=5)
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is None

    def test_leverage_mismatch_detected_when_recorded(self):
        args = self._args(leverage=10)
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
            "leverage": 5,
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is not None

    def test_leverage_match_when_recorded(self):
        args = self._args(leverage=5)
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
            "leverage": 5,
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is None

    def test_strategy_mismatch_detected_when_recorded(self):
        args = self._args(strategy="momentum_long")
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
            "strategy": "absorption_fade",
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is not None

    def test_strategy_match_when_recorded(self):
        args = self._args(strategy="momentum_long")
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
            "strategy": "momentum_long",
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is None

    def test_strategy_absent_in_metrics_is_not_a_mismatch(self):
        args = self._args(strategy="momentum_long")
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is None

    def test_capital_mismatch_detected_when_recorded(self):
        args = self._args(capital=1000.0)
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
            "capital": 500.0,
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is not None

    def test_capital_match_when_recorded(self):
        args = self._args(capital=1000.0)
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
            "capital": 1000.0,
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is None

    def test_exact_date_window_mismatch_detected_same_length(self):
        # Same window LENGTH (2 days) but SHIFTED — days_requested alone can't catch this.
        args = self._args()
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
            "date_from": "2026-03-05",
            "date_to": "2026-03-06",
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is not None

    def test_exact_date_window_match_when_recorded(self):
        args = self._args()
        m = {
            "latency_model_ms": {"base": 80.0},
            "execution_mode": "nautilus_trade_fill",
            "exit_model": "bar_close_heuristic",
            "days_requested": 2,
            "date_from": "2026-03-01",
            "date_to": "2026-03-02",
        }
        assert sweep._fingerprint_mismatch(args, 80.0, m) is None


# ---------------------------------------------------------------------------
# _run_cell: post-ADR-0008-flip baseline arm must be EXPLICIT about exit model
# ---------------------------------------------------------------------------

class TestRunCellExitModelFlag:
    """ADR-0008 flipped the CLI default to native_bracket_exits=True (a run with
    NO exit flags now gets native/tick bracket fills, not the legacy heuristic).
    The sweep's baseline arm (native_bracket_exits=False) must therefore pass
    --legacy-bar-exits explicitly, or it silently drifts onto the bracket path
    and desyncs from `expected_exit` in _fingerprint_mismatch."""

    def _args(self, native_bracket_exits):
        return argparse.Namespace(
            python="fake-python",
            strategy="dummy_strategy",
            date_from="2026-03-01",
            date_to="2026-03-01",
            execution_mode="nautilus_trade_fill",
            native_bracket_exits=native_bracket_exits,
            capital=None,
            leverage=None,
        )

    def test_heuristic_baseline_arm_passes_legacy_bar_exits(self, monkeypatch, tmp_path):
        captured = {}

        def fake_run(cmd, cwd=None):
            captured["cmd"] = cmd
            return argparse.Namespace(returncode=0)

        monkeypatch.setattr(sweep.subprocess, "run", fake_run)
        args = self._args(native_bracket_exits=False)
        sweep._run_cell(args, 0.0, tmp_path)

        cmd = captured["cmd"]
        assert cmd == ["fake-python", str(sweep.RUNNER), "--strategy", "dummy_strategy", "--from", "2026-03-01", "--to", "2026-03-01", "--execution-mode", "nautilus_trade_fill", "--latency-ms", "0.0", "--output", str(tmp_path), "--legacy-bar-exits"]
        assert "--legacy-bar-exits" in cmd
        assert "--native-bracket-exits" not in cmd

    def test_bracket_arm_affirms_native_bracket_exits(self, monkeypatch, tmp_path):
        captured = {}

        def fake_run(cmd, cwd=None):
            captured["cmd"] = cmd
            return argparse.Namespace(returncode=0)

        monkeypatch.setattr(sweep.subprocess, "run", fake_run)
        args = self._args(native_bracket_exits=True)
        sweep._run_cell(args, 0.0, tmp_path)

        cmd = captured["cmd"]
        assert "--native-bracket-exits" in cmd
        assert "--legacy-bar-exits" not in cmd


def test_staged_directory_is_forwarded_and_bound(monkeypatch, tmp_path):
    import hashlib
    staged = tmp_path / "staged"
    staged.mkdir()
    payload = b"name: candidate\n"
    (staged / "candidate.yaml").write_bytes(payload)
    args = TestRunCellExitModelFlag()._args(False)
    args.strategy = "candidate"
    args.strategies_dir = str(staged)
    commands = []
    monkeypatch.setattr(sweep.subprocess, "run", lambda cmd, cwd=None: (commands.append(cmd) or argparse.Namespace(returncode=0)))
    sweep._run_cell(args, 0.0, tmp_path)
    assert commands[0][commands[0].index("--strategies-dir") + 1] == str(staged)
    path = sweep._resolve_strategy_yaml_path("candidate", staged)
    assert sweep._sha256_file(path) == hashlib.sha256(payload).hexdigest()


def test_invalid_staged_directory_rejected(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", ["sweep", "--strategy", "candidate", "--from", "2026-03-01", "--to", "2026-03-01", "--strategies-dir", str(tmp_path / "missing")])
    assert sweep.main() != 0
    assert "strategies" in capsys.readouterr().err.lower()


class TestLatDirName:
    """Fractional-latency directory naming must be LOSSLESS (no collisions)."""

    def test_integer_latency_keeps_historical_form(self):
        assert sweep._lat_dir_name(30.0) == "lat_30"
        assert sweep._lat_dir_name(0.0) == "lat_0"

    def test_fractional_latencies_do_not_collide(self):
        name_1 = sweep._lat_dir_name(30.1)
        name_2 = sweep._lat_dir_name(30.9)
        assert name_1 != name_2
        # Neither must collapse to the truncated integer form used by other cells.
        assert name_1 != "lat_30"
        assert name_2 != "lat_30"

    def test_negative_fractional_latency_is_filesystem_safe(self):
        """JD Round 3 G4: lock the current, correct behavior for a negative
        fractional latency — the '-' sign must be replaced (Windows-unsafe
        as a bare leading char in some contexts) while staying lossless and
        round-trippable, distinct from its positive counterpart."""
        name = sweep._lat_dir_name(-30.5)
        assert name == "lat_neg30_5"
        assert "-" not in name
        # Must not collide with the positive fractional cell.
        assert name != sweep._lat_dir_name(30.5)
