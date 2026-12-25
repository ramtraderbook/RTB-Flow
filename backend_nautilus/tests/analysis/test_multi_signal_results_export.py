"""Exporter for the read-only model results file (display only)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
EXPORTER = ROOT / "scripts" / "research" / "btc_multi_signal" / "live" / "export_results.py"


def _load_exporter():
    spec = importlib.util.spec_from_file_location("export_results", EXPORTER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _write_report(report_dir: Path, *, include_spot=True):
    report_dir.mkdir(parents=True, exist_ok=True)
    metrics = {
        "S 2018-19 spot TOTAL": {"trades": 192, "pf": 1.62, "wr": 55.73, "dd": 11.32, "anual": 20.71},
        "S 2018-19 spot 2018": {"trades": 90, "pf": 1.5},
        "A 2021-23 sin DOM TOTAL": {"trades": 171, "pf": 2.0, "wr": 48.54, "dd": 15.28, "anual": 21.84},
        "B 2024-26 con DOM TOTAL": {"trades": 221, "pf": 1.65, "wr": 47.06, "dd": 26.29, "anual": 19.32, "estanc_dias": 564, "estanc_fin": "2026-11-17"},
    }
    if not include_spot:
        metrics = {k: v for k, v in metrics.items() if not k.startswith("S ")}
    (report_dir / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    ui_data = {
        "note": "Datos reales del backtest de investigacion.",
        "trades_last": [
            {"open": "2026-06-24 20:00:00", "close": "2026-06-26 00:00:00", "side": "Corto",
             "hours": 28, "entry": 60211.9, "exit": 59794.2, "max_exposure": 20.9, "pnl_pct": 0.12},
            {"open": "2026-12-10 16:00:00", "close": "2026-12-15 00:00:00", "side": "Largo",
             "hours": 104, "entry": 47274.8, "exit": 45767.4, "max_exposure": 6.2, "pnl_pct": -0.01},
        ],
        "trades_total": 221,
        "equity_weekly": [["2024-01-01", 0.15, 0.0], ["2024-01-08", -1.09, 1.31]],
        "btc_weekly": [["2024-01-01", 43584.0]],
        "monthly": [["2024-01", -0.21], ["2024-02", 2.72]],
    }
    (report_dir / "ui_data.json").write_text(json.dumps(ui_data), encoding="utf-8")


def _write_stats(stats_path: Path):
    stats_path.parent.mkdir(parents=True, exist_ok=True)
    stats_path.write_text(json.dumps({
        "generated_at": "2026-12-25T15:10:00Z",
        "orders": 414,
        "verdict": "ok",
    }), encoding="utf-8")


def _write_nautilus_stats(stats_path: Path):
    stats_path.parent.mkdir(parents=True, exist_ok=True)
    for version, net_rows in (
        ("P1", [("2021-01-01", 0.0), ("2021-01-02", 100.0), ("2021-01-03", -200.0)]),
        ("P2", [("2024-01-01", 0.0), ("2024-01-02", 50.0)]),
    ):
        day_dir = stats_path.parent / version
        day_dir.mkdir(parents=True, exist_ok=True)
        lines = ["date,nautilus_net_bps,research_fixed_net_bps"]
        for date, bps in net_rows:
            lines.append(f"{date},{bps},{bps}")
        (day_dir / "daily.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    stats = {
        "schema": "btc_multi_signal_full_replay_stats_v1",
        "research_only": True,
        "generated_utc": "2026-12-25T16:58:35+00:00",
        "versions": {
            "P1": {
                "version": "P1",
                "model": "P1_no_DOM",
                "window": {"start": "2021-01-01", "end_exclusive": "2024-01-01"},
                "total": {
                    "days": 1095,
                    "total_return_simple_pct": 67.0,
                    "annual_return_simple_pct": 22.0,
                    "annual_return_compounded_pct": 23.5,
                    "compounded_total_pct": 88.0,
                    "sharpe": 1.5,
                    "sharpe_daily": 1.45,
                    "sortino": 2.45,
                    "max_drawdown_pct": 14.0,
                    "max_drawdown_daily_pct": 14.5,
                    "annual_return_over_drawdown": 1.57,
                    "stagnation_days": 215,
                    "stagnation_start": "2022-06-19",
                    "stagnation_end": "2023-01-19",
                    "stagnation_open": True,
                    "monthly": [
                        {"month": "2021-01", "net_pct": -1.0},
                        {"month": "2021-02", "net_pct": 3.0},
                    ],
                    "zero_lag_comparison": {"position_changes": {"nautilus_orders": 1000}},
                    "trades": {
                        "trades": 171,
                        "win_rate_pct": 47.95,
                        "profit_factor": 2.04,
                        "avg_win_pct": 1.61,
                        "avg_loss_pct": -0.73,
                        "best_trade_pct": 13.38,
                        "worst_trade_pct": -4.13,
                        "median_duration_h": 68.0,
                        "avg_duration_h": 115.6,
                        "longest_losing_streak": 6,
                        "long": {"trades": 86, "profit_factor": 2.14},
                        "short": {"trades": 85, "profit_factor": 1.93},
                    },
                },
            },
            "P2": {
                "version": "P2",
                "model": "P2_v1_DOM",
                "window": {"start": "2024-01-01", "end_exclusive": "2026-12-15"},
                "total": {
                    "days": 1079,
                    "total_return_simple_pct": 57.5,
                    "annual_return_simple_pct": 19.45,
                    "annual_return_compounded_pct": 19.94,
                    "compounded_total_pct": 71.18,
                    "sharpe": 1.326,
                    "sharpe_daily": 1.22,
                    "sortino": 1.94,
                    "max_drawdown_pct": 25.18,
                    "max_drawdown_daily_pct": 24.93,
                    "annual_return_over_drawdown": 0.77,
                    "stagnation_days": 559,
                    "stagnation_start": "2025-05-03",
                    "stagnation_end": "2026-11-12",
                    "stagnation_open": True,
                    "monthly": [
                        {"month": "2024-01", "net_pct": -0.3},
                        {"month": "2024-02", "net_pct": 3.0},
                        {"month": "2024-03", "net_pct": -4.2},
                    ],
                    "zero_lag_comparison": {"position_changes": {"nautilus_orders": 1033}},
                    "trades": {
                        "trades": 221,
                        "win_rate_pct": 47.06,
                        "profit_factor": 1.66,
                        "avg_win_pct": 1.39,
                        "avg_loss_pct": -0.75,
                        "best_trade_pct": 10.78,
                        "worst_trade_pct": -7.37,
                        "median_duration_h": 60.0,
                        "avg_duration_h": 87.76,
                        "longest_losing_streak": 9,
                        "long": {"trades": 101, "profit_factor": 1.68},
                        "short": {"trades": 120, "profit_factor": 1.63},
                    },
                },
            },
        },
    }
    stats_path.write_text(json.dumps(stats), encoding="utf-8")


def test_exporter_builds_periods_metrics_series_trades_with_metadata(tmp_path):
    export_results = _load_exporter()
    report_dir = tmp_path / "report"
    _write_report(report_dir)
    out = export_results.build_model_results(
        report_dir=report_dir,
        full_replay_stats_path=tmp_path / "full_replay" / "stats.json",
        now="2026-12-25T16:00:00Z",
    )

    assert out["approved_for_trading"] is False
    assert out["generated_at"] == "2026-12-25T16:00:00Z"
    assert "warning" in out
    bt = out["backtesting"]
    assert bt["source"]
    assert bt["generated_at"]

    periods = bt["periods"]["items"]
    assert [p["id"] for p in periods] == ["spot_2018_2019", "nodom_2021_2023", "dom_2024_2026"]
    assert [p["label"] for p in periods] == ["2018–19 spot · sin DOM", "2021–23 sin DOM", "2024–26 con DOM"]
    assert periods[0]["has_dom"] is False and periods[0]["market"] == "spot"
    assert periods[1]["has_dom"] is False and periods[1]["market"] == "perp"
    assert periods[2]["has_dom"] is True and periods[2]["market"] == "perp"
    assert periods[2]["metrics"]["trades"] == 221
    assert periods[2]["metrics"]["pf"] == pytest.approx(1.65)
    for period in periods:
        assert period["source"]
        assert period["generated_at"]

    assert bt["metrics"]["source"]
    assert bt["metrics"]["generated_at"]
    assert bt["metrics"]["data"]["B 2024-26 con DOM TOTAL"]["sharpe"] if "sharpe" in bt["metrics"]["data"]["B 2024-26 con DOM TOTAL"] else True
    assert "A 2021-23 sin DOM TOTAL" in bt["metrics"]["data"]

    assert bt["equity"]["series"] == [["2024-01-01", 0.15, 0.0], ["2024-01-08", -1.09, 1.31]]
    assert bt["equity"]["source"] and bt["equity"]["generated_at"]
    assert bt["drawdown"]["series"] == [["2024-01-01", 0.0], ["2024-01-08", 1.31]]
    assert bt["drawdown"]["source"] and bt["drawdown"]["generated_at"]
    assert bt["monthly"]["series"] == [["2024-01", -0.21], ["2024-02", 2.72]]
    assert bt["monthly"]["source"] and bt["monthly"]["generated_at"]
    assert len(bt["trades"]["items"]) == 2
    assert bt["trades"]["total"] == 221
    assert bt["trades"]["source"] and bt["trades"]["generated_at"]
    assert bt["note"] == "Datos reales del backtest de investigacion."
    assert out["full_replay"] is None  # absent stats tolerated


def test_exporter_uses_nautilus_stats_as_main_for_2021_2026_and_research_for_2018_2019(tmp_path):
    export_results = _load_exporter()
    report_dir = tmp_path / "report"
    _write_report(report_dir)
    stats_path = tmp_path / "full_replay" / "stats.json"
    _write_nautilus_stats(stats_path)

    out = export_results.build_model_results(
        report_dir=report_dir, full_replay_stats_path=stats_path,
        now="2026-12-25T17:00:00Z",
    )
    bt = out["backtesting"]
    assert bt["main_source"] == "Nautilus"
    items = {p["id"]: p for p in bt["periods"]["items"]}
    assert items["spot_2018_2019"]["methodology"] == "cálculo de investigación"
    assert items["nodom_2021_2023"]["methodology"] == "Nautilus"
    assert items["dom_2024_2026"]["methodology"] == "Nautilus"
    assert items["nodom_2021_2023"]["source"].endswith("stats.json#versions.P1")
    assert items["dom_2024_2026"]["source"].endswith("stats.json#versions.P2")
    assert items["nodom_2021_2023"]["generated_at"] == "2026-12-25T16:58:35+00:00"
    # Main numbers come from Nautilus, not from the research report.
    assert items["nodom_2021_2023"]["metrics"]["pf"] == pytest.approx(2.04)
    assert items["nodom_2021_2023"]["metrics"]["trades"] == 171
    assert items["nodom_2021_2023"]["metrics"]["dd"] == pytest.approx(14.0)
    assert items["dom_2024_2026"]["metrics"]["pf"] == pytest.approx(1.66)
    assert items["dom_2024_2026"]["metrics"]["anual"] == pytest.approx(19.45)
    assert items["dom_2024_2026"]["metrics"]["estanc_dias"] == 559
    # Research figures remain available for comparison.
    assert items["nodom_2021_2023"]["research_metrics"]["pf"] == pytest.approx(2.0)
    assert items["dom_2024_2026"]["research_metrics"]["pf"] == pytest.approx(1.65)
    assert items["spot_2018_2019"]["metrics"]["pf"] == pytest.approx(1.62)

    # Main equity/drawdown come from P2 daily.csv (Nautilus), monthly from P2 Nautilus.
    assert bt["equity"]["methodology"] == "Nautilus"
    assert bt["equity"]["source"].endswith("full_replay/P2/daily.csv")
    assert bt["equity"]["series"] == [["2024-01-01", 0.0, 0.0], ["2024-01-02", 0.5, 0.0]]
    assert bt["drawdown"]["series"] == [["2024-01-01", 0.0], ["2024-01-02", 0.0]]
    assert bt["monthly"]["methodology"] == "Nautilus"
    assert bt["monthly"]["series"] == [["2024-01", -0.3], ["2024-02", 3.0], ["2024-03", -4.2]]
    assert bt["series_by_period"]["nodom_2021_2023"]["equity"]["series"] == [
        ["2021-01-01", 0.0, 0.0],
        ["2021-01-02", 1.0, 0.0],
        ["2021-01-03", -1.0, 2.0],
    ]
    assert out["full_replay"]["generated_at"] == "2026-12-25T16:58:35+00:00"
    assert out["full_replay"]["data"]["versions"]["P1"]["total"]["trades"]["trades"] == 171


def test_exporter_includes_full_replay_stats_when_present_and_tolerates_corrupt(tmp_path):
    export_results = _load_exporter()
    report_dir = tmp_path / "report"
    _write_report(report_dir)
    stats_path = tmp_path / "full_replay" / "stats.json"
    _write_stats(stats_path)

    out = export_results.build_model_results(
        report_dir=report_dir, full_replay_stats_path=stats_path,
        now="2026-12-25T16:00:00Z",
    )
    assert out["full_replay"]["source"].endswith("full_replay/stats.json")
    assert out["full_replay"]["generated_at"] == "2026-12-25T15:10:00Z"
    assert out["full_replay"]["data"]["orders"] == 414

    stats_path.write_text("{broken", encoding="utf-8")
    tolerant = export_results.build_model_results(
        report_dir=report_dir, full_replay_stats_path=stats_path,
        now="2026-12-25T16:00:00Z",
    )
    assert tolerant["full_replay"] is None
    assert tolerant["backtesting"]["periods"]["items"][2]["metrics"]["trades"] == 221


def test_exporter_cli_writes_only_requested_output(tmp_path):
    export_results = _load_exporter()
    report_dir = tmp_path / "report"
    _write_report(report_dir)
    out_path = tmp_path / "scratch" / "model_results.json"
    rc = export_results.main([
        "--report-dir", str(report_dir),
        "--full-replay-stats", str(tmp_path / "missing_stats.json"),
        "--out", str(out_path),
        "--now", "2026-12-25T16:00:00Z",
    ])
    assert rc == 0
    assert out_path.is_file()
    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert written["backtesting"]["periods"]["items"][2]["label"] == "2024–26 con DOM"
    assert written["approved_for_trading"] is False
    assert not (report_dir / "model_results.json").exists()


def test_exporter_handles_missing_spot_period_without_inventing_it(tmp_path):
    export_results = _load_exporter()
    report_dir = tmp_path / "report"
    _write_report(report_dir, include_spot=False)
    out = export_results.build_model_results(
        report_dir=report_dir,
        full_replay_stats_path=tmp_path / "missing.json",
        now="2026-12-25T16:00:00Z",
    )
    ids = [p["id"] for p in out["backtesting"]["periods"]["items"]]
    assert ids == ["nodom_2021_2023", "dom_2024_2026"]
