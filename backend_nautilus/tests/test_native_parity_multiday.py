from __future__ import annotations

import json
import math
import os
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from backend_nautilus.tests.test_native_parity import (
    PROJECT_ROOT,
    _build_backtest_cmd,
    _compare_parity,
    _entry_seconds,
    _load_backtest_outputs,
    _run_backtest_subprocess,
)
from backend_nautilus.tests.test_parity_ci_gate import _normalize_exit_reason

ANCHOR_DAY = "2026-03-10"
STRATEGIES = (
    "05152026_diagnostic_vwap_tap_fidelity",
    "05142026_test_generator_manual_vah_position_only",
)
BAR_S = 300


def _parse_day(value: str) -> date:
    return date.fromisoformat(value)


def _list_available_days(data_dir: Path) -> list[str]:
    if not data_dir.exists():
        return []

    available_days: list[str] = []
    for path in data_dir.glob("*.parquet"):
        try:
            _parse_day(path.stem)
        except ValueError:
            continue
        available_days.append(path.stem)
    return sorted(available_days)


def _partition_contiguous_days(available_days: list[str]) -> list[list[str]]:
    days = sorted(dict.fromkeys(available_days))
    if not days:
        return []

    blocks: list[list[str]] = [[days[0]]]
    for day in days[1:]:
        if _parse_day(day) - _parse_day(blocks[-1][-1]) == timedelta(days=1):
            blocks[-1].append(day)
        else:
            blocks.append([day])
    return blocks


