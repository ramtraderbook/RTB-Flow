"""Tests de `wfo/fold_runner.py` — subprocess MOCKEADO, sin replay real."""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from backend_nautilus.analysis.wfo.contracts import FoldSpec, WfoError
from backend_nautilus.analysis.wfo.fold_runner import _build_replay_argv, run_fold, run_segment
from backend_nautilus.backtest.metrics import BacktestMetrics


def _write_synthetic_outputs(output_dir: str, *, execution_mode="nautilus_trade_fill",
                              validation_status="VALIDATED", total_pnl_pct=1.23,
                              strategy="momentum_long", date_from="2026-02-13",
                              date_to="2026-02-22", extra_metrics=None,
                              slippage_pct=0.01, fees_pct=0.055):
    os.makedirs(output_dir, exist_ok=True)
    total_pnl = total_pnl_pct * 5.0
    # WU1 (fix/fill-fidelity-prompt6): default fixture carries the post-hoc
    # execution haircut (empty trades -> cost 0.0) so this stub satisfies guard
    # #3 by default in the nautilus_trade_fill path; `extra_metrics` can still
    # override/omit them to exercise the missing-keys/mismatch guards.
    hc = BacktestMetrics.execution_haircut([], slippage_pct, 500.0)
    metrics = {
        "capital": 500.0,
        "strategy": strategy,
        "date_from": date_from,
        "date_to": date_to,
        "execution_mode": execution_mode,
        "validation_status": validation_status,
        "result_class": "VALIDATED",
        "total_pnl_pct": total_pnl_pct,
        "total_pnl": total_pnl,
        "total_trades": 3,
        "win_rate": 0.66,
        "sharpe_ratio": 0.4,
        "slippage_pct": slippage_pct,
        "fees_pct": fees_pct,
        "execution_haircut": hc,
        "total_pnl_haircut": total_pnl - hc["cost_usdt"],
        "total_pnl_pct_haircut": (total_pnl - hc["cost_usdt"]) / 500.0 * 100,
    }
    if extra_metrics:
        metrics.update(extra_metrics)
    with open(os.path.join(output_dir, "metrics.json"), "w", encoding="utf-8") as fh:
        json.dump(metrics, fh)
    with open(os.path.join(output_dir, "trades.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)
    with open(os.path.join(output_dir, "equity.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)


def _write_synthetic_outputs_matching_argv(argv, **overrides):
    """Writes metrics.json matching whatever segment/strategy the argv asked
    for — used by fake_run mocks so guard-#2-stale-file checks pass."""
    output_dir = argv[argv.index("--output") + 1]
    strategy = argv[argv.index("--strategy") + 1]
    date_from = argv[argv.index("--from") + 1]
    date_to = argv[argv.index("--to") + 1]
    # WU2: read back the ACTUAL requested slippage/fees from argv by default so
    # guard #4 passes, unless the caller overrides them explicitly.
    overrides.setdefault("slippage_pct", float(argv[argv.index("--slippage-pct") + 1]))
    overrides.setdefault("fees_pct", float(argv[argv.index("--fees-pct") + 1]))
    overrides.setdefault("extra_metrics", {}).setdefault(
        "exit_model", "bar_close_heuristic" if "--legacy-bar-exits" in argv else "native_bracket"
    )
    _write_synthetic_outputs(
        output_dir, strategy=strategy, date_from=date_from, date_to=date_to, **overrides
    )
    return output_dir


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

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        captured_argvs.append((argv, timeout))
        assert "--use-nautilus-cache" not in argv
        assert "nautilus_trade_fill" in argv
        date_from = argv[argv.index("--from") + 1]
        date_to = argv[argv.index("--to") + 1]
        assert date_from and date_to
        _write_synthetic_outputs_matching_argv(argv)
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

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        seen_timeouts.append(timeout)
        _write_synthetic_outputs_matching_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()  # is: 13->21 (9 days), oos: 23->27 (5 days)
    run_fold(
        spec,
        **_default_run_fold_kwargs(
            tmp_path, seconds_per_day=100.0, timeout_safety=2.0, fixed_overhead_s=50.0
        ),
    )

    assert seen_timeouts[0] == pytest.approx(50.0 + 9 * 100.0 * 2.0)
    assert seen_timeouts[1] == pytest.approx(50.0 + 5 * 100.0 * 2.0)


def test_run_fold_timeout_uses_default_fixed_overhead(tmp_path, monkeypatch):
    """Default fixed_overhead_s=600.0 must be added even when the caller
    doesn't pass it explicitly (regression guard for a 1-day replay that
    timed out at 483s under the old per-day-only formula)."""
    seen_timeouts = []

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        seen_timeouts.append(timeout)
        _write_synthetic_outputs_matching_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()  # is: 9 days, oos: 5 days
    run_fold(spec, **_default_run_fold_kwargs(tmp_path))

    assert seen_timeouts[0] == pytest.approx(600.0 + 9 * 161.0 * 3.0)
    assert seen_timeouts[1] == pytest.approx(600.0 + 5 * 161.0 * 3.0)


def test_run_fold_returncode_nonzero_raises_wfo_error_with_stderr_tail(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        return subprocess.CompletedProcess(argv, returncode=1, stdout="", stderr="boom failure")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="boom failure"):
        run_fold(spec, **_default_run_fold_kwargs(tmp_path))


def test_run_fold_guard2_bad_execution_mode_raises(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_outputs_matching_argv(argv, execution_mode="compat_fixed_slippage")
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="execution_mode"):
        run_fold(spec, **_default_run_fold_kwargs(tmp_path))


def test_run_fold_guard2_bad_validation_status_raises(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_outputs_matching_argv(argv, validation_status="WARNING")
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="validation_status"):
        run_fold(spec, **_default_run_fold_kwargs(tmp_path))


def test_run_fold_guard_stale_metrics_mismatch_raises(tmp_path, monkeypatch):
    """Guard #2 extension: reject a metrics.json that doesn't match the
    requested segment (stale-file risk — output dirs are deterministic and
    never cleared, so a prior run's metrics.json could be silently reused)."""

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        # Writes valid-looking metrics but for the WRONG segment/strategy.
        os.makedirs(output_dir, exist_ok=True)
        stale_metrics = {
            "capital": 500.0,
            "strategy": "some_other_strategy",
            "date_from": "2020-01-01",
            "date_to": "2020-01-05",
            "execution_mode": "nautilus_trade_fill",
            "validation_status": "VALIDATED",
            "total_pnl_pct": 1.23,
            "total_pnl": 6.15,
            "total_trades": 3,
            "win_rate": 0.66,
            "sharpe_ratio": 0.4,
        }
        with open(os.path.join(output_dir, "metrics.json"), "w", encoding="utf-8") as fh:
            json.dump(stale_metrics, fh)
        with open(os.path.join(output_dir, "trades.json"), "w", encoding="utf-8") as fh:
            json.dump([], fh)
        with open(os.path.join(output_dir, "equity.json"), "w", encoding="utf-8") as fh:
            json.dump([], fh)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="stale|mismatch"):
        run_fold(spec, **_default_run_fold_kwargs(tmp_path))


def test_run_fold_timeout_expired_raises_wfo_error(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout)

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="timed out"):
        run_fold(spec, **_default_run_fold_kwargs(tmp_path))


def test_run_fold_filenotfound_raises_wfo_error(tmp_path, monkeypatch):
    def fake_run(*args, **kwargs):
        raise FileNotFoundError("[WinError 2] The system cannot find the file specified")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="could not launch replay subprocess"):
        run_fold(spec, **_default_run_fold_kwargs(tmp_path))


def _run_segment_kwargs(tmp_path, **overrides):
    kwargs = dict(
        seg_from="2026-02-13",
        seg_to="2026-02-21",
        strategy="momentum_long",
        capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        symbol="btcusdt",
        data_dir="data",
        strategies_dir="backend/signals/strategies",
        output_dir=str(tmp_path / "seg_out"),
        out_root=str(tmp_path),
        seconds_per_day=161.0,
        timeout_safety=3.0,
        fixed_overhead_s=600.0,
        python_exe="fake-python",
        fold_id=0,
        segment_label="is",
    )
    kwargs.update(overrides)
    return kwargs


@pytest.mark.parametrize('bad', [
    {'result_class': 'SCREENING'},
    {'result_class': None},
    {'days_missing': ['2026-02-14']},
])
def test_run_segment_rejects_unvalidated_or_incomplete_metrics(tmp_path, monkeypatch, bad):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_outputs_matching_argv(argv, extra_metrics=bad)
        return subprocess.CompletedProcess(argv, returncode=0, stdout='', stderr='')
    monkeypatch.setattr('backend_nautilus.analysis.wfo.fold_runner.subprocess.run', fake_run)
    with pytest.raises(WfoError, match='result_class|days_missing'):
        run_segment(**_run_segment_kwargs(tmp_path))


def test_run_segment_populates_familia_b_fields_when_present(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_outputs_matching_argv(
            argv,
            extra_metrics={"profit_factor": 1.75, "calmar_ratio": 0.9, "max_drawdown_pct": 0.12},
        )
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    seg = run_segment(**_run_segment_kwargs(tmp_path, seg_to="2026-02-21"))

    assert seg.profit_factor == 1.75
    assert seg.calmar_ratio == 0.9
    assert seg.max_drawdown_pct == 0.12


def test_run_segment_defaults_familia_b_fields_when_absent(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_outputs_matching_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    seg = run_segment(**_run_segment_kwargs(tmp_path, seg_to="2026-02-21"))

    assert seg.profit_factor == 0.0
    assert seg.calmar_ratio == 0.0
    assert seg.max_drawdown_pct == 0.0


def test_run_segment_echoes_exit_model(tmp_path, monkeypatch):
    """G1 residual (judgment-day round 1): native_bracket_exits is already
    the default in run_backtest_nautilus.py — this only threads the
    disclosure of WHICH exit model produced the PnL through to
    SegmentMetrics, so any consumer of a WFO/scenario verdict can see it."""
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_outputs_matching_argv(argv, extra_metrics={"exit_model": "native_bracket"})
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    seg = run_segment(**_run_segment_kwargs(tmp_path, seg_to="2026-02-21"))

    assert seg.exit_model == "native_bracket"


def test_run_segment_defaults_exit_model_when_absent(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = _write_synthetic_outputs_matching_argv(argv)
        metrics_path = os.path.join(output_dir, 'metrics.json')
        with open(metrics_path, encoding='utf-8') as fh:
            metrics = json.load(fh)
        del metrics['exit_model']
        with open(metrics_path, 'w', encoding='utf-8') as fh:
            json.dump(metrics, fh)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    seg = run_segment(**_run_segment_kwargs(tmp_path, seg_to="2026-02-21"))

    assert seg.exit_model == ""
