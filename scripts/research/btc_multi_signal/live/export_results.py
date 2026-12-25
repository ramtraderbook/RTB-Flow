#!/usr/bin/env python
"""Build the read-only results JSON shown by GET /api/hourly-flow/model-results.

Main source: ``results/multi_signal/full_replay/stats.json`` (P1 2021-2023 without
DOM and P2 2024-2026 with DOM, labelled ``Nautilus``) plus its per-period
``daily.csv`` when present. The 2018-19 spot period comes from the research report
(``results/multi_signal/report/metrics.json``) and is labelled
``cálculo de investigación``; the same report supplies the all-metrics table and the
exported trade list. The output is display-only (``approved_for_trading: false``)
and never touches hourly-flow state or any live score file.

Usage (defaults point at the production data root; pass ``--out`` to write elsewhere):

    D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B \
        scripts/research/btc_multi_signal/live/export_results.py \
        --report-dir D:/RTB-Flow/results/multi_signal/report \
        --out D:/Temp/model_results.json
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_DATA_ROOT = Path("D:/RTB-Flow")
DEFAULT_REPORT_DIR = DEFAULT_DATA_ROOT / "results" / "multi_signal" / "report"
DEFAULT_STATS_PATH = DEFAULT_DATA_ROOT / "results" / "multi_signal" / "full_replay" / "stats.json"
DEFAULT_OUT_PATH = DEFAULT_DATA_ROOT / "results" / "multi_signal" / "live" / "model_results.json"

REPORT_SOURCE = "results/multi_signal/report/{metrics.json,ui_data.json}"
METRICS_SOURCE = "results/multi_signal/report/metrics.json"
UI_SOURCE = "results/multi_signal/report/ui_data.json"
STATS_SOURCE = "results/multi_signal/full_replay/stats.json"
WARNING = "research candidate, display only; not approved for paper or real money"
METHOD_NAUTILUS = "Nautilus"
METHOD_RESEARCH = "cálculo de investigación"

PERIOD_SPECS = (
    {
        "id": "spot_2018_2019",
        "metrics_key": "S 2018-19 spot TOTAL",
        "stats_key": None,
        "label": "2018–19 spot · sin DOM",
        "short_label": "2018–19",
        "has_dom": False,
        "market": "spot",
        "years": [2018, 2019],
    },
    {
        "id": "nodom_2021_2023",
        "metrics_key": "A 2021-23 sin DOM TOTAL",
        "stats_key": "P1",
        "label": "2021–23 sin DOM",
        "short_label": "2021–23",
        "has_dom": False,
        "market": "perp",
        "years": [2021, 2022, 2023],
    },
    {
        "id": "dom_2024_2026",
        "metrics_key": "B 2024-26 con DOM TOTAL",
        "stats_key": "P2",
        "label": "2024–26 con DOM",
        "short_label": "2024–26",
        "has_dom": True,
        "market": "perp",
        "years": [2024, 2025, 2026],
    },
)


def _mtime_iso(path: Path) -> str:
    try:
        ts = path.stat().st_mtime
    except OSError:
        ts = datetime.now(timezone.utc).timestamp()
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_iso(value: str | None) -> str:
    if value:
        return str(value)
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path: Path, label: str) -> Any:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ValueError(f"missing {label}: {path}") from None
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"unreadable {label}: {exc}") from None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"invalid {label} JSON: {exc}") from None


def _list_of_lists(value: Any) -> list:
    if not isinstance(value, list):
        return []
    return [row for row in value if isinstance(row, list)]


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return float(value)


def _safe_ratio(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or abs(b) < 1e-12:
        return None
    return a / b


def _stats_generated(data: dict, path: Path) -> str:
    for key in ("generated_at", "generated_utc"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    return _mtime_iso(path)


def _map_nautilus_metrics(version: dict) -> dict:
    total = version.get("total") if isinstance(version.get("total"), dict) else {}
    trades = total.get("trades") if isinstance(total.get("trades"), dict) else {}
    long_stats = trades.get("long") if isinstance(trades.get("long"), dict) else {}
    short_stats = trades.get("short") if isinstance(trades.get("short"), dict) else {}
    monthly = total.get("monthly") if isinstance(total.get("monthly"), list) else []
    monthly_values = [
        _num(m.get("net_pct")) for m in monthly
        if isinstance(m, dict) and _num(m.get("net_pct")) is not None
    ]
    days = _num(total.get("days"))
    trade_count = _num(trades.get("trades"))
    total_return = _num(total.get("total_return_simple_pct"))
    max_dd = _num(total.get("max_drawdown_pct"))
    zero_lag = total.get("zero_lag_comparison") if isinstance(total.get("zero_lag_comparison"), dict) else {}
    position_changes = zero_lag.get("position_changes") if isinstance(zero_lag.get("position_changes"), dict) else {}
    return {
        "dias": days,
        "total": total_return,
        "anual": _num(total.get("annual_return_simple_pct")),
        "anual_compuesto": _num(total.get("annual_return_compounded_pct")),
        "compuesto_total": _num(total.get("compounded_total_pct")),
        "sharpe": _num(total.get("sharpe")),
        "sharpe_diario": _num(total.get("sharpe_daily")),
        "sortino": _num(total.get("sortino")),
        "dd": max_dd,
        "dd_diario": _num(total.get("max_drawdown_daily_pct")),
        "ret_dd_anual": _num(total.get("annual_return_over_drawdown")),
        "ret_total_dd": _safe_ratio(total_return, max_dd),
        "estanc_dias": _num(total.get("stagnation_days")),
        "estanc_fin": total.get("stagnation_end"),
        "estanc_inicio": total.get("stagnation_start"),
        "estanc_abierto": total.get("stagnation_open"),
        "trades": trade_count,
        "por_mes": (trade_count / days * 30.4) if trade_count is not None and days else None,
        "largos": _num(long_stats.get("trades")),
        "cortos": _num(short_stats.get("trades")),
        "wr": _num(trades.get("win_rate_pct")),
        "pf": _num(trades.get("profit_factor")),
        "gan_media": _num(trades.get("avg_win_pct")),
        "perd_media": _num(trades.get("avg_loss_pct")),
        "mejor": _num(trades.get("best_trade_pct")),
        "peor": _num(trades.get("worst_trade_pct")),
        "dur_med_h": _num(trades.get("median_duration_h")),
        "dur_media_h": _num(trades.get("avg_duration_h")),
        "racha_perd": _num(trades.get("longest_losing_streak")),
        "meses_pos": sum(1 for v in monthly_values if v > 0) if monthly_values else None,
        "meses": len(monthly_values) if monthly_values else None,
        "mejor_mes": max(monthly_values) if monthly_values else None,
        "peor_mes": min(monthly_values) if monthly_values else None,
        "expo_media": None,
        "tiempo_en_mercado": None,
        "ajustes": None,
        "ordenes_nautilus": _num(position_changes.get("nautilus_orders")),
        "pf_largos": _num(long_stats.get("profit_factor")),
        "pf_cortos": _num(short_stats.get("profit_factor")),
    }


def _monthly_from_nautilus(version: dict) -> list[list]:
    total = version.get("total") if isinstance(version.get("total"), dict) else {}
    monthly = total.get("monthly") if isinstance(total.get("monthly"), list) else []
    out = []
    for item in monthly:
        if not isinstance(item, dict):
            continue
        month = item.get("month")
        net = _num(item.get("net_pct"))
        if isinstance(month, str) and net is not None:
            out.append([month, net])
    return out


def _parse_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _daily_series_from_csv(csv_path: Path) -> tuple[list[list], list[list]]:
    if not csv_path.is_file():
        return [], []
    equity: list[list] = []
    drawdown: list[list] = []
    cumulative = 0.0
    peak = 0.0
    try:
        with open(csv_path, "r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                date = row.get("date")
                if not isinstance(date, str) or not date:
                    continue
                net_bps = _parse_float(row.get("nautilus_net_bps"))
                if net_bps is None:
                    mix = _parse_float(row.get("research_fixed_net_bps"))
                    if mix is None:
                        continue
                    net_bps = mix
                cumulative += net_bps / 100.0
                peak = max(peak, cumulative)
                dd = max(0.0, peak - cumulative)
                equity.append([date, round(cumulative, 6), round(dd, 6)])
                drawdown.append([date, round(dd, 6)])
    except (OSError, UnicodeError, csv.Error):
        return [], []
    return equity, drawdown


def _load_stats_sources(stats_path: Path | None) -> tuple[dict | None, str | None, dict]:
    """Return (full_replay_block, warning, nautilus_context)."""
    empty_context = {"versions": {}, "generated_at": None, "series": {}}
    if stats_path is None:
        return None, None, empty_context
    path = Path(stats_path)
    if not path.exists():
        return None, None, empty_context
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"full_replay stats unreadable: {type(exc).__name__}: {exc}", empty_context
    if not isinstance(data, dict):
        return None, "full_replay stats is not a JSON object", empty_context
    generated = _stats_generated(data, path)
    block = {"source": STATS_SOURCE, "generated_at": generated, "data": data}
    versions = data.get("versions") if isinstance(data.get("versions"), dict) else {}
    series_by_period = {}
    base_dir = path.parent
    for key in ("P1", "P2"):
        version = versions.get(key)
        if not isinstance(version, dict):
            continue
        period_id = "nodom_2021_2023" if key == "P1" else "dom_2024_2026"
        version_dir = base_dir / key
        daily_csv = version_dir / "daily.csv"
        equity, drawdown = _daily_series_from_csv(daily_csv)
        monthly = _monthly_from_nautilus(version)
        series_by_period[period_id] = {
            "equity": {
                "source": f"results/multi_signal/full_replay/{key}/daily.csv" if daily_csv.is_file() else None,
                "generated_at": _mtime_iso(daily_csv) if daily_csv.is_file() else generated,
                "series": equity,
            },
            "drawdown": {
                "source": f"results/multi_signal/full_replay/{key}/daily.csv" if daily_csv.is_file() else None,
                "generated_at": _mtime_iso(daily_csv) if daily_csv.is_file() else generated,
                "series": drawdown,
            },
            "monthly": {
                "source": f"{STATS_SOURCE}#versions.{key}.total.monthly",
                "generated_at": generated,
                "series": monthly,
            },
        }
    context = {
        "versions": versions,
        "generated_at": generated,
        "series": series_by_period,
        "main_present": any(
            isinstance(versions.get(k), dict) for k in ("P1", "P2")
        ),
    }
    return block, None, context


def build_model_results(report_dir: str | Path, full_replay_stats_path: str | Path | None = None,
                        now: str | None = None) -> dict:
    report_dir = Path(report_dir)
    metrics_path = report_dir / "metrics.json"
    ui_path = report_dir / "ui_data.json"
    metrics = _read_json(metrics_path, "metrics.json")
    ui_data = _read_json(ui_path, "ui_data.json")
    if not isinstance(metrics, dict):
        raise ValueError("metrics.json must be a JSON object")
    if not isinstance(ui_data, dict):
        raise ValueError("ui_data.json must be a JSON object")

    metrics_generated = _mtime_iso(metrics_path)
    ui_generated = _mtime_iso(ui_path)
    stats_path = Path(full_replay_stats_path) if full_replay_stats_path is not None else None
    full_replay, full_warning, nautilus = _load_stats_sources(stats_path)
    stats_generated = nautilus.get("generated_at")

    period_items = []
    for spec in PERIOD_SPECS:
        raw_research = metrics.get(spec["metrics_key"])
        research_metrics = raw_research if isinstance(raw_research, dict) else None
        stats_key = spec.get("stats_key")
        version = nautilus["versions"].get(stats_key) if stats_key else None
        if isinstance(version, dict) and isinstance(version.get("total"), dict):
            period_items.append({
                "id": spec["id"],
                "label": spec["label"],
                "short_label": spec["short_label"],
                "has_dom": spec["has_dom"],
                "market": spec["market"],
                "years": spec["years"],
                "methodology": METHOD_NAUTILUS,
                "metrics": _map_nautilus_metrics(version),
                "source": f"{STATS_SOURCE}#versions.{stats_key}",
                "generated_at": stats_generated or _mtime_iso(stats_path),
                "research_metrics": research_metrics,
                "window": version.get("window"),
                "model": version.get("model"),
            })
        elif research_metrics is not None:
            period_items.append({
                "id": spec["id"],
                "label": spec["label"],
                "short_label": spec["short_label"],
                "has_dom": spec["has_dom"],
                "market": spec["market"],
                "years": spec["years"],
                "methodology": METHOD_RESEARCH,
                "metrics": research_metrics,
                "source": f"{METRICS_SOURCE}#{spec['metrics_key']}",
                "generated_at": metrics_generated,
            })

    # Main visible series: Nautilus P2 (2024-26 with DOM) when available,
    # otherwise the research weekly export.
    dom_series = nautilus["series"].get("dom_2024_2026") or {}
    if dom_series.get("equity", {}).get("series"):
        equity_block = dom_series["equity"]
        drawdown_block = dom_series["drawdown"]
        monthly_block = dom_series["monthly"]
        main_series_methodology = METHOD_NAUTILUS
    else:
        equity_series = _list_of_lists(ui_data.get("equity_weekly"))
        drawdown_series = []
        for row in equity_series:
            if len(row) >= 3:
                drawdown_series.append([row[0], row[2]])
            elif len(row) >= 2:
                drawdown_series.append([row[0], None])
        equity_block = {
            "source": f"{UI_SOURCE}#equity_weekly",
            "generated_at": ui_generated,
            "series": equity_series,
        }
        drawdown_block = {
            "source": f"{UI_SOURCE}#equity_weekly",
            "generated_at": ui_generated,
            "series": drawdown_series,
        }
        monthly_block = {
            "source": f"{UI_SOURCE}#monthly",
            "generated_at": ui_generated,
            "series": _list_of_lists(ui_data.get("monthly")),
        }
        main_series_methodology = METHOD_RESEARCH

    trades_items = ui_data.get("trades_last") if isinstance(ui_data.get("trades_last"), list) else []
    trades_total = ui_data.get("trades_total")
    note = ui_data.get("note") if isinstance(ui_data.get("note"), str) else ""
    nautilus_periods = [p for p in period_items if p.get("methodology") == METHOD_NAUTILUS]

    backtesting = {
        "source": STATS_SOURCE if nautilus_periods else REPORT_SOURCE,
        "generated_at": stats_generated or max(metrics_generated, ui_generated),
        "main_source": METHOD_NAUTILUS if nautilus_periods else METHOD_RESEARCH,
        "periods": {
            "source": STATS_SOURCE if nautilus_periods else METRICS_SOURCE,
            "generated_at": stats_generated or metrics_generated,
            "items": period_items,
        },
        "metrics": {
            "source": METRICS_SOURCE,
            "generated_at": metrics_generated,
            "methodology": METHOD_RESEARCH,
            "data": metrics,
        },
        "equity": {
            **equity_block,
            "methodology": main_series_methodology,
        },
        "drawdown": {
            **drawdown_block,
            "methodology": main_series_methodology,
        },
        "monthly": {
            **monthly_block,
            "methodology": main_series_methodology,
        },
        "series_by_period": nautilus["series"],
        "trades": {
            "source": f"{UI_SOURCE}#trades_last",
            "generated_at": ui_generated,
            "methodology": METHOD_RESEARCH,
            "items": trades_items,
            "total": trades_total,
            "note": "últimas 25 operaciones exportadas por ui_data.json (cálculo de investigación)",
        },
        "note": note,
    }
    out = {
        "schema_version": 1,
        "approved_for_trading": False,
        "warning": WARNING,
        "generated_at": _now_iso(now),
        "source": REPORT_SOURCE,
        "backtesting": backtesting,
        "full_replay": full_replay,
    }
    if full_warning:
        out["full_replay_warning"] = full_warning
    return out


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".model_results.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export read-only multi-signal model results JSON")
    parser.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR),
                        help="Directory with metrics.json and ui_data.json")
    parser.add_argument("--full-replay-stats", default=str(DEFAULT_STATS_PATH),
                        help="Optional full replay stats.json (P1/P2 Nautilus source; ignored when absent)")
    parser.add_argument("--out", default=str(DEFAULT_OUT_PATH),
                        help="Output JSON path")
    parser.add_argument("--now", default=None,
                        help="Override export generation timestamp (ISO UTC, for tests)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        payload = build_model_results(
            report_dir=args.report_dir,
            full_replay_stats_path=args.full_replay_stats,
            now=args.now,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    _write_json_atomic(Path(args.out), payload)
    print(str(Path(args.out)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
