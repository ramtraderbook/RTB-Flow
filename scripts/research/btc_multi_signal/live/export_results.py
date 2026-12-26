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
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[4]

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
    costs = total.get("costs") if isinstance(total.get("costs"), dict) else {}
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
        "comisiones": _num(costs.get("commissions_pct_notional")),
        "funding_pagado": _num(costs.get("funding_paid_pct_notional")),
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


def _load_build_modules():
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from scripts.research.btc_multi_signal.full_replay import build_stats, stats_core
    return build_stats, stats_core


def _iso_from_ms(value: int) -> str:
    dt = datetime.fromtimestamp(int(value) / 1000.0, tz=timezone.utc)
    if int(value) % 1000 == 0:
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _fee_pct_from_text(text: Any) -> float | None:
    if not isinstance(text, str):
        return None
    match = re.search(r"(\d+(?:\.\d+)?)\s*bps", text, re.IGNORECASE)
    if not match:
        return None
    try:
        bps = float(match.group(1))
    except ValueError:
        return None
    if not math.isfinite(bps) or bps < 0.0:
        return None
    return bps / 100.0  # 1 bp = 0.01 %


def _fills_fee_pct_per_side(fills_path: Path) -> float | None:
    notional_total = 0.0
    commission_total = 0.0
    try:
        with fills_path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                try:
                    price = float(row["price"])
                    qty = float(row["quantity"])
                    commission = float(row["commission_usdt"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not (math.isfinite(price) and math.isfinite(qty) and math.isfinite(commission)):
                    continue
                notional = abs(price * qty)
                if notional <= 0.0:
                    continue
                notional_total += notional
                commission_total += commission
    except (OSError, UnicodeError, csv.Error):
        return None
    if notional_total <= 0.0 or commission_total <= 0.0:
        return None
    return commission_total / notional_total * 100.0


def _fill_vwap_by_timestamp(fills_path: Path) -> dict[int, float]:
    totals: dict[int, list[float]] = {}
    try:
        with fills_path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                try:
                    ts = int(row["timestamp_ms"])
                    price = float(row["price"])
                    qty = float(row["quantity"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not (math.isfinite(price) and math.isfinite(qty)) or qty <= 0.0:
                    continue
                acc = totals.setdefault(ts, [0.0, 0.0])
                acc[0] += price * qty
                acc[1] += qty
    except (OSError, UnicodeError, csv.Error):
        return {}
    return {ts: notional / qty for ts, (notional, qty) in totals.items() if qty > 0.0}


def _close_enough(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return False
    return math.isclose(fa, fb, rel_tol=1e-9, abs_tol=1e-6)


def _verify_trade_summary(key: str, summary: dict, stats_trades: dict) -> None:
    mismatches = []
    for field in (
        "trades", "win_rate_pct", "profit_factor", "avg_win_pct",
        "avg_loss_pct", "best_trade_pct", "worst_trade_pct",
    ):
        expected = stats_trades.get(field)
        if not _close_enough(summary.get(field), expected):
            mismatches.append(f"{field}: derived={summary.get(field)!r} stats={expected!r}")
    if mismatches:
        raise ValueError(f"{key} Nautilus trades differ from stats.json: " + ", ".join(mismatches))


def _derive_nautilus_trades(base_dir: Path, key: str, version: dict,
                            generated_at: str) -> tuple[dict | None, list[str]]:
    """Build all Nautilus trade episodes from fills.csv using build_stats/stats_core."""
    version_dir = base_dir / key
    fills_path = version_dir / "fills.csv"
    if not fills_path.is_file():
        return None, []
    try:
        build_stats, stats_core = _load_build_modules()
    except Exception as exc:
        return None, [f"{key} trades unavailable: {type(exc).__name__}: {exc}"]
    old_out_root = build_stats.OUT_ROOT
    old_funding = build_stats.FUNDING_PATH
    data_root = base_dir.parents[2] if len(base_dir.parents) > 2 else None
    candidate_funding = (
        data_root / "results" / "research_data" / "btcusdt" / "funding_rates_2020_2026.json"
        if data_root is not None else None
    )
    try:
        build_stats.OUT_ROOT = base_dir
        if candidate_funding is not None and candidate_funding.is_file():
            build_stats.FUNDING_PATH = candidate_funding
        try:
            series = build_stats.reconstruct_series(key)
        except Exception as exc:
            return None, [f"{key} trades unavailable: {type(exc).__name__}: {exc}"]
    finally:
        build_stats.OUT_ROOT = old_out_root
        build_stats.FUNDING_PATH = old_funding

    episodes = list(series.get("episodes")) if series.get("episodes") is not None else []
    vwap_by_ts = _fill_vwap_by_timestamp(fills_path)
    ex = list(series.get("ex")) if series.get("ex") is not None else []
    ex_index = {int(ts): i for i, ts in enumerate(ex)}
    prices = list(series.get("prices")) if series.get("prices") is not None else []
    targets = list(series.get("targets")) if series.get("targets") is not None else []
    items = []
    internal_rows = []
    for idx, ep in enumerate(episodes, start=1):
        start_ms = int(ep["start_ms"])
        end_ms = int(ep["end_ms"])
        entry = vwap_by_ts.get(start_ms)
        exit_price = vwap_by_ts.get(end_ms)
        start_i = ex_index.get(start_ms)
        end_i = ex_index.get(end_ms)
        if entry is None and start_i is not None and start_i < len(prices):
            entry = float(prices[start_i])
        if exit_price is None and end_i is not None and end_i < len(prices):
            exit_price = float(prices[end_i])
        max_exposure = None
        if start_i is not None and end_i is not None and end_i > start_i:
            segment = targets[start_i:end_i]
            if segment:
                max_exposure = round(max(abs(float(v)) for v in segment) * 100.0, 4)
        pnl_pct = float(ep["pnl_pct"])
        items.append({
            "id": idx,
            "open": _iso_from_ms(start_ms),
            "close": _iso_from_ms(end_ms),
            "side": ep["side"],
            "hours": round(float(ep["duration_h"]), 4),
            "entry": round(float(entry), 4) if entry is not None else None,
            "exit": round(float(exit_price), 4) if exit_price is not None else None,
            "max_exposure": max_exposure,
            "pnl_pct": pnl_pct,
        })
        internal_rows.append({
            "pnl_pct": pnl_pct,
            "duration_h": float(ep["duration_h"]),
            "side": ep["side"],
        })
    summary = stats_core.summarize_trades(internal_rows)
    total = version.get("total") if isinstance(version.get("total"), dict) else {}
    stats_trades = total.get("trades") if isinstance(total.get("trades"), dict) else None
    if stats_trades:
        _verify_trade_summary(key, summary, stats_trades)
    block = {
        "source": f"results/multi_signal/full_replay/{key}/fills.csv",
        "generated_at": generated_at,
        "methodology": METHOD_NAUTILUS,
        "items": items,
        "total": len(items),
        "verified_against_stats": bool(stats_trades),
        "note": (
            "Todas las operaciones del replay Nautilus derivadas de fills.csv con los "
            "episodios y definiciones de build_stats.py/stats_core.py."
        ),
    }
    return block, []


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
    definitions = data.get("definitions") if isinstance(data.get("definitions"), dict) else {}
    stats_fee_pct = _fee_pct_from_text(definitions.get("costs"))
    series_by_period = {}
    warnings: list[str] = []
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
        period_block = {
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
        trades_block, trade_warnings = _derive_nautilus_trades(
            base_dir, key, version, generated,
        )
        warnings.extend(trade_warnings)
        if trades_block is not None:
            period_block["trades"] = trades_block
        fills_fee_pct = _fills_fee_pct_per_side(version_dir / "fills.csv")
        if fills_fee_pct is not None:
            period_block["costs"] = {
                "fee_pct_per_side": round(fills_fee_pct, 6),
                "funding_included": True,
                "source": f"results/multi_signal/full_replay/{key}/fills.csv",
            }
        elif stats_fee_pct is not None:
            period_block["costs"] = {
                "fee_pct_per_side": round(stats_fee_pct, 6),
                "funding_included": True,
                "source": f"{STATS_SOURCE}#definitions.costs",
            }
        series_by_period[period_id] = period_block
    context = {
        "versions": versions,
        "generated_at": generated,
        "series": series_by_period,
        "warnings": warnings,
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

    research_fee_pct = _fee_pct_from_text(ui_data.get("note"))
    period_items = []
    for spec in PERIOD_SPECS:
        raw_research = metrics.get(spec["metrics_key"])
        research_metrics = raw_research if isinstance(raw_research, dict) else None
        stats_key = spec.get("stats_key")
        version = nautilus["versions"].get(stats_key) if stats_key else None
        if isinstance(version, dict) and isinstance(version.get("total"), dict):
            period_item = {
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
            }
            period_costs = (nautilus["series"].get(spec["id"]) or {}).get("costs")
            if isinstance(period_costs, dict):
                period_item["costs"] = period_costs
            period_items.append(period_item)
        elif research_metrics is not None:
            period_item = {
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
            }
            if research_fee_pct is not None:
                period_item["costs"] = {
                    "fee_pct_per_side": round(research_fee_pct, 6),
                    "funding_included": spec["market"] != "spot",
                    "source": f"{UI_SOURCE}#note",
                }
            period_items.append(period_item)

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

    default_trades_block = None
    for candidate_id in ("dom_2024_2026", "nodom_2021_2023"):
        candidate = nautilus["series"].get(candidate_id) or {}
        candidate_trades = candidate.get("trades")
        if isinstance(candidate_trades, dict) and candidate_trades.get("items"):
            default_trades_block = candidate_trades
            break
    if default_trades_block is not None:
        trades_items = default_trades_block.get("items") or []
        trades_total = default_trades_block.get("total", len(trades_items))
        trades_source = default_trades_block.get("source")
        trades_generated_at = default_trades_block.get("generated_at")
        trades_methodology = default_trades_block.get("methodology", METHOD_NAUTILUS)
        trades_note = default_trades_block.get("note", "")
        trades_verified = default_trades_block.get("verified_against_stats")
    else:
        trades_items = ui_data.get("trades_last") if isinstance(ui_data.get("trades_last"), list) else []
        trades_total = ui_data.get("trades_total")
        trades_source = f"{UI_SOURCE}#trades_last"
        trades_generated_at = ui_generated
        trades_methodology = METHOD_RESEARCH
        trades_note = "últimas 25 operaciones exportadas por ui_data.json (cálculo de investigación)"
        trades_verified = None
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
            "source": trades_source,
            "generated_at": trades_generated_at,
            "methodology": trades_methodology,
            "items": trades_items,
            "total": trades_total,
            "note": trades_note,
            **(
                {"verified_against_stats": bool(trades_verified)}
                if trades_verified is not None else {}
            ),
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
    warnings = [full_warning] if full_warning else []
    warnings.extend(nautilus.get("warnings") or [])
    if warnings:
        out["full_replay_warning"] = "; ".join(warnings)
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
