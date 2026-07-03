"""Tests de `wfo/fold_runner.py` — subprocess MOCKEADO, sin replay real."""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from backend_nautilus.analysis.wfo.contracts import FoldSpec, WfoError
from backend_nautilus.analysis.wfo.fold_runner import _build_replay_argv, run_fold


def _write_synthetic_outputs(output_dir: str, *, execution_mode="nautilus_trade_fill",
                              validation_status="VALIDATED", total_pnl_pct=1.23):
    os.makedirs(output_dir, exist_ok=True)
    metrics = {
        "capital": 500.0,
        "strategy": "momentum_long",
        "date_from": "2026-02-13",
        "date_to": "2026-02-22",
        "execution_mode": execution_mode,
        "validation_status": validation_status,
        "total_pnl_pct": total_pnl_pct,
        "total_pnl": total_pnl_pct * 5.0,
        "total_trades": 3,
        "win_rate": 0.66,
        "sharpe_ratio": 0.4,
    }
    with open(os.path.join(output_dir, "metrics.json"), "w", encoding="utf-8") as fh:
        json.dump(metrics, fh)
    with open(os.path.join(output_dir, "trades.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)
    with open(os.path.join(output_dir, "equity.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)


def _fold_spec():
    return FoldSpec(
        fold_id=0,
        is_from="2026-02-13",
        is_to="2026-02-21",
        oos_from="2026-02-23",
        oos_to="2026-02-27",
        purge_days=1,
        embargo_days=1,
        gap_days=3,
    )


def _default_run_fold_kwargs(tmp_path, **overrides):
    kwargs = dict(
        strategy="momentum_long",
        capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        symbol="btcusdt",
        data_dir="data",
        strategies_dir="backend/signals/strategies",
        out_root=str(tmp_path / "wfo_out"),
        python_exe="fake-python",
    )
    kwargs.update(overrides)
    return kwargs


def test_build_replay_argv_never_has_cache_flag_and_has_canonical_mode():
    argv = _build_replay_argv(
        "python", "script.py",
        strategy="momentum_long", date_from="2026-02-13", date_to="2026-02-22",
        capital=500.0, leverage=5, slippage_pct=0.01, fees_pct=0.055,
        symbol="btcusdt", data_dir="data", strategies_dir="strategies",
        output_dir="out",
    )
    assert "--use-nautilus-cache" not in argv
    assert "nautilus_trade_fill" in argv
    assert "compat_fixed_slippage" not in argv


def test_run_fold_happy_path_mocked_subprocess(tmp_path, monkeypatch):
    captured_argvs = []

    def fake_run(argv, capture_output, text, timeout):
        captured_argvs.append((argv, timeout))
        assert "--use-nautilus-cache" not in argv
        assert "nautilus_trade_fill" in argv
        output_dir = argv[argv.index("--output") + 1]
        date_from = argv[argv.index("--from") + 1]
        date_to = argv[argv.index("--to") + 1]
        assert date_from and date_to
        _write_synthetic_outputs(output_dir)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    result = run_fold(spec, **_default_run_fold_kwargs(tmp_path))

    assert result.fold_id == 0
    assert result.is_metrics.execution_mode == "nautilus_trade_fill"
    assert result.is_metrics.validation_status == "VALIDATED"
    assert result.oos_metrics.total_pnl_pct == 1.23
    assert len(captured_argvs) == 2  # IS + OOS

    for argv, timeout in captured_argvs:
        assert "--output" in argv
        assert "--from" in argv and "--to" in argv


def test_run_fold_timeout_scaling(tmp_path, monkeypatch):
    seen_timeouts = []

    def fake_run(argv, capture_output, text, timeout):
        seen_timeouts.append(timeout)
        output_dir = argv[argv.index("--output") + 1]
        _write_synthetic_outputs(output_dir)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()  # is: 13->21 (9 days), oos: 23->27 (5 days)
    run_fold(spec, **_default_run_fold_kwargs(tmp_path, seconds_per_day=100.0, timeout_safety=2.0))

    assert seen_timeouts[0] == pytest.approx(9 * 100.0 * 2.0)
    assert seen_timeouts[1] == pytest.approx(5 * 100.0 * 2.0)


def test_run_fold_returncode_nonzero_raises_wfo_error_with_stderr_tail(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout):
        return subprocess.CompletedProcess(argv, returncode=1, stdout="", stderr="boom failure")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="boom failure"):
        run_fold(spec, **_default_run_fold_kwargs(tmp_path))


def test_run_fold_guard2_bad_execution_mode_raises(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout):
        output_dir = argv[argv.index("--output") + 1]
        _write_synthetic_outputs(output_dir, execution_mode="compat_fixed_slippage")
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="execution_mode"):
        run_fold(spec, **_default_run_fold_kwargs(tmp_path))


def test_run_fold_guard2_bad_validation_status_raises(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout):
        output_dir = argv[argv.index("--output") + 1]
        _write_synthetic_outputs(output_dir, validation_status="WARNING")
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="validation_status"):
        run_fold(spec, **_default_run_fold_kwargs(tmp_path))


def test_run_fold_timeout_expired_raises_wfo_error(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout)

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="timed out"):
        run_fold(spec, **_default_run_fold_kwargs(tmp_path))
