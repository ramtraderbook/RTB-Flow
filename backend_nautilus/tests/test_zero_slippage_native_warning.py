"""Tests for L1 (fill-fidelity R2): zero-slippage warnings on the native
(nautilus_trade_fill) lane.

--slippage-pct 0 (or slippage_pct=0 via API) legitimately silences the
post-hoc execution haircut. This must never be blocked (0 is a valid,
explicit operator choice — flooring it would silently override that
choice), but it MUST be surfaced loudly: a VALIDATED verdict produced under
slippage_pct=0 is execution-cost-blind.

Covers three call sites:
- scripts/run_wfo_nautilus.py::_run (stderr WARNING)
- scripts/run_backtest_nautilus.py::_should_warn_zero_slippage_native (pure predicate)
- backend_nautilus/api/backtest_routes.py::_should_warn_zero_slippage_native (pure predicate)
"""

from __future__ import annotations

import importlib.util
import os

import pytest

_SCRIPTS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
)


def _load_module(filename: str, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, os.path.join(_SCRIPTS_DIR, filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── run_backtest_nautilus.py::_should_warn_zero_slippage_native ───────────────


def test_run_backtest_nautilus_predicate_fires_for_native_zero_slippage():
    cli = _load_module("run_backtest_nautilus.py", "run_backtest_nautilus_under_test_l1")
    assert cli._should_warn_zero_slippage_native("nautilus_trade_fill", 0.0) is True
    assert cli._should_warn_zero_slippage_native("nautilus_trade_fill", 0) is True


def test_run_backtest_nautilus_predicate_silent_for_normal_slippage():
    cli = _load_module("run_backtest_nautilus.py", "run_backtest_nautilus_under_test_l1_2")
    assert cli._should_warn_zero_slippage_native("nautilus_trade_fill", 0.01) is False


def test_run_backtest_nautilus_predicate_silent_for_compat_mode():
    cli = _load_module("run_backtest_nautilus.py", "run_backtest_nautilus_under_test_l1_3")
    # compat_fixed_slippage legitimately uses slippage_pct=0 sometimes —
    # never warn for a non-native execution mode.
    assert cli._should_warn_zero_slippage_native("compat_fixed_slippage", 0.0) is False


# ── R3-004: unified <= 0 predicate + negative-slippage rejection ──────────────


def test_run_backtest_nautilus_predicate_fires_for_native_negative_slippage():
    """The predicate itself is `<= 0` (matches WFO), so it would also fire
    for a negative value in isolation -- but a negative slippage_pct never
    reaches this predicate in the real CLI flow because it's rejected at
    input validation first (see test_run_backtest_nautilus_rejects_negative_slippage)."""
    cli = _load_module("run_backtest_nautilus.py", "run_backtest_nautilus_under_test_l1_4")
    assert cli._should_warn_zero_slippage_native("nautilus_trade_fill", -0.01) is True


def test_run_backtest_nautilus_rejects_negative_slippage():
    cli = _load_module("run_backtest_nautilus.py", "run_backtest_nautilus_under_test_l1_5")
    with pytest.raises(ValueError, match="must be >= 0"):
        cli._validate_slippage_pct(-0.01)


def test_run_backtest_nautilus_accepts_zero_and_positive_slippage():
    cli = _load_module("run_backtest_nautilus.py", "run_backtest_nautilus_under_test_l1_6")
    cli._validate_slippage_pct(0.0)  # must not raise
    cli._validate_slippage_pct(0.01)  # must not raise


# ── L-test-ii: NaN/inf --slippage-pct rejection, byte-identical twins ──────
# Coverage-only: `_validate_slippage_pct` already guards `math.isfinite` in
# both `run_backtest_nautilus.py` and `run_wfo_nautilus.py` (their docstrings
# claim they're kept byte-identical) -- these tests freeze that claim so a
# future edit to one without the other regresses loudly.

_NONFINITE_FIXTURE = (float("nan"), float("inf"), float("-inf"))


@pytest.mark.parametrize("bad_value", _NONFINITE_FIXTURE)
def test_run_backtest_nautilus_rejects_nonfinite_slippage(bad_value):
    cli = _load_module(
        "run_backtest_nautilus.py", f"run_backtest_nautilus_under_test_l1_nonfinite_{bad_value}"
    )
    with pytest.raises(ValueError, match="finite number"):
        cli._validate_slippage_pct(bad_value)


@pytest.mark.parametrize("bad_value", _NONFINITE_FIXTURE)
def test_run_wfo_nautilus_rejects_nonfinite_slippage(bad_value):
    cli = _load_module(
        "run_wfo_nautilus.py", f"run_wfo_nautilus_under_test_l1_nonfinite_{bad_value}"
    )
    with pytest.raises(ValueError, match="finite number"):
        cli._validate_slippage_pct(bad_value)


# ── backend_nautilus/api/backtest_routes.py::_should_warn_zero_slippage_native ─


def test_api_predicate_fires_for_native_zero_slippage():
    from backend_nautilus.api.backtest_routes import _should_warn_zero_slippage_native

    assert _should_warn_zero_slippage_native("nautilus_trade_fill", 0.0) is True


def test_api_predicate_silent_for_normal_slippage():
    from backend_nautilus.api.backtest_routes import _should_warn_zero_slippage_native

    assert _should_warn_zero_slippage_native("nautilus_trade_fill", 0.02) is False


def test_api_predicate_silent_for_compat_mode():
    from backend_nautilus.api.backtest_routes import _should_warn_zero_slippage_native

    assert _should_warn_zero_slippage_native("compat_fixed_slippage", 0.0) is False


def test_api_predicate_fires_for_native_negative_slippage():
    """R3-004: predicate unified to <= 0 (matches CLI/WFO). In practice a
    negative slippage_pct never reaches here -- it's already rejected with a
    400 at the RunBody validation gate (see test_api_backtest.py)."""
    from backend_nautilus.api.backtest_routes import _should_warn_zero_slippage_native

    assert _should_warn_zero_slippage_native("nautilus_trade_fill", -0.01) is True


# ── run_wfo_nautilus.py::_run stderr WARNING ───────────────────────────────────


def _load_wfo_cli_module():
    spec = importlib.util.spec_from_file_location(
        "run_wfo_nautilus_under_test_l1", os.path.join(_SCRIPTS_DIR, "run_wfo_nautilus.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_wfo_zero_slippage_prints_warning(tmp_path, monkeypatch, capsys):
    cli = _load_wfo_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    def fake_run_fold(spec, **kwargs):
        from backend_nautilus.analysis.wfo.contracts import FoldResult, SegmentMetrics

        seg = SegmentMetrics(
            total_pnl_pct=1.0,
            total_pnl=5.0,
            total_trades=1,
            win_rate=1.0,
            sharpe_ratio=0.1,
            execution_mode="nautilus_trade_fill",
            validation_status="VALIDATED",
            source_dir=str(tmp_path),
        )
        return FoldResult(
            fold_id=spec.fold_id,
            is_metrics=seg,
            oos_metrics=seg,
            decay_pct=0.0,
            is_window=[spec.is_from, spec.is_to],
            oos_window=[spec.oos_from, spec.oos_to],
            gap_days=int(spec.gap_days),
        )

    monkeypatch.setattr(cli, "run_fold", fake_run_fold)

    output_path = str(tmp_path / "wfo.json")
    cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "1",
            "--slippage-pct", "0",
            "--yes",
            "--output", output_path,
        ]
    )
    captured = capsys.readouterr()
    assert "WARNING" in captured.err
    assert "execution haircut disabled" in captured.err


def test_wfo_rejects_negative_slippage_upfront_via_validate_fn():
    """R3: run_wfo_nautilus.py carries its own _validate_slippage_pct,
    mirroring run_backtest_nautilus.py's."""
    cli = _load_wfo_cli_module()
    with pytest.raises(ValueError, match="must be >= 0"):
        cli._validate_slippage_pct(-0.01)
    cli._validate_slippage_pct(0.0)  # must not raise
    cli._validate_slippage_pct(0.01)  # must not raise


def test_wfo_negative_slippage_exits_before_any_fold_runs(tmp_path, monkeypatch, capsys):
    """R3: a negative --slippage-pct on the WFO CLI must be rejected upfront
    (non-zero exit) BEFORE any fold subprocess/run_fold call happens -- not
    deep inside a per-fold subprocess."""
    cli = _load_wfo_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    fold_calls = []

    def fake_run_fold(spec, **kwargs):
        fold_calls.append(spec)
        raise AssertionError("run_fold must never be called for a rejected CLI arg")

    monkeypatch.setattr(cli, "run_fold", fake_run_fold)

    output_path = str(tmp_path / "wfo.json")
    with pytest.raises(SystemExit) as exc_info:
        cli.main(
            [
                "--strategy", "momentum_long",
                "--from", "2026-02-13",
                "--to", "2026-05-31",
                "--k-folds", "1",
                "--slippage-pct", "-0.01",
                "--yes",
                "--output", output_path,
            ]
        )
    assert exc_info.value.code == 2
    assert fold_calls == []
    captured = capsys.readouterr()
    assert "must be >= 0" in captured.err


def test_wfo_normal_slippage_does_not_print_zero_slippage_warning(tmp_path, monkeypatch, capsys):
    cli = _load_wfo_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    def fake_run_fold(spec, **kwargs):
        from backend_nautilus.analysis.wfo.contracts import FoldResult, SegmentMetrics

        seg = SegmentMetrics(
            total_pnl_pct=1.0,
            total_pnl=5.0,
            total_trades=1,
            win_rate=1.0,
            sharpe_ratio=0.1,
            execution_mode="nautilus_trade_fill",
            validation_status="VALIDATED",
            source_dir=str(tmp_path),
        )
        return FoldResult(
            fold_id=spec.fold_id,
            is_metrics=seg,
            oos_metrics=seg,
            decay_pct=0.0,
            is_window=[spec.is_from, spec.is_to],
            oos_window=[spec.oos_from, spec.oos_to],
            gap_days=int(spec.gap_days),
        )

    monkeypatch.setattr(cli, "run_fold", fake_run_fold)

    output_path = str(tmp_path / "wfo.json")
    cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "1",
            "--slippage-pct", "0.01",
            "--yes",
            "--output", output_path,
        ]
    )
    captured = capsys.readouterr()
    assert "execution haircut disabled" not in captured.err
