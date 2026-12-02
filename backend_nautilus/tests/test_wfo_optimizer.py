"""Tests de `wfo/optimizer.py` — CORE task del Familia B.

Mockea SOLO `subprocess.run` (via `fold_runner.subprocess.run`). Corre el
Optuna study REAL (seeded), la REAL `_build_replay_argv`/`run_segment`/
`load_run`. NUNCA mockea el study/sampler ni `_build_replay_argv` en si —
solo el subprocess, para que los guardrails de fidelidad no puedan driftear
de la ruta real (ver design's Testing Strategy)."""

from __future__ import annotations

import json
import os
import subprocess

import optuna
import pytest

from backend_nautilus.analysis.wfo.contracts import FoldResult, FoldSpec, WfoError
from backend_nautilus.analysis.wfo.optimizer import optimize_fold
from backend_nautilus.analysis.wfo.search_space import ParamSpec
from backend_nautilus.backtest.metrics import BacktestMetrics

_STRATEGY = "test_strategy"


def _base_dict() -> dict:
    return {
        "name": _STRATEGY,
        "version": "2.0",
        "description": "test",
        "direction": "LONG",
        "enabled": True,
        "required_conditions": [
            {"module": "orderflow", "indicator": "delta", "operator": ">", "value": 100, "description": "d"},
        ],
        "stop_loss": {"type": "below_indicator", "value": 0.5, "offset_pct": 0.1},
        "take_profit": {"type": "rr_ratio", "value": 2.0},
        "take_profit_2": {"type": "rr_ratio", "value": 3.0},
        "position_size": {"sizing_mode": "convergence", "base_pct": 5.0, "per_extra_optional": 2.0, "max_pct": 10.0},
        "exit_config": {
            "trailing": {"enabled": True, "pct": 0.3, "activation_rr": 1.0, "offset_pct": 0.05},
            "tp1_close_pct": 50,
            "max_hold_seconds": 1800,
        },
    }


def _space() -> list[ParamSpec]:
    return [ParamSpec(field_path="stop_loss.value", kind="float", low=0.1, high=5.0)]


def _fold_spec(**overrides) -> FoldSpec:
    kwargs = dict(
        fold_id=0,
        is_from="2026-02-13",
        is_to="2026-02-21",
        oos_from="2026-02-23",
        oos_to="2026-02-27",
        purge_days=1,
        embargo_days=1,
        gap_days=3,
    )
    kwargs.update(overrides)
    return FoldSpec(**kwargs)


def _replay_kwargs(**overrides) -> dict:
    kwargs = dict(
        capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        symbol="btcusdt",
        data_dir="data",
        seconds_per_day=161.0,
        timeout_safety=3.0,
        fixed_overhead_s=600.0,
        python_exe="fake-python",
    )
    kwargs.update(overrides)
    return kwargs


def _trades(n: int, pnl_net: float = 1.0) -> list[dict]:
    trades = []
    for i in range(n):
        trades.append(
            {
                "id": i,
                "strategy_name": _STRATEGY,
                "direction": "LONG",
                "entry_time": f"2026-02-{13 + i:02d}T00:00:00",
                "exit_time": f"2026-02-{13 + i:02d}T01:00:00",
                "entry_price": 100.0,
                "exit_price": 101.0,
                "exit_reason": "tp",
                "pnl_gross": pnl_net,
                "pnl_net": pnl_net,
                "pnl_pct": pnl_net / 100.0,
                "duration_seconds": 3600,
                "max_favorable": pnl_net,
                "max_adverse": 0.0,
                "convergence_score": 1,
                "market_mode": "RANGE",
                "position_size_usdt": 100.0,
                "leverage": 5,
                "entry_fee": 0.0,
                "exit_fee": 0.0,
                "is_partial": False,
            }
        )
    return trades


