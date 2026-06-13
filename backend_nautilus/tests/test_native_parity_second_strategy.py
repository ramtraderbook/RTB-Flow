from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir
from backend_nautilus.tests.test_native_parity import (
    DAY,
    PROJECT_ROOT,
    _build_backtest_cmd,
    _compare_parity,
    _entry_seconds,
    _load_backtest_outputs,
    _run_backtest_subprocess,
)
from backend_nautilus.tests.test_parity_ci_gate import _normalize_exit_reason

FIXTURE_DAY = DAY
FIXTURE_MAX_TICKS = 50_000
STRATEGY = "05142026_test_generator_manual_vah_position_only"
REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{FIXTURE_DAY}.parquet",)


def _build_fixture_smoke_cmd(*, data_dir: Path, output_dir: Path) -> list[str]:
    base_cmd = _build_backtest_cmd(
        strategy=STRATEGY,
        day=FIXTURE_DAY,
        data_dir=data_dir,
        output_dir=output_dir,
    )
    planner_mode_index = base_cmd.index("--planner-mode") + 1
    base_cmd[planner_mode_index] = "strict"
    return [
        *base_cmd,
        "--max-ticks",
        str(FIXTURE_MAX_TICKS),
    ]


def _fixture_smoke_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(PROJECT_ROOT), env.get("PYTHONPATH", "")])
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run_fixture_smoke(tmp_path: Path) -> dict[str, Any]:
    data_dir = resolve_data_dir(REQUIRED_DATA_FILES)
    env = _fixture_smoke_env()
    compat_dir = tmp_path / "compat"
    native_dir = tmp_path / "native"
    compat_cmd = _build_fixture_smoke_cmd(data_dir=data_dir, output_dir=compat_dir)
    native_cmd = _build_fixture_smoke_cmd(data_dir=data_dir, output_dir=native_dir)

    compat_result = _run_backtest_subprocess(
        base_cmd=compat_cmd,
        execution_mode="compat_fixed_slippage",
        env=env,
    )
    native_result = _run_backtest_subprocess(
        base_cmd=native_cmd,
        execution_mode="nautilus_trade_fill",
        env=env,
    )

    assert compat_result.returncode == 0, compat_result.stderr[-3000:]
    assert native_result.returncode == 0, native_result.stderr[-3000:]

    compat_outputs = _load_backtest_outputs(compat_dir)
    native_outputs = _load_backtest_outputs(native_dir)

    return {
        "data_dir": data_dir,
        "compat": compat_outputs,
        "native": native_outputs,
        "parity": _compare_parity(native_outputs["metrics"], compat_outputs["metrics"]),
    }


def test_build_fixture_smoke_cmd_targets_vah_strategy_with_strict_planner(tmp_path):
    cmd = _build_fixture_smoke_cmd(data_dir=tmp_path, output_dir=tmp_path)

    assert "05142026_test_generator_manual_vah_position_only" in cmd
    assert cmd[cmd.index("--planner-mode") + 1] == "strict"
    assert cmd[-2:] == ["--max-ticks", str(FIXTURE_MAX_TICKS)]


def test_vah_fixture_smoke_requires_non_zero_trades_and_keeps_pnl_diagnostic_only(
    tmp_path,
):
    result = _run_fixture_smoke(tmp_path)

    assert (result["data_dir"] / REQUIRED_DATA_FILES[0]).exists()
    assert result["compat"]["metrics"]["validation_status"] == "VALIDATED"
    assert result["native"]["metrics"]["validation_status"] == "VALIDATED"
    assert result["compat"]["metrics"]["actor_plan"]["advisory_unsupported_count"] == 0
    assert result["native"]["metrics"]["actor_plan"]["advisory_unsupported_count"] == 0
    assert result["compat"]["metrics"]["total_trades"] == 1
    assert result["native"]["metrics"]["total_trades"] == 1
    assert result["parity"]["checks"]["trade_count"]["ok"] is True
    assert result["parity"]["checks"]["total_pnl"]["informational_only"] is True

    compat_closed = sorted(result["compat"]["closed_trades"], key=_entry_seconds)
    native_closed = sorted(result["native"]["closed_trades"], key=_entry_seconds)

    assert len(compat_closed) == len(native_closed) == 1
    assert [trade.get("direction") for trade in compat_closed] == [
        trade.get("direction") for trade in native_closed
    ]
    assert [trade.get("exit_reason") for trade in compat_closed] == [
        _normalize_exit_reason(trade.get("exit_reason")) for trade in native_closed
    ]
