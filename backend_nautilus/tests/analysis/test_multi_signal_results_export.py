"""Exporter for the read-only model results file (display only)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
EXPORTER = ROOT / "scripts" / "research" / "btc_multi_signal" / "live" / "export_results.py"


def _load_exporter():
    spec = importlib.util.spec_from_file_location("export_results", EXPORTER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _write_report(report_dir: Path, *, include_spot=True, note="Datos reales del backtest de investigacion."):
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
        "note": note,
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


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _iso_utc(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ms(dt: datetime) -> int:
    return int(round(dt.timestamp() * 1000.0))


def _write_synthetic_replay(base: Path, version: str, start: str, end: str, prices: list[float]):
    """Minimal replay directory that real build_stats.reconstruct_series can read."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    out_dir = base / version
    out_dir.mkdir(parents=True, exist_ok=True)
    start_dt = datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    end_dt = datetime.strptime(end, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    delay = timedelta(minutes=5)
    decision_times = [start_dt + timedelta(hours=4 * i) for i in range(6)]
    targets = [1.0, 0.0, 1.0, 0.0, 1.0, 0.0]
    exec_times = [dt + delay for dt in decision_times] + [end_dt + delay]
    assert len(prices) == len(exec_times)

    schedule_path = out_dir / "schedule.csv"
    lines = ["decision_time_utc,execution_time_utc,target_exposure"]
    for dt, target in zip(decision_times, targets):
        lines.append(f"{_iso_utc(dt)},{_iso_utc(dt + delay)},{target!r}")
    schedule_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    dummy = out_dir / "dummy_input.txt"
    dummy.write_text("fixture\n", encoding="utf-8")
    manifest = {
        "schema": "btc_multi_signal_schedule_manifest_v1",
        "inputs": {"dummy_input.txt": {"path": str(dummy), "sha256": _sha256(dummy)}},
        "table": {
            "path": str(schedule_path),
            "sha256": _sha256(schedule_path),
            "rows": len(decision_times),
            "first_decision_utc": _iso_utc(decision_times[0]),
            "last_execution_utc": _iso_utc(decision_times[-1] + delay),
        },
        "constants": {
            "start": start,
            "end": end,
            "execution_delay_minutes": 5,
            "target_bounds": [-1.0, 1.0],
            "only_target_changes": True,
        },
    }
    (out_dir / "schedule_manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )

    klines_dir = out_dir / "klines"
    klines_dir.mkdir(exist_ok=True)
    by_day: dict[str, tuple[list[int], list[float]]] = {}
    for dt, price in zip(exec_times, prices):
        day = dt.strftime("%Y-%m-%d")
        times, opens = by_day.setdefault(day, ([], []))
        times.append(_ms(dt))
        opens.append(float(price))
    for day, (times, opens) in by_day.items():
        pq.write_table(
            pa.table({
                "open_time": pa.array(times, type=pa.int64()),
                "open": pa.array(opens, type=pa.float64()),
            }),
            klines_dir / f"{day}.parquet",
        )

    fills_path = out_dir / "fills.csv"
    fill_lines = [
        "client_order_id,timestamp_ms,timestamp_utc,execution_time_utc,target,side,price,quantity,commission_usdt"
    ]
    held = 0.0
    for i, (dt, target, price) in enumerate(zip(decision_times, targets, prices)):
        desired = target * 100000.0 / price
        dq = desired - held
        held = desired
        if abs(dq) <= 1e-12:
            continue
        side = "BUY" if dq > 0 else "SELL"
        qty = abs(dq)
        fill_lines.append(
            f"O-{version}-{i},{_ms(dt + delay)},{_iso_utc(dt + delay)},{_iso_utc(dt + delay)},"
            f"{target!r},{side},{price},{qty},0.0"
        )
    fills_path.write_text("\n".join(fill_lines) + "\n", encoding="utf-8")

    daily_path = out_dir / "daily.csv"
    daily_path.write_text(
        "date,nautilus_net_bps,research_fixed_net_bps\n"
        f"{start},100.0,100.0\n"
        f"{end},-50.0,-50.0\n",
        encoding="utf-8",
    )
    (out_dir / "comparison.json").write_text(
        json.dumps(
            {
                "metrics": {
                    "nautilus": {"annualized_return_pct": 0.0},
                    "research_fixed_qty_same_fees": {"annualized_return_pct": 0.0},
                }
            }
        ),
        encoding="utf-8",
    )


def _trade_summary(pnls: list[float]) -> dict:
    wins = [p for p in pnls if p > 0.0]
    losses = [p for p in pnls if p <= 0.0]
    gross_loss = -sum(losses)
    return {
        "trades": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": (100.0 * len(wins) / len(pnls)) if pnls else None,
        "profit_factor": (sum(wins) / gross_loss) if gross_loss > 0 else None,
        "avg_win_pct": (sum(wins) / len(wins)) if wins else None,
        "avg_loss_pct": (sum(losses) / len(losses)) if losses else None,
        "best_trade_pct": max(pnls) if pnls else None,
        "worst_trade_pct": min(pnls) if pnls else None,
        "longest_losing_streak": 1,
        "avg_duration_h": 4.0,
        "median_duration_h": 4.0,
        "long": {"trades": len(pnls), "profit_factor": (sum(wins) / gross_loss) if gross_loss > 0 else None},
        "short": {"trades": 0, "profit_factor": None},
    }


def _write_synthetic_stats(stats_path: Path, pnls_by_version: dict[str, list[float]]):
    versions = {}
    starts = {"P1": ("2022-01-01", "2024-01-01"), "P2": ("2024-01-01", "2026-12-15")}
    for key, pnls in pnls_by_version.items():
        start, end = starts[key]
        summary = _trade_summary(pnls)
        versions[key] = {
            "version": key,
            "model": f"{key}_model",
            "window": {"start": start, "end_exclusive": end},
            "total": {
                "days": 2,
                "total_return_simple_pct": sum(pnls),
                "annual_return_simple_pct": sum(pnls),
                "annual_return_compounded_pct": sum(pnls),
                "compounded_total_pct": sum(pnls),
                "sharpe": 1.0,
                "sharpe_daily": 1.0,
                "sortino": 1.5,
                "max_drawdown_pct": 5.0,
                "max_drawdown_daily_pct": 5.0,
                "annual_return_over_drawdown": 1.0,
                "stagnation_days": 7,
                "stagnation_start": start,
                "stagnation_end": end,
                "stagnation_open": False,
                "monthly": [{"month": start[:7], "net_pct": sum(pnls) / 2.0}],
                "costs": {
                    "commissions_pct_notional": 0.11,
                    "funding_paid_pct_notional": -0.02,
                    "result_before_costs_pct_notional": sum(pnls) + 0.09,
                    "result_after_costs_pct_notional": sum(pnls),
                },
                "zero_lag_comparison": {"position_changes": {"nautilus_orders": 4}},
                "trades": summary,
            },
        }
    stats_path.write_text(
        json.dumps(
            {
                "schema": "btc_multi_signal_full_replay_stats_v1",
                "research_only": True,
                "generated_utc": "2026-12-25T16:58:35+00:00",
                "definitions": {
                    "costs": "Commissions are actual Nautilus fill commissions (5.5 bps taker). Funding is the research funding table."
                },
                "versions": versions,
            }
        ),
        encoding="utf-8",
    )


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


def test_exporter_derives_all_nautilus_trades_from_fills_and_matches_stats(tmp_path, monkeypatch):
    from backend_nautilus.hourly_flow.model_results import MAX_RESULTS_BYTES
    from scripts.research.btc_multi_signal.full_replay import build_stats, stats_core

    export_results = _load_exporter()
    funding_path = tmp_path / "funding.json"
    funding_path.write_text(json.dumps({"rows": []}), encoding="utf-8")
    monkeypatch.setattr(build_stats, "FUNDING_PATH", funding_path)

    report_dir = tmp_path / "report"
    _write_report(
        report_dir,
        note="Datos reales del backtest de investigacion. Curva simple, sin capitalizar, 1x, 6.5 bps + funding.",
    )
    base = tmp_path / "full_replay"
    stats_path = base / "stats.json"
    pnls_by_version = {"P1": [20.0, -10.0, 10.0], "P2": [10.0, 10.0, -10.0]}
    _write_synthetic_replay(base, "P1", "2022-01-01", "2022-01-02", [100, 120, 100, 90, 100, 110, 110])
    _write_synthetic_replay(base, "P2", "2024-01-01", "2024-01-02", [100, 110, 120, 132, 120, 108, 108])
    _write_synthetic_stats(stats_path, pnls_by_version)

    out = export_results.build_model_results(
        report_dir=report_dir,
        full_replay_stats_path=stats_path,
        now="2026-12-25T18:00:00Z",
    )
    bt = out["backtesting"]

    # Top-level trades are the whole default P2 Nautilus list, not ui_data trades_last.
    assert bt["trades"]["methodology"] == "Nautilus"
    assert bt["trades"]["total"] == 3
    assert len(bt["trades"]["items"]) == 3
    assert bt["trades"]["source"].endswith("full_replay/P2/fills.csv")
    assert bt["trades"]["verified_against_stats"] is True

    expected_items = {
        "nodom_2021_2023": [20.0, -10.0, 10.0],
        "dom_2024_2026": [10.0, 10.0, -10.0],
    }
    stats = json.loads(stats_path.read_text(encoding="utf-8"))
    for period_id, key in (("nodom_2021_2023", "P1"), ("dom_2024_2026", "P2")):
        block = bt["series_by_period"][period_id]["trades"]
        assert block["source"].endswith(f"full_replay/{key}/fills.csv")
        assert block["total"] == 3
        items = block["items"]
        assert len(items) == 3
        assert [round(item["pnl_pct"], 6) for item in items] == pytest.approx(expected_items[period_id], abs=1e-5)
        assert all(item["side"] == "long" for item in items)
        rows = [
            {"pnl_pct": item["pnl_pct"], "duration_h": item["hours"], "side": item["side"]}
            for item in items
        ]
        summary = stats_core.summarize_trades(rows)
        expected = stats["versions"][key]["total"]["trades"]
        for field in (
            "trades", "win_rate_pct", "profit_factor", "avg_win_pct",
            "avg_loss_pct", "best_trade_pct", "worst_trade_pct",
        ):
            assert summary[field] == pytest.approx(expected[field], abs=1e-9), field
        assert block["verified_against_stats"] is True
        # Separate per-period curve and monthly table, never joined.
        assert bt["series_by_period"][period_id]["equity"]["series"]
        assert bt["series_by_period"][period_id]["monthly"]["series"]

    items_by_id = {p["id"]: p for p in bt["periods"]["items"]}
    assert items_by_id["nodom_2021_2023"]["metrics"]["comisiones"] == pytest.approx(0.11)
    assert items_by_id["nodom_2021_2023"]["metrics"]["funding_pagado"] == pytest.approx(-0.02)
    assert items_by_id["dom_2024_2026"]["metrics"]["comisiones"] == pytest.approx(0.11)
    assert items_by_id["spot_2018_2019"]["costs"]["fee_pct_per_side"] == pytest.approx(0.065)
    assert items_by_id["spot_2018_2019"]["costs"]["funding_included"] is False
    assert items_by_id["nodom_2021_2023"]["costs"]["fee_pct_per_side"] == pytest.approx(0.055)
    assert items_by_id["dom_2024_2026"]["costs"]["fee_pct_per_side"] == pytest.approx(0.055)
    assert items_by_id["dom_2024_2026"]["costs"]["funding_included"] is True
    assert items_by_id["dom_2024_2026"]["costs"]["source"]

    serialized = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
    assert len(serialized) < MAX_RESULTS_BYTES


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