def _select_contiguous_window(
    available_days: list[str],
    *,
    anchor_day: str = ANCHOR_DAY,
    window_size: int = 3,
) -> list[str]:
    anchor = _parse_day(anchor_day)
    candidates: list[tuple[tuple[int, int, int, str], list[str]]] = []

    for block in _partition_contiguous_days(available_days):
        if len(block) < window_size:
            continue
        for start in range(len(block) - window_size + 1):
            window = block[start : start + window_size]
            parsed = [_parse_day(day) for day in window]
            contains_anchor = anchor_day in window
            center_distance = abs((parsed[window_size // 2] - anchor).days)
            closest_distance = min(abs((day - anchor).days) for day in parsed)
            candidates.append(
                (
                    (
                        0 if contains_anchor else 1,
                        center_distance,
                        closest_distance,
                        window[0],
                    ),
                    window,
                )
            )

    if not candidates:
        return []
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _build_characterization_grid(
    *,
    selected_days: list[str],
    strategies: tuple[str, ...] = STRATEGIES,
    available_days: set[str],
) -> list[dict[str, Any]]:
    cells: list[dict[str, Any]] = []
    for day in selected_days:
        for strategy in strategies:
            has_data = day in available_days
            cells.append(
                {
                    "day": day,
                    "strategy": strategy,
                    "status": "pending" if has_data else "untested",
                    "reason": None if has_data else "missing_data",
                }
            )
    return cells


def discover_local_parity_plan(
    data_dir: Path,
    *,
    anchor_day: str = ANCHOR_DAY,
    window_size: int = 3,
    strategies: tuple[str, ...] = STRATEGIES,
) -> dict[str, Any]:
    available_days = _list_available_days(data_dir)
    selected_days = _select_contiguous_window(
        available_days,
        anchor_day=anchor_day,
        window_size=window_size,
    )
    return {
        "available_days": available_days,
        "selected_days": selected_days,
        "cells": _build_characterization_grid(
            selected_days=selected_days,
            strategies=strategies,
            available_days=set(available_days),
        ),
    }


def _zero_pnl_divergence() -> dict[str, float]:
    return {
        "median_pct": 0.0,
        "p95_pct": 0.0,
        "max_pct": 0.0,
        "sign_flip_rate": 0.0,
    }


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, math.ceil(len(ordered) * pct) - 1)
    return float(ordered[index])


def _pct_divergence(native_pnl: float, compat_pnl: float) -> float:
    if abs(compat_pnl) < 1e-9:
        return 0.0 if abs(native_pnl) < 1e-9 else 100.0
    return abs(native_pnl - compat_pnl) / abs(compat_pnl) * 100.0


def _compute_pnl_divergence(
    native_closed: list[dict[str, Any]],
    compat_closed: list[dict[str, Any]],
) -> tuple[dict[str, float], list[float], list[int]]:
    pct_diffs: list[float] = []
    sign_flips: list[int] = []
    for native_trade, compat_trade in zip(native_closed, compat_closed, strict=False):
        native_pnl = float(native_trade.get("pnl_net", 0) or 0)
        compat_pnl = float(compat_trade.get("pnl_net", 0) or 0)
        pct_diffs.append(_pct_divergence(native_pnl, compat_pnl))
        sign_flips.append(
            int(
                native_pnl != 0
                and compat_pnl != 0
                and (native_pnl > 0) != (compat_pnl > 0)
            )
        )

    if not pct_diffs:
        return _zero_pnl_divergence(), [], []

    summary = {
        "median_pct": _percentile(pct_diffs, 0.5),
        "p95_pct": _percentile(pct_diffs, 0.95),
        "max_pct": max(pct_diffs),
        "sign_flip_rate": sum(sign_flips) / len(sign_flips),
    }
    return summary, pct_diffs, sign_flips


def _aggregate_pnl_divergence(cells: list[dict[str, Any]]) -> dict[str, float]:
    pct_diffs: list[float] = []
    sign_flips: list[int] = []
    fallback_stats: list[dict[str, float]] = []

    for cell in cells:
        if cell.get("status") == "untested":
            continue
        pct_samples = list(cell.get("_pnl_pct_samples") or [])
        flip_samples = list(cell.get("_sign_flip_samples") or [])
        if pct_samples:
            pct_diffs.extend(pct_samples)
            sign_flips.extend(flip_samples)
            continue
        fallback_stats.append(
            dict(cell.get("pnl_divergence") or _zero_pnl_divergence())
        )

    if pct_diffs:
        return {
            "median_pct": _percentile(pct_diffs, 0.5),
            "p95_pct": _percentile(pct_diffs, 0.95),
            "max_pct": max(pct_diffs),
            "sign_flip_rate": sum(sign_flips) / len(sign_flips) if sign_flips else 0.0,
        }
    if not fallback_stats:
        return _zero_pnl_divergence()

    return {
        "median_pct": _percentile([stat["median_pct"] for stat in fallback_stats], 0.5),
        "p95_pct": _percentile([stat["p95_pct"] for stat in fallback_stats], 0.95),
        "max_pct": max(stat["max_pct"] for stat in fallback_stats),
        "sign_flip_rate": sum(stat["sign_flip_rate"] for stat in fallback_stats)
        / len(fallback_stats),
    }


def build_characterization_report(
    *,
    run_date: str,
    selected_days: list[str],
    strategies: tuple[str, ...],
    cells: list[dict[str, Any]],
) -> dict[str, Any]:
    serializable_cells = []
    for cell in cells:
        serializable_cells.append(
            {key: value for key, value in cell.items() if not key.startswith("_")}
        )

    return {
        "run_date": run_date,
        "gate_scope": "nightly",
        "grid": {
            "days": selected_days,
            "strategies": list(strategies),
        },
        "cells": serializable_cells,
        "aggregate": {
            "by_strategy": {
                strategy: _aggregate_pnl_divergence(
                    [cell for cell in cells if cell.get("strategy") == strategy]
                )
                for strategy in strategies
            },
            "by_day": {
                day: _aggregate_pnl_divergence(
                    [cell for cell in cells if cell.get("day") == day]
                )
                for day in selected_days
            },
            "overall": _aggregate_pnl_divergence(cells),
        },
    }


def write_characterization_report(
    report: dict[str, Any],
    *,
    results_root: Path = PROJECT_ROOT,
) -> Path:
    report_path = (
        Path(results_root)
        / "results"
        / "parity_characterization"
        / f"{report['run_date']}.json"
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report_path


def _build_nightly_backtest_cmd(
    *,
    strategy: str,
    day: str,
    data_dir: Path,
    output_dir: Path,
) -> list[str]:
    cmd = _build_backtest_cmd(
        strategy=strategy,
        day=day,
        data_dir=data_dir,
        output_dir=output_dir,
    )
    planner_mode = "strict" if strategy == STRATEGIES[1] else "warn"
    cmd[cmd.index("--planner-mode") + 1] = planner_mode
    return cmd


def _nightly_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(PROJECT_ROOT), env.get("PYTHONPATH", "")])
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _structural_parity(
    native_closed: list[dict[str, Any]],
    compat_closed: list[dict[str, Any]],
) -> dict[str, Any]:
    trade_count_ok = len(native_closed) == len(compat_closed)
    direction_sequence_ok = [trade.get("direction") for trade in native_closed] == [
        trade.get("direction") for trade in compat_closed
    ]
    timestamp_order_sane = trade_count_ok and all(
        abs(_entry_seconds(native_trade) - _entry_seconds(compat_trade)) <= BAR_S
        for native_trade, compat_trade in zip(
            native_closed, compat_closed, strict=False
        )
    )
    exit_reasons_ok = [
        _normalize_exit_reason(trade.get("exit_reason")) for trade in native_closed
    ] == [trade.get("exit_reason") for trade in compat_closed]
    verdict = (
        "passed"
        if trade_count_ok
        and direction_sequence_ok
        and timestamp_order_sane
        and exit_reasons_ok
        else "failed"
    )
    return {
        "verdict": verdict,
        "trade_count_ok": trade_count_ok,
        "direction_sequence_ok": direction_sequence_ok,
        "timestamp_order_sane": timestamp_order_sane,
        "exit_reasons_ok": exit_reasons_ok,
    }


def _run_characterization_cell(
    day: str, strategy: str, data_dir: Path
) -> dict[str, Any]:
    env = _nightly_env()
    with (
        tempfile.TemporaryDirectory() as compat_dir,
        tempfile.TemporaryDirectory() as native_dir,
    ):
        compat_output_dir = Path(compat_dir)
        native_output_dir = Path(native_dir)
        compat_cmd = _build_nightly_backtest_cmd(
            strategy=strategy,
            day=day,
            data_dir=data_dir,
            output_dir=compat_output_dir,
        )
        native_cmd = _build_nightly_backtest_cmd(
            strategy=strategy,
            day=day,
            data_dir=data_dir,
            output_dir=native_output_dir,
        )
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

        compat_outputs = _load_backtest_outputs(compat_output_dir)
        native_outputs = _load_backtest_outputs(native_output_dir)
        compat_closed = sorted(compat_outputs["closed_trades"], key=_entry_seconds)
        native_closed = sorted(native_outputs["closed_trades"], key=_entry_seconds)
        structural = _structural_parity(native_closed, compat_closed)
        pnl_divergence, pct_samples, sign_flip_samples = _compute_pnl_divergence(
            native_closed,
            compat_closed,
        )
        return {
            "day": day,
            "strategy": strategy,
            "status": "passed" if structural["verdict"] == "passed" else "failed",
            "reason": None,
            "structural_parity": structural,
            "parity": _compare_parity(
                native_outputs["metrics"],
                compat_outputs["metrics"],
            ),
            "pnl_divergence": pnl_divergence,
            "_pnl_pct_samples": pct_samples,
            "_sign_flip_samples": sign_flip_samples,
        }


def run_nightly_characterization_report(
    *,
    run_date: str,
    results_root: Path = PROJECT_ROOT,
    data_root: Path = PROJECT_ROOT / "data",
) -> tuple[Path, dict[str, Any]]:
    agg_trades_dir = Path(data_root) / "btcusdt" / "aggTrades"
    plan = discover_local_parity_plan(agg_trades_dir)
    cells: list[dict[str, Any]] = []
    for cell in plan["cells"]:
        if cell["status"] == "untested":
            cells.append(
                {
                    **cell,
                    "structural_parity": {
                        "verdict": "untested",
                        "trade_count_ok": False,
                        "direction_sequence_ok": False,
                        "timestamp_order_sane": False,
                        "exit_reasons_ok": False,
                    },
                    "pnl_divergence": _zero_pnl_divergence(),
                }
            )
            continue
        cells.append(
            _run_characterization_cell(cell["day"], cell["strategy"], Path(data_root))
        )

    report = build_characterization_report(
        run_date=run_date,
        selected_days=plan["selected_days"],
        strategies=STRATEGIES,
        cells=cells,
    )
    report_path = write_characterization_report(report, results_root=results_root)
    return report_path, report


def test_select_contiguous_window_prefers_anchor_when_available():
    window = _select_contiguous_window(
        [
            "2026-03-07",
            "2026-03-08",
            "2026-03-09",
            "2026-03-10",
            "2026-03-11",
        ],
        anchor_day=ANCHOR_DAY,
        window_size=3,
    )

    assert window == ["2026-03-09", "2026-03-10", "2026-03-11"]


def test_select_contiguous_window_falls_back_to_nearest_available_block():
    window = _select_contiguous_window(
        [
            "2026-03-04",
            "2026-03-05",
            "2026-03-06",
            "2026-03-12",
            "2026-03-13",
            "2026-03-14",
        ],
        anchor_day=ANCHOR_DAY,
        window_size=3,
    )

    assert window == ["2026-03-12", "2026-03-13", "2026-03-14"]


def test_build_characterization_grid_marks_missing_cells_untested():
    cells = _build_characterization_grid(
        selected_days=["2026-03-09", "2026-03-10", "2026-03-11"],
        strategies=STRATEGIES,
        available_days={"2026-03-09", "2026-03-11"},
    )

    assert len(cells) == 6
    assert cells[0] == {
        "day": "2026-03-09",
        "strategy": "05152026_diagnostic_vwap_tap_fidelity",
        "status": "pending",
        "reason": None,
    }
    assert cells[2] == {
        "day": "2026-03-10",
        "strategy": "05152026_diagnostic_vwap_tap_fidelity",
        "status": "untested",
        "reason": "missing_data",
    }
    assert cells[3] == {
        "day": "2026-03-10",
        "strategy": "05142026_test_generator_manual_vah_position_only",
        "status": "untested",
        "reason": "missing_data",
    }


def test_list_available_days_ignores_non_iso_fixture_stems(tmp_path):
    (tmp_path / "2026-03-09.parquet").write_text("", encoding="utf-8")
    (tmp_path / "2026-03-10_50k.parquet").write_text("", encoding="utf-8")
    (tmp_path / "README.txt").write_text("", encoding="utf-8")

    assert _list_available_days(tmp_path) == ["2026-03-09"]


def test_discover_local_parity_plan_uses_real_data_window_when_available():
    plan = discover_local_parity_plan(Path("data/btcusdt/aggTrades"))

    if plan["available_days"]:
        assert plan["selected_days"] == ["2026-03-09", "2026-03-10", "2026-03-11"]
        assert len(plan["cells"]) == 6
        assert {cell["strategy"] for cell in plan["cells"]} == set(STRATEGIES)
    else:
        assert plan["selected_days"] == []
        assert plan["cells"] == []


def test_build_characterization_report_keeps_untested_and_diagnostic_pnl_fields():
    cells = [
        {
            "day": "2026-03-09",
            "strategy": STRATEGIES[0],
            "status": "passed",
            "reason": None,
            "structural_parity": {
                "verdict": "passed",
                "trade_count_ok": True,
                "direction_sequence_ok": True,
                "timestamp_order_sane": True,
                "exit_reasons_ok": True,
            },
            "pnl_divergence": {
                "median_pct": 10.0,
                "p95_pct": 12.0,
                "max_pct": 15.0,
                "sign_flip_rate": 0.0,
            },
        },
        {
            "day": "2026-03-10",
            "strategy": STRATEGIES[1],
            "status": "untested",
            "reason": "missing_data",
            "structural_parity": {
                "verdict": "untested",
                "trade_count_ok": False,
                "direction_sequence_ok": False,
                "timestamp_order_sane": False,
                "exit_reasons_ok": False,
            },
            "pnl_divergence": {
                "median_pct": 0.0,
                "p95_pct": 0.0,
                "max_pct": 0.0,
                "sign_flip_rate": 0.0,
            },
        },
    ]

    report = build_characterization_report(
        run_date="2026-06-12",
        selected_days=["2026-03-09", "2026-03-10", "2026-03-11"],
        strategies=STRATEGIES,
        cells=cells,
    )

    assert report["run_date"] == "2026-06-12"
    assert report["gate_scope"] == "nightly"
    assert report["grid"] == {
        "days": ["2026-03-09", "2026-03-10", "2026-03-11"],
        "strategies": list(STRATEGIES),
    }
    assert report["cells"][1]["status"] == "untested"
    assert report["cells"][1]["reason"] == "missing_data"
    assert report["aggregate"]["overall"] == {
        "median_pct": 10.0,
        "p95_pct": 12.0,
        "max_pct": 15.0,
        "sign_flip_rate": 0.0,
    }
    assert report["aggregate"]["by_strategy"][STRATEGIES[0]]["max_pct"] == 15.0
    assert report["aggregate"]["by_day"]["2026-03-10"] == {
        "median_pct": 0.0,
        "p95_pct": 0.0,
        "max_pct": 0.0,
        "sign_flip_rate": 0.0,
    }


def test_write_characterization_report_uses_run_date_json_path(tmp_path):
    report_path = write_characterization_report(
        build_characterization_report(
            run_date="2026-06-12",
            selected_days=["2026-03-09", "2026-03-10", "2026-03-11"],
            strategies=STRATEGIES,
            cells=[],
        ),
        results_root=tmp_path,
    )

    assert (
        report_path
        == tmp_path / "results" / "parity_characterization" / "2026-06-12.json"
    )
    assert report_path.exists()