def _write_synthetic_for_argv(
    argv,
    *,
    execution_mode="nautilus_trade_fill",
    validation_status="VALIDATED",
    total_trades=5,
    total_pnl_pct=1.0,
):
    output_dir = argv[argv.index("--output") + 1]
    strategy = argv[argv.index("--strategy") + 1]
    date_from = argv[argv.index("--from") + 1]
    date_to = argv[argv.index("--to") + 1]
    # WU2 (fix/fill-fidelity-prompt6): read back the ACTUAL requested slippage/fees
    # from argv so guard #4 (metrics.json cross-check) passes by default.
    slippage_pct = float(argv[argv.index("--slippage-pct") + 1])
    fees_pct = float(argv[argv.index("--fees-pct") + 1])
    os.makedirs(output_dir, exist_ok=True)
    total_pnl = total_pnl_pct * 5.0
    trades = _trades(total_trades)
    # WU1: default fixture carries the post-hoc execution haircut (computed from
    # the SAME synthetic trades written to trades.json) so this stub satisfies
    # guard #3 by default in the nautilus_trade_fill path.
    hc = BacktestMetrics.execution_haircut(trades, slippage_pct, 500.0)
    metrics = {
        "capital": 500.0,
        "strategy": strategy,
        "date_from": date_from,
        "date_to": date_to,
        "execution_mode": execution_mode,
        "exit_model": "bar_close_heuristic" if "--legacy-bar-exits" in argv else "native_bracket",
        "validation_status": validation_status,
        "result_class": ("VALIDATED" if validation_status == "VALIDATED" else "EXPERIMENTAL"),
        "days_missing": [],
        "total_pnl_pct": total_pnl_pct,
        "total_pnl": total_pnl,
        "total_trades": total_trades,
        "win_rate": 0.6,
        "sharpe_ratio": 0.5,
        "profit_factor": 1.5,
        "calmar_ratio": 0.8,
        "max_drawdown_pct": 0.1,
        "slippage_pct": slippage_pct,
        "fees_pct": fees_pct,
        "execution_haircut": hc,
        "total_pnl_haircut": total_pnl - hc["cost_usdt"],
        "total_pnl_pct_haircut": (total_pnl - hc["cost_usdt"]) / 500.0 * 100,
    }
    with open(os.path.join(output_dir, "metrics.json"), "w", encoding="utf-8") as fh:
        json.dump(metrics, fh)
    with open(os.path.join(output_dir, "trades.json"), "w", encoding="utf-8") as fh:
        json.dump(_trades(total_trades), fh)
    with open(os.path.join(output_dir, "equity.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)
    return output_dir


def test_per_trial_argv_fidelity_and_is_only_dates(tmp_path, monkeypatch):
    captured = []

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        captured.append(argv)
        _write_synthetic_for_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    result = optimize_fold(
        spec,
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=3,
        fitness_metric="sharpe_ratio",
        min_trades=1,
        seed=42,
        out_root=str(tmp_path / "out"),
        tmp_root=str(tmp_path / "tmp"),
        **_replay_kwargs(),
    )

    trial_argvs = [
        a for a in captured if "_trial_" in a[a.index("--output") + 1] and a[a.index("--output") + 1].endswith("_is")
    ]
    assert len(trial_argvs) == 3
    for argv in trial_argvs:
        assert "nautilus_trade_fill" in argv
        assert "--use-nautilus-cache" not in argv
        date_from = argv[argv.index("--from") + 1]
        date_to = argv[argv.index("--to") + 1]
        assert date_from == spec.is_from
        assert date_to == spec.is_to

    assert isinstance(result, FoldResult)
    assert result.n_completed_trials == 3
    assert len(result.candidate_params) == 3


def test_per_fold_seed_derived_and_echoed(tmp_path, monkeypatch):
    """G12 (judgment-day round 1): every fold used to seed its TPE study
    with the SAME base seed, so folds were not independent explorations.
    The per-fold seed must be derived deterministically (base_seed +
    fold_id) and echoed on the FoldResult for auditability."""
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_for_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    result_fold0 = optimize_fold(
        _fold_spec(fold_id=0),
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=2,
        fitness_metric="sharpe_ratio",
        min_trades=1,
        seed=42,
        out_root=str(tmp_path / "out0"),
        tmp_root=str(tmp_path / "tmp0"),
        **_replay_kwargs(),
    )
    result_fold1 = optimize_fold(
        _fold_spec(fold_id=1),
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=2,
        fitness_metric="sharpe_ratio",
        min_trades=1,
        seed=42,
        out_root=str(tmp_path / "out1"),
        tmp_root=str(tmp_path / "tmp1"),
        **_replay_kwargs(),
    )

    assert result_fold0.seed == 42
    assert result_fold1.seed == 43
    assert result_fold0.seed != result_fold1.seed

    # Determinism: rerunning fold 0 with the same base seed must derive the
    # SAME per-fold seed (not depend on call order/global state).
    result_fold0_rerun = optimize_fold(
        _fold_spec(fold_id=0),
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=2,
        fitness_metric="sharpe_ratio",
        min_trades=1,
        seed=42,
        out_root=str(tmp_path / "out0_rerun"),
        tmp_root=str(tmp_path / "tmp0_rerun"),
        **_replay_kwargs(),
    )
    assert result_fold0_rerun.seed == result_fold0.seed


def test_wfo_error_from_fidelity_guard_aborts_run_not_pruned(tmp_path, monkeypatch):
    captured = []

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        captured.append(argv)
        output_dir = argv[argv.index("--output") + 1]
        if "trial_2_is" in output_dir:
            _write_synthetic_for_argv(argv, execution_mode="compat_fixed_slippage")
        else:
            _write_synthetic_for_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="execution_mode"):
        optimize_fold(
            spec,
            base_dict=_base_dict(),
            strategy=_STRATEGY,
            space=_space(),
            n_trials=5,
            fitness_metric="sharpe_ratio",
            min_trades=1,
            seed=42,
            out_root=str(tmp_path / "out"),
            tmp_root=str(tmp_path / "tmp"),
            **_replay_kwargs(),
        )

    # Run must abort entirely — trials after the failing one never launched.
    called_dirs = [a[a.index("--output") + 1] for a in captured]
    assert not any("trial_3_is" in d for d in called_dirs)
    assert not any("trial_4_is" in d for d in called_dirs)


def test_pruning_excludes_low_trade_trials_and_run_dsr_gets_requested_count(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        if "trial_1_is" in output_dir or "trial_3_is" in output_dir:
            _write_synthetic_for_argv(argv, total_trades=0)
        else:
            _write_synthetic_for_argv(argv, total_trades=5)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    captured_n_trials = {}
    from backend_nautilus.analysis.wfo import optimizer as optimizer_module

    real_run_dsr = optimizer_module.run_dsr

    def spy_run_dsr(returns, n_trials):
        captured_n_trials["n_trials"] = n_trials
        return real_run_dsr(returns, n_trials)

    monkeypatch.setattr("backend_nautilus.analysis.wfo.optimizer.run_dsr", spy_run_dsr)

    spec = _fold_spec()
    result = optimize_fold(
        spec,
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=5,
        fitness_metric="sharpe_ratio",
        min_trades=2,
        seed=42,
        out_root=str(tmp_path / "out"),
        tmp_root=str(tmp_path / "tmp"),
        **_replay_kwargs(),
    )

    assert result.n_completed_trials == 3  # trials 0,2,4 (1 and 3 pruned)
    assert len(result.candidate_params) == 3
    # M3 (MEDIUM, fix R2): run_dsr must receive the REQUESTED n_trials (5),
    # not the completed count (3) — aggressive pruning must not silently
    # under-deflate the DSR. This assertion FLIPS the pre-fix behavior
    # (which fed n_completed=3 here) on purpose.
    assert captured_n_trials["n_trials"] == 5


def test_trial_scoped_output_dirs_are_all_unique(tmp_path, monkeypatch):
    seen_dirs = []

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        seen_dirs.append(output_dir)
        _write_synthetic_for_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    optimize_fold(
        spec,
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=4,
        fitness_metric="sharpe_ratio",
        min_trades=1,
        seed=42,
        out_root=str(tmp_path / "out"),
        tmp_root=str(tmp_path / "tmp"),
        **_replay_kwargs(),
    )

    assert len(seen_dirs) == len(set(seen_dirs))


def test_rmtree_scope_check_raises_before_any_rmtree_call(tmp_path, monkeypatch):
    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called when rmtree scope check fails")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    rmtree_calls = []
    monkeypatch.setattr(
        "backend_nautilus.analysis.wfo.optimizer.shutil.rmtree",
        lambda *a, **k: rmtree_calls.append((a, k)),
    )

    out_root = str(tmp_path / "out")
    expected_out_dir = os.path.join(out_root, "fold_0_trial_0_is")

    import os as os_module

    real_realpath = os_module.path.realpath

    def fake_realpath(path):
        if path == expected_out_dir:
            return "C:\\completely\\different\\escaped\\dir"
        return real_realpath(path)

    monkeypatch.setattr("backend_nautilus.analysis.wfo.optimizer.os.path.realpath", fake_realpath)

    spec = _fold_spec()
    # judgment-day round 3 re-judge (FIX 5): the inline scope-check ahead of
    # `_scoped_rmtree` was dedup'd away — `_scoped_rmtree` alone now raises,
    # with its own "escapes allowed root" wording (context-prefixed) instead
    # of the removed inline check's "escapes run root" text.
    with pytest.raises(WfoError, match="escapes allowed root"):
        optimize_fold(
            spec,
            base_dict=_base_dict(),
            strategy=_STRATEGY,
            space=_space(),
            n_trials=1,
            fitness_metric="sharpe_ratio",
            min_trades=1,
            seed=42,
            out_root=out_root,
            tmp_root=str(tmp_path / "tmp"),
            **_replay_kwargs(),
        )

    assert rmtree_calls == []


def test_oos_leakage_guard_raises_before_any_subprocess_call(tmp_path, monkeypatch):
    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called when OOS-leakage guard fires")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    # Deliberately overlapping: oos_from before is_to.
    spec = _fold_spec(is_to="2026-02-25", oos_from="2026-02-20", oos_to="2026-02-27")

    with pytest.raises(WfoError, match="overlaps OOS window"):
        optimize_fold(
            spec,
            base_dict=_base_dict(),
            strategy=_STRATEGY,
            space=_space(),
            n_trials=1,
            fitness_metric="sharpe_ratio",
            min_trades=1,
            seed=42,
            out_root=str(tmp_path / "out"),
            tmp_root=str(tmp_path / "tmp"),
            **_replay_kwargs(),
        )


def test_all_output_isolated_under_tmp_path(tmp_path, monkeypatch):
    captured_dirs = []

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        captured_dirs.append(os.path.abspath(output_dir))
        _write_synthetic_for_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    optimize_fold(
        spec,
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=2,
        fitness_metric="sharpe_ratio",
        min_trades=1,
        seed=42,
        out_root=str(tmp_path / "out"),
        tmp_root=str(tmp_path / "tmp"),
        **_replay_kwargs(),
    )

    for d in captured_dirs:
        assert os.path.commonpath([d, str(tmp_path)]) == os.path.normpath(str(tmp_path))


def test_fitness_value_total_pnl_pct_is_haircut_aware():
    """H2 fidelity fix: '_fitness_value' with 'total_pnl_pct' reads
    SegmentMetrics.total_pnl_pct, which for a nautilus_trade_fill segment is
    the post-hoc haircut-adjusted figure (fold_runner.py::run_segment)."""
    from backend_nautilus.analysis.wfo.contracts import SegmentMetrics
    from backend_nautilus.analysis.wfo.optimizer import _fitness_value

    seg = SegmentMetrics(
        total_pnl_pct=1.23,
        total_pnl=6.15,
        total_trades=5,
        win_rate=0.6,
        sharpe_ratio=0.5,
        execution_mode="nautilus_trade_fill",
        validation_status="VALIDATED",
        source_dir="/tmp/seg",
        total_pnl_raw=1.5,
        total_pnl_pct_raw=1.5,
    )
    assert _fitness_value(seg, "total_pnl_pct") == pytest.approx(1.23)
    # Sanity: still differs from the raw (pre-haircut) value on this fixture.
    assert _fitness_value(seg, "total_pnl_pct") != seg.total_pnl_pct_raw


def test_fitness_metric_unrecognized_raises_value_error(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_for_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(ValueError, match="unrecognized fitness_metric"):
        optimize_fold(
            spec,
            base_dict=_base_dict(),
            strategy=_STRATEGY,
            space=_space(),
            n_trials=1,
            fitness_metric="not_a_real_metric",
            min_trades=1,
            seed=42,
            out_root=str(tmp_path / "out"),
            tmp_root=str(tmp_path / "tmp"),
            **_replay_kwargs(),
        )


def test_result_fields_match_best_trial(tmp_path, monkeypatch):
    """Best-fitness trial's is_metrics/params must be the ones on the FoldResult."""

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        # trial_1 has the highest sharpe among trials -> should be "best".
        if "trial_1_is" in output_dir:
            metrics_overrides = {"sharpe_ratio": 9.9}
        else:
            metrics_overrides = {}
        out = _write_synthetic_for_argv(argv)
        if metrics_overrides:
            with open(os.path.join(out, "metrics.json"), encoding="utf-8") as fh:
                m = json.load(fh)
            m.update(metrics_overrides)
            with open(os.path.join(out, "metrics.json"), "w", encoding="utf-8") as fh:
                json.dump(m, fh)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    result = optimize_fold(
        spec,
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=3,
        fitness_metric="sharpe_ratio",
        min_trades=1,
        seed=42,
        out_root=str(tmp_path / "out"),
        tmp_root=str(tmp_path / "tmp"),
        **_replay_kwargs(),
    )

    assert result.is_metrics.sharpe_ratio == 9.9
    assert "stop_loss.value" in result.params


def test_all_trials_pruned_raises_wfo_error_not_value_error(tmp_path, monkeypatch):
    """FIX 1 — every trial below min_trades must raise a clean WfoError, not
    a raw ValueError from `study.best_trial` on an all-pruned study."""

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_for_argv(argv, total_trades=0)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    with pytest.raises(WfoError, match="all .* trials pruned"):
        optimize_fold(
            spec,
            base_dict=_base_dict(),
            strategy=_STRATEGY,
            space=_space(),
            n_trials=3,
            fitness_metric="sharpe_ratio",
            min_trades=5,
            seed=42,
            out_root=str(tmp_path / "out"),
            tmp_root=str(tmp_path / "tmp"),
            **_replay_kwargs(),
        )


def test_non_finite_fitness_trial_is_pruned_not_selected(tmp_path, monkeypatch):
    """FIX 3 — a trial whose fitness metric (profit_factor) is inf must be
    pruned: excluded from best-trial selection AND from n_completed_trials/DSR."""

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        out = _write_synthetic_for_argv(argv, total_trades=5)
        if "trial_1_is" in output_dir:
            with open(os.path.join(out, "metrics.json"), encoding="utf-8") as fh:
                m = json.load(fh)
            m["profit_factor"] = float("inf")
            with open(os.path.join(out, "metrics.json"), "w", encoding="utf-8") as fh:
                json.dump(m, fh)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    spec = _fold_spec()
    result = optimize_fold(
        spec,
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=3,
        fitness_metric="profit_factor",
        min_trades=1,
        seed=42,
        out_root=str(tmp_path / "out"),
        tmp_root=str(tmp_path / "tmp"),
        **_replay_kwargs(),
    )

    assert result.n_completed_trials == 2  # trial_1 pruned for inf fitness
    assert len(result.candidate_params) == 2


def test_fold_trials_tmp_dir_removed_after_optimize_fold_output_dirs_kept(tmp_path, monkeypatch):
    """FIX 5 — per-trial variant YAML dirs under tmp_root are removed after
    the fold completes; the fold output dirs under out_root remain."""

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_for_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    out_root = str(tmp_path / "out")
    tmp_root = str(tmp_path / "tmp")
    spec = _fold_spec()
    optimize_fold(
        spec,
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=3,
        fitness_metric="sharpe_ratio",
        min_trades=1,
        seed=42,
        out_root=out_root,
        tmp_root=tmp_root,
        **_replay_kwargs(),
    )

    for trial_num in range(3):
        assert not os.path.isdir(os.path.join(tmp_root, f"fold_0_trial_{trial_num}"))
    assert not os.path.isdir(os.path.join(tmp_root, "fold_0_best"))

    for trial_num in range(3):
        assert os.path.isdir(os.path.join(out_root, f"fold_0_trial_{trial_num}_is"))
    assert os.path.isdir(os.path.join(out_root, "fold_0_oos"))


def test_trial_out_dir_residue_raises_wfo_error_not_file_exists_error(tmp_path, monkeypatch):
    """GROUP B (judgment-day round 3): the per-trial `out_dir` cleanup used
    to call bare `shutil.rmtree(out_dir, ignore_errors=True)` followed by
    `os.makedirs(out_dir)` WITHOUT `exist_ok=True` and without the E3
    residue guard `_scoped_rmtree` already has. On Windows a locked-file
    residue left rmtree's ignore_errors silently swallowed made
    `os.makedirs` raise a bare `FileExistsError` that escapes `optimize_fold`
    entirely (not a `WfoError`) — conflating an infra failure with a
    generic crash. This must now route through `_scoped_rmtree`, which
    raises `WfoError` on residue."""

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called when trial out_dir residue guard fires")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)
    # Simulate a locked file that ignore_errors=True rmtree cannot remove.
    monkeypatch.setattr("backend_nautilus.analysis.wfo.optimizer.shutil.rmtree", lambda *a, **k: None)

    out_root = str(tmp_path / "out")
    out_dir = os.path.join(out_root, "fold_0_trial_0_is")
    os.makedirs(out_dir)
    with open(os.path.join(out_dir, "locked_file.txt"), "w", encoding="utf-8") as fh:
        fh.write("residue")

    spec = _fold_spec()
    with pytest.raises(WfoError, match="residue"):
        optimize_fold(
            spec,
            base_dict=_base_dict(),
            strategy=_STRATEGY,
            space=_space(),
            n_trials=1,
            fitness_metric="sharpe_ratio",
            min_trades=1,
            seed=42,
            out_root=out_root,
            tmp_root=str(tmp_path / "tmp"),
            **_replay_kwargs(),
        )


def test_trial_out_dir_fresh_create_still_works_with_exist_ok(tmp_path, monkeypatch):
    """Sanity: routing the trial out_dir cleanup through `_scoped_rmtree` +
    `os.makedirs(..., exist_ok=True)` must not regress the normal
    (non-residue) path — a fresh out_dir is still created and used."""

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_for_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    out_root = str(tmp_path / "out")
    spec = _fold_spec()
    result = optimize_fold(
        spec,
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=1,
        fitness_metric="sharpe_ratio",
        min_trades=1,
        seed=42,
        out_root=out_root,
        tmp_root=str(tmp_path / "tmp"),
        **_replay_kwargs(),
    )

    assert result.n_completed_trials == 1
    assert os.path.isdir(os.path.join(out_root, "fold_0_trial_0_is"))


def test_study_optimize_called_with_explicit_catch_empty_tuple(tmp_path, monkeypatch):
    """GROUP I1 (judgment-day round 3): `study.optimize(...)` relies on
    Optuna's CURRENT default of `catch=()` (no exception type is demoted to
    a pruned trial) — this invariant is load-bearing (see this module's
    docstring: a fidelity WfoError must abort the whole run, never become a
    pruned trial) but was never pinned explicitly. A future Optuna version
    changing its default could silently swallow a WfoError. Pass
    `catch=()` explicitly so the invariant can never silently drift."""

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_for_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    captured_kwargs = {}
    real_optimize = optuna.study.Study.optimize

    def spy_optimize(self, func, n_trials=None, **kwargs):
        captured_kwargs.update(kwargs)
        return real_optimize(self, func, n_trials=n_trials, **kwargs)

    monkeypatch.setattr(optuna.study.Study, "optimize", spy_optimize)

    spec = _fold_spec()
    optimize_fold(
        spec,
        base_dict=_base_dict(),
        strategy=_STRATEGY,
        space=_space(),
        n_trials=1,
        fitness_metric="sharpe_ratio",
        min_trades=1,
        seed=42,
        out_root=str(tmp_path / "out"),
        tmp_root=str(tmp_path / "tmp"),
        **_replay_kwargs(),
    )

    assert "catch" in captured_kwargs
    assert captured_kwargs["catch"] == ()
