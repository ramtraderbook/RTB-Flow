"""Build Nautilus-fill + daily-equity statistics and comparisons for P1/P2.

Runs in the research venv (numpy/pandas/pyarrow only, no Nautilus import).
Reads the replay outputs written by the existing unmodified replay runner and
reconstructs the exact per-4h Nautilus net series from fills.csv + research
execution prices + funding, cross-checking against daily.csv/comparison.json.
"""
from __future__ import annotations

import csv
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend_nautilus.analysis.multi_signal.funding import load_funding_events

from scripts.research.btc_multi_signal.full_replay import stats_core as sc

DATA_DIR = Path("D:/RTB-Flow/results/multi_signal")
OUT_ROOT = DATA_DIR / "full_replay"
REPORT_METRICS = DATA_DIR / "report" / "metrics.json"
FUNDING_PATH = Path("D:/RTB-Flow/results/research_data/btcusdt/funding_rates_2020_2026.json")

PERIOD_MS = 4 * 3_600_000
EXECUTION_DELAY_MS = 5 * 60_000
NOTIONAL = 100_000.0
FEE_RATE = 0.00055
ORIG_FEE_RATE = 0.00065
AN_PERIODS = 2190.0

VERSIONS = {
    "P1": {
        "label": "P1 — no-DOM (pred_real.parquet all_*)",
        "model": "P1_no_DOM_pred_real_all",
        "report_key": "A 2021-23 sin DOM",
        "years": [2021, 2022, 2023],
    },
    "P2": {
        "label": "P2 — v1 with DOM (pred_v3.parquet base_dom)",
        "model": "P2_v1_DOM_base_dom",
        "report_key": "B 2024-26 con DOM",
        "years": [2024, 2025, 2026],
    },
}


def utc_ms(text: str) -> int:
    if len(text) == 10:
        dt = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
    return int(round(dt.timestamp() * 1000.0))


def ms_date(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def load_prices(klines_dir: Path, execution_times_ms: list[int]) -> np.ndarray:
    needed: dict[str, set[int]] = {}
    for ts in execution_times_ms:
        needed.setdefault(ms_date(ts), set()).add(int(ts))
    found: dict[int, float] = {}
    for day, wanted in sorted(needed.items()):
        path = klines_dir / f"{day}.parquet"
        if not path.exists():
            raise FileNotFoundError(str(path))
        table = pq.read_table(path, columns=["open_time", "open"])
        times = table["open_time"].to_numpy(zero_copy_only=False).astype(np.int64)
        opens = table["open"].to_numpy(zero_copy_only=False).astype(np.float64)
        lookup = {int(t): float(o) for t, o in zip(times, opens)}
        for ts in wanted:
            if ts not in lookup:
                raise ValueError(f"missing 1m open {day} {ts}")
            found[ts] = lookup[ts]
    return np.asarray([found[int(t)] for t in execution_times_ms], dtype=float)


def targets_on_decisions(schedule, decisions_ms: list[int]) -> np.ndarray:
    rows = sorted(schedule, key=lambda r: (r.decision_time_ms, r.execution_time_ms))
    out = []
    ptr = 0
    current = 0.0
    for decision_ms in decisions_ms:
        while ptr < len(rows) and rows[ptr].decision_time_ms <= decision_ms:
            current = float(rows[ptr].target)
            ptr += 1
        out.append(current)
    return np.asarray(out, dtype=float)


def reconstruct_series(version: str) -> dict[str, Any]:
    from backend_nautilus.analysis.multi_signal.schedule import load_verified_schedule

    out_dir = OUT_ROOT / version
    manifest_path = out_dir / "schedule_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    schedule = load_verified_schedule(manifest_path)
    start = manifest["constants"]["start"]
    end = manifest["constants"]["end"]
    decisions_ms = list(range(utc_ms(start), utc_ms(end), PERIOD_MS))
    ex = [d + EXECUTION_DELAY_MS for d in decisions_ms]
    ex.append(utc_ms(end) + EXECUTION_DELAY_MS)
    n = len(decisions_ms)
    prices = load_prices(out_dir / "klines", ex)
    targets = targets_on_decisions(schedule, decisions_ms)

    fills_raw = _read_csv_rows(out_dir / "fills.csv")
    fills = []
    for r in fills_raw:
        fills.append(
            {
                "timestamp_ms": int(r["timestamp_ms"]),
                "side": r["side"],
                "price": float(r["price"]),
                "quantity": float(r["quantity"]),
                "commission_usdt": float(r["commission_usdt"]),
                "client_order_id": r.get("client_order_id", ""),
            }
        )
    fills.sort(key=lambda x: (x["timestamp_ms"], x["client_order_id"]))
    fills_by_period: list[list[dict]] = [[] for _ in range(n)]
    for f in fills:
        ts = int(f["timestamp_ms"])
        if ts < ex[0] or ts >= ex[-1]:
            continue
        idx = (ts - ex[0]) // PERIOD_MS
        if 0 <= idx < n:
            fills_by_period[idx].append(f)

    q_naut = np.zeros(n)
    delta_naut = np.zeros(n)
    vwap_naut = np.full(n, np.nan)
    fee_naut = np.zeros(n)
    fills_per_period = np.zeros(n, dtype=int)
    q_prev = 0.0
    for i in range(n):
        pf = fills_by_period[i]
        if pf:
            dq = 0.0
            notional_sum = 0.0
            comm = 0.0
            qty_sum = 0.0
            for f in pf:
                signed = float(f["quantity"]) if f["side"] == "BUY" else -float(f["quantity"])
                dq += signed
                notional_sum += abs(signed) * float(f["price"])
                qty_sum += float(f["quantity"])
                comm += float(f["commission_usdt"])
            delta_naut[i] = dq
            q_naut[i] = q_prev + dq
            vwap_naut[i] = notional_sum / qty_sum
            fee_naut[i] = comm
            fills_per_period[i] = len(pf)
        else:
            q_naut[i] = q_prev
        q_prev = q_naut[i]
    # Floating-point dust on closing fills must not create phantom signs/trades.
    q_naut[np.abs(q_naut) <= 1e-9] = 0.0

    # Funding settlements: open interval entry < ts < exit, research table.
    events = load_funding_events(FUNDING_PATH)
    et = np.asarray([e.timestamp_ms for e in events], dtype=np.int64)
    er = np.asarray([e.rate for e in events], dtype=float)
    er_cum = np.r_[0.0, np.cumsum(er)]
    ex_arr = np.asarray(ex, dtype=np.int64)
    left = np.searchsorted(et, ex_arr[:-1], side="right")
    right = np.searchsorted(et, ex_arr[1:], side="left")
    funding_rates = np.where(right > left, er_cum[right] - er_cum[left], 0.0)

    q_res = np.zeros(n)
    delta_res = np.zeros(n)
    fee_res = np.zeros(n)
    q_prev = 0.0
    prev_target = 0.0
    for i in range(n):
        target = float(targets[i])
        if target != prev_target:
            q_new = target * NOTIONAL / prices[i]
            dq = q_new - q_prev
            q_res[i] = q_new
            delta_res[i] = dq
            fee_res[i] = abs(dq) * prices[i] * FEE_RATE
            q_prev = q_new
        else:
            q_res[i] = q_prev
        prev_target = target

    gross_naut = np.zeros(n)
    net_naut = np.zeros(n)
    fee_naut_pct = np.zeros(n)
    funding_naut = np.zeros(n)
    gross_res = np.zeros(n)
    net_res = np.zeros(n)
    fee_res_pct = np.zeros(n)
    funding_res = np.zeros(n)
    gross_orig = np.zeros(n)
    net_orig = np.zeros(n)
    fee_orig = np.zeros(n)
    funding_orig = np.zeros(n)
    prev_target = 0.0
    for i in range(n):
        p0 = prices[i]
        p1 = prices[i + 1]
        fr = float(funding_rates[i])
        dq = float(delta_naut[i])
        g = q_naut[i] * (p1 - p0)
        if dq != 0.0:
            g -= dq * (vwap_naut[i] - p0)
        gross_naut[i] = g
        funding_naut[i] = q_naut[i] * p0 * fr
        net_naut[i] = g - fee_naut[i] - funding_naut[i]

        gross_res[i] = q_res[i] * (p1 - p0)
        funding_res[i] = q_res[i] * p0 * fr
        net_res[i] = gross_res[i] - fee_res[i] - funding_res[i]

        t = float(targets[i])
        gross_orig[i] = t * NOTIONAL * (p1 / p0 - 1.0)
        funding_orig[i] = t * NOTIONAL * fr
        fee_orig[i] = abs(t - prev_target) * NOTIONAL * ORIG_FEE_RATE
        net_orig[i] = gross_orig[i] - fee_orig[i] - funding_orig[i]
        prev_target = t

    to_pct = lambda x: np.asarray(x, dtype=float) / NOTIONAL * 100.0
    fees_pct = to_pct(fee_naut)
    funding_naut_pct = to_pct(funding_naut)
    fee_res_pct = to_pct(fee_res)
    funding_res_pct = to_pct(funding_res)
    fee_orig_pct = to_pct(fee_orig)
    funding_orig_pct = to_pct(funding_orig)

    # Episode attribution: exact split of each period's gross/fee/funding.
    episodes: list[dict[str, Any]] = []
    open_ep: dict[str, Any] | None = None

    def new_ep(side: str, start_ms: int) -> dict[str, Any]:
        return {
            "side": side,
            "start_ms": int(start_ms),
            "end_ms": None,
            "gross_usdt": 0.0,
            "fee_usdt": 0.0,
            "funding_usdt": 0.0,
            "periods": 0,
        }

    def close_ep(end_ms: int) -> None:
        nonlocal open_ep
        if open_ep is None:
            return
        open_ep["end_ms"] = int(end_ms)
        open_ep["duration_h"] = (int(end_ms) - int(open_ep["start_ms"])) / 3_600_000.0
        open_ep["pnl_usdt"] = (
            open_ep["gross_usdt"] - open_ep["fee_usdt"] - open_ep["funding_usdt"]
        )
        open_ep["pnl_pct"] = open_ep["pnl_usdt"] / NOTIONAL * 100.0
        open_ep["entry_year"] = int(ms_date(open_ep["start_ms"])[:4])
        episodes.append(open_ep)
        open_ep = None

    for i in range(n):
        q_old = float(q_naut[i - 1]) if i > 0 else 0.0
        q_new = float(q_naut[i])
        has_fill = abs(float(delta_naut[i])) > 0.0
        comp = sc.allocate_period_components(
            q_old=q_old,
            q_new=q_new,
            p0=float(prices[i]),
            vwap=float(vwap_naut[i]) if has_fill else None,
            p1=float(prices[i + 1]),
            fee_usdt=float(fee_naut[i]),
            funding_usdt=float(funding_naut[i]),
        )
        old_sign = 1 if q_old > 1e-9 else (-1 if q_old < -1e-9 else 0)
        new_sign = 1 if q_new > 1e-9 else (-1 if q_new < -1e-9 else 0)
        if old_sign != 0:
            if open_ep is None or open_ep["side"] != ("long" if old_sign > 0 else "short"):
                raise RuntimeError(f"episode attribution lost old trade at period {i}")
            open_ep["gross_usdt"] += comp["old_gross"]
            open_ep["fee_usdt"] += comp["old_fee"]
            open_ep["funding_usdt"] += comp["old_funding"]
            open_ep["periods"] += 1
        if new_sign != old_sign:
            if open_ep is not None:
                close_ep(ex[i])
            if new_sign != 0:
                open_ep = new_ep("long" if new_sign > 0 else "short", ex[i])
                open_ep["gross_usdt"] += comp["new_gross"]
                open_ep["fee_usdt"] += comp["new_fee"]
                open_ep["funding_usdt"] += comp["new_funding"]
                open_ep["periods"] += 1
        else:
            if new_sign != 0:
                if open_ep is None:
                    open_ep = new_ep("long" if new_sign > 0 else "short", ex[i])
                open_ep["gross_usdt"] += comp["new_gross"]
                open_ep["fee_usdt"] += comp["new_fee"]
                open_ep["funding_usdt"] += comp["new_funding"]
    close_ep(ex[-1])

    episode_net_sum = sum(ep["pnl_usdt"] for ep in episodes)
    if abs(episode_net_sum - float(net_naut.sum())) > 1e-4:
        raise RuntimeError(
            f"{version} episode attribution mismatch: {episode_net_sum} vs {net_naut.sum()}"
        )

    # Cross-check the existing replay outputs.
    daily_csv = _read_csv_rows(out_dir / "daily.csv")
    daily_existing = {r["date"]: r for r in daily_csv}
    dates = np.asarray([ms_date(d) for d in decisions_ms])
    daily_order = sorted(set(dates.tolist()))
    date_idx = {d: np.flatnonzero(dates == d) for d in daily_order}
    max_daily_diff = 0.0
    max_daily_fixed_diff = 0.0
    for d in daily_order:
        idx = date_idx[d]
        ours_bps = float(net_naut[idx].sum() / NOTIONAL * 1e4)
        fixed_bps = float(net_res[idx].sum() / NOTIONAL * 1e4)
        row = daily_existing.get(d)
        if row is None:
            max_daily_diff = float("inf")
            continue
        max_daily_diff = max(max_daily_diff, abs(ours_bps - float(row["nautilus_net_bps"])))
        max_daily_fixed_diff = max(
            max_daily_fixed_diff, abs(fixed_bps - float(row["research_fixed_net_bps"]))
        )
    comparison_json = json.loads(
        (out_dir / "comparison.json").read_text(encoding="utf-8")
    )
    existing_metrics = comparison_json["metrics"]
    our_naut_ann = float(net_naut.mean() / NOTIONAL * 100.0 * AN_PERIODS)
    our_fixed_ann = float(net_res.mean() / NOTIONAL * 100.0 * AN_PERIODS)

    return {
        "version": version,
        "schedule": schedule,
        "manifest": manifest,
        "start": start,
        "end": end,
        "decisions_ms": decisions_ms,
        "ex": ex,
        "prices": prices,
        "targets": targets,
        "dates": dates,
        "q_naut": q_naut,
        "delta_naut": delta_naut,
        "vwap_naut": vwap_naut,
        "fee_naut": fee_naut,
        "funding_naut": funding_naut,
        "gross_naut": gross_naut,
        "net_naut": net_naut,
        "net_naut_pct": to_pct(net_naut),
        "gross_naut_pct": to_pct(gross_naut),
        "fee_naut_pct": fees_pct,
        "funding_naut_pct": funding_naut_pct,
        "q_res": q_res,
        "net_res": net_res,
        "net_res_pct": to_pct(net_res),
        "net_orig": net_orig,
        "net_orig_pct": to_pct(net_orig),
        "episodes": episodes,
        "fills_per_period": fills_per_period,
        "comparison_json": comparison_json,
        "max_daily_bps_diff_vs_daily_csv": float(max_daily_diff),
        "max_daily_fixed_bps_diff_vs_daily_csv": float(max_daily_fixed_diff),
        "max_ann_diff_vs_comparison_json_pp": float(
            abs(our_naut_ann - float(existing_metrics["nautilus"]["annualized_return_pct"]))
        ),
        "max_fixed_ann_diff_vs_comparison_json_pp": float(
            abs(
                our_fixed_ann
                - float(
                    existing_metrics["research_fixed_qty_same_fees"][
                        "annualized_return_pct"
                    ]
                )
            )
        ),
    }


def _daily_series(values_pct: np.ndarray, dates: np.ndarray, mask: np.ndarray) -> tuple[list[str], np.ndarray]:
    sub_vals = values_pct[mask]
    sub_dates = dates[mask]
    uniq = sorted(set(sub_dates.tolist()))
    arr = np.asarray([sub_vals[sub_dates == d].sum() for d in uniq], dtype=float)
    return uniq, arr


def _series_summary(values_pct: np.ndarray, dates: np.ndarray, mask: np.ndarray) -> dict[str, Any]:
    r = values_pct[mask]
    daily_dates, daily = _daily_series(values_pct, dates, mask)
    ann = sc.annual_return_simple_pct(r, AN_PERIODS)
    dd = sc.max_drawdown_pct(r)
    daily_cum = np.cumsum(daily)
    stag = sc.longest_drawdown_span(daily_dates, daily_cum)
    return {
        "periods": int(len(r)),
        "days": int(len(daily)),
        "total_return_simple_pct": float(r.sum()),
        "annual_return_simple_pct": float(ann),
        "compounded_total_pct": sc.compounded_total_pct(daily),
        "annual_return_compounded_pct": sc.compounded_annual_pct(daily, 365.0),
        "sharpe": sc.sharpe_ratio(r, AN_PERIODS),
        "sharpe_daily": sc.sharpe_ratio(daily, 365.0),
        "sortino": sc.sortino_ratio(daily),
        "max_drawdown_pct": float(dd),
        "max_drawdown_daily_pct": sc.max_drawdown_pct(daily),
        "annual_return_over_drawdown": (float(ann / dd) if dd > 0 else None),
        "stagnation_days": stag["days"],
        "stagnation_start": stag["start"],
        "stagnation_end": stag["end"],
        "stagnation_open": stag["open"],
    }


def _monthly_table(series: dict[str, Any], mask: np.ndarray) -> list[dict[str, Any]]:
    dates = series["dates"]
    idx = np.flatnonzero(mask)
    months = sorted(set(dates[idx].tolist()))
    months = [d[:7] for d in months]
    out = []
    for month in sorted(set(months)):
        m = idx[np.asarray([dates[i][:7] == month for i in idx])]
        if len(m) == 0:
            continue
        daily_dates, daily_naut = _daily_series(series["net_naut_pct"], dates, np.isin(np.arange(len(dates)), m))
        row = {
            "month": month,
            "periods": int(len(m)),
            "days": int(len(daily_dates)),
            "start_date": daily_dates[0],
            "end_date": daily_dates[-1],
            "net_pct": float(series["net_naut_pct"][m].sum()),
            "net_pct_compounded": sc.compounded_total_pct(daily_naut),
            "gross_pct": float(series["gross_naut_pct"][m].sum()),
            "fees_pct": float(series["fee_naut_pct"][m].sum()),
            "funding_paid_pct": float(series["funding_naut_pct"][m].sum()),
            "research_fixed_net_pct": float(series["net_res_pct"][m].sum()),
            "research_original_net_pct": float(series["net_orig_pct"][m].sum()),
        }
        out.append(row)
    return out


def _trades_summary(episodes: list[dict[str, Any]]) -> dict[str, Any]:
    rows = [
        {
            "pnl_pct": float(ep["pnl_pct"]),
            "duration_h": float(ep["duration_h"]),
            "side": ep["side"],
        }
        for ep in episodes
    ]
    summary = sc.summarize_trades(rows)
    # Add total PnL per side for readability.
    for side in ("long", "short"):
        pnl = [r["pnl_pct"] for r in rows if r["side"] == side]
        summary[side]["total_pnl_pct"] = float(sum(pnl)) if pnl else 0.0
    summary["total_pnl_pct"] = float(sum(r["pnl_pct"] for r in rows))
    return summary


def compute_block(series: dict[str, Any], mask: np.ndarray, episodes: list[dict[str, Any]]) -> dict[str, Any]:
    summary = _series_summary(series["net_naut_pct"], series["dates"], mask)
    trades = _trades_summary(episodes)
    gross_usdt = float(series["gross_naut"][mask].sum())
    fee_usdt = float(series["fee_naut"][mask].sum())
    funding_usdt = float(series["funding_naut"][mask].sum())
    net_usdt = float(series["net_naut"][mask].sum())
    block = {
        **summary,
        "trades": trades,
        "costs": {
            "commissions_usdt": fee_usdt,
            "commissions_pct_notional": fee_usdt / NOTIONAL * 100.0,
            "funding_paid_usdt": funding_usdt,
            "funding_paid_pct_notional": funding_usdt / NOTIONAL * 100.0,
            "result_before_costs_usdt": gross_usdt,
            "result_before_costs_pct_notional": gross_usdt / NOTIONAL * 100.0,
            "result_after_costs_usdt": net_usdt,
            "result_after_costs_pct_notional": net_usdt / NOTIONAL * 100.0,
            "total_costs_usdt": fee_usdt + funding_usdt,
            "total_costs_pct_notional": (fee_usdt + funding_usdt) / NOTIONAL * 100.0,
        },
        "monthly": _monthly_table(series, mask),
    }
    return block


def _fill_diff_stats(per_change: list[dict[str, Any]]) -> dict[str, Any]:
    vals = [float(x["diff_bps"]) for x in per_change]
    if not vals:
        return {
            "fills_count": 0,
            "median_abs_bps": None,
            "p95_abs_bps": None,
            "max_abs_bps": None,
            "mean_signed_bps": None,
        }
    arr = np.asarray(vals, dtype=float)
    return {
        "fills_count": int(len(vals)),
        "median_abs_bps": float(np.percentile(np.abs(arr), 50.0)),
        "p95_abs_bps": float(np.percentile(np.abs(arr), 95.0)),
        "max_abs_bps": float(np.max(np.abs(arr))),
        "mean_signed_bps": float(np.mean(arr)),
    }


def comparison_block(
    version: str,
    series: dict[str, Any],
    mask: np.ndarray,
    label: str,
    positions_rows: list[dict[str, str]],
    year: int | None = None,
) -> dict[str, Any]:
    decisions_ms = series["decisions_ms"]
    targets = series["targets"]
    ex = series["ex"]
    idx = np.flatnonzero(mask)

    # Expected schedule changes over decisions in this mask (prev target carried across).
    expected = 0
    for i in idx:
        prev = float(targets[i - 1]) if i > 0 else 0.0
        if float(targets[i]) != prev:
            expected += 1

    # Nautilus scheduled orders/skips from positions.csv, assigned by decision year.
    orders = 0
    skips = 0
    for row in positions_rows:
        action = row.get("action", "")
        if action not in ("initial", "change", "skip"):
            continue
        exec_ms = int(row["execution_time_ms"])
        # scheduled rows execute at decision + 5 min; map back to decision day.
        decision_ms = exec_ms - EXECUTION_DELAY_MS
        if year is not None and ms_date(decision_ms)[:4] != str(year):
            continue
        if row.get("status") == "filled":
            orders += 1
        elif row.get("status") == "skipped":
            skips += 1

    per_change = series["comparison_json"]["fill_differences"]["per_change"]
    if year is not None:
        per_change = [
            x for x in per_change if str(x["execution_time_utc"])[:4] == str(year)
        ]
    fd = _fill_diff_stats(per_change)

    r_naut = series["net_naut_pct"][mask]
    r_fixed = series["net_res_pct"][mask]
    r_orig = series["net_orig_pct"][mask]
    ann_naut = sc.annual_return_simple_pct(r_naut, AN_PERIODS)
    ann_fixed = sc.annual_return_simple_pct(r_fixed, AN_PERIODS)
    ann_orig = sc.annual_return_simple_pct(r_orig, AN_PERIODS)
    daily_dates, daily_naut = _daily_series(series["net_naut_pct"], series["dates"], mask)
    _, daily_fixed = _daily_series(series["net_res_pct"], series["dates"], mask)
    changes_ok = (orders + skips) == expected
    median_ok = fd["median_abs_bps"] is not None and fd["median_abs_bps"] <= 1.0
    p95_ok = fd["p95_abs_bps"] is not None and fd["p95_abs_bps"] <= 5.0
    return_ok = abs(ann_naut - ann_fixed) <= 3.0
    return {
        "label": label,
        "year": year,
        "definition": (
            "zero-lag comparison on the same frozen 4h grid: scheduled changes vs "
            "Nautilus orders/skips; fill VWAP vs research 1m open at decision+5m; "
            "Nautilus annualized simple return vs fixed-quantity research "
            "recomputation (same 5.5 bps fees, funding, fixed quantity between "
            "target changes, research execution grid)."
        ),
        "periods": int(len(idx)),
        "days": int(len(daily_dates)),
        "position_changes": {
            "expected_from_schedule": int(expected),
            "nautilus_orders": int(orders),
            "nautilus_skips": int(skips),
            "same_changes": bool(changes_ok),
        },
        "fills_vs_minute5_open": {
            "fills_in_compared_changes": fd["fills_count"],
            "median_abs_diff_bps": fd["median_abs_bps"],
            "p95_abs_diff_bps": fd["p95_abs_bps"],
            "max_abs_diff_bps": fd["max_abs_bps"],
            "mean_signed_diff_bps": fd["mean_signed_bps"],
        },
        "annual_return": {
            "nautilus_simple_pct": float(ann_naut),
            "research_fixed_qty_simple_pct": float(ann_fixed),
            "research_original_6p5bps_reset_pct": float(ann_orig),
            "nautilus_minus_fixed_pp": float(ann_naut - ann_fixed),
            "nautilus_total_simple_pct": float(r_naut.sum()),
            "research_fixed_total_simple_pct": float(r_fixed.sum()),
            "nautilus_compounded_annual_pct": sc.compounded_annual_pct(daily_naut, 365.0),
            "research_fixed_compounded_annual_pct": sc.compounded_annual_pct(daily_fixed, 365.0),
        },
        "acceptance": {
            "same_position_changes_except_recorded_skips": bool(changes_ok),
            "median_abs_fill_le_1bp": bool(median_ok),
            "p95_abs_fill_le_5bp": bool(p95_ok),
            "annual_return_within_3pp_of_fixed_qty": bool(return_ok),
            "all_passed": bool(changes_ok and median_ok and p95_ok and return_ok),
        },
    }


def build_version(version: str) -> dict[str, Any]:
    cfg = VERSIONS[version]
    series = reconstruct_series(version)
    positions_rows = _read_csv_rows(OUT_ROOT / version / "positions.csv")
    dates = series["dates"]
    n = len(dates)
    all_mask = np.ones(n, dtype=bool)
    episodes_all = series["episodes"]

    total = compute_block(series, all_mask, episodes_all)
    total["zero_lag_comparison"] = comparison_block(
        version, series, all_mask, f"{version} full period", positions_rows, None
    )
    total["zero_lag_comparison"]["existing_comparison_acceptance"] = series[
        "comparison_json"
    ]["acceptance"]

    by_year = {}
    for year in cfg["years"]:
        mask = np.asarray([d[:4] == str(year) for d in dates], dtype=bool)
        eps_year = [ep for ep in episodes_all if int(ep["entry_year"]) == year]
        block = compute_block(series, mask, eps_year)
        block["zero_lag_comparison"] = comparison_block(
            version, series, mask, f"{version} {year}", positions_rows, year
        )
        by_year[str(year)] = block

    # Research original/fixed series summary for the same full window.
    research_summary = {
        "nautilus": _series_summary(series["net_naut_pct"], dates, all_mask),
        "research_fixed_qty_same_fees": _series_summary(
            series["net_res_pct"], dates, all_mask
        ),
        "research_original_reset_6p5bps": _series_summary(
            series["net_orig_pct"], dates, all_mask
        ),
    }

    crosscheck = {
        "max_abs_daily_bps_diff_vs_existing_daily_csv": series[
            "max_daily_bps_diff_vs_daily_csv"
        ],
        "max_abs_daily_fixed_bps_diff_vs_existing_daily_csv": series[
            "max_daily_fixed_bps_diff_vs_daily_csv"
        ],
        "max_abs_annual_diff_vs_existing_comparison_json_pp": series[
            "max_ann_diff_vs_comparison_json_pp"
        ],
        "max_abs_fixed_annual_diff_vs_existing_comparison_json_pp": series[
            "max_fixed_ann_diff_vs_comparison_json_pp"
        ],
        "episode_pnl_sum_matches_period_pnl": True,
    }
    return {
        "version": version,
        "label": cfg["label"],
        "model": cfg["model"],
        "window": {"start": series["start"], "end_exclusive": series["end"]},
        "total": total,
        "by_year": by_year,
        "research_recomputation": research_summary,
        "crosscheck_vs_existing_replay_outputs": crosscheck,
    }


def _report_comparison(versions: dict[str, Any]) -> dict[str, Any]:
    if not REPORT_METRICS.exists():
        return {"available": False, "explanation": "report metrics.json not present"}
    report = json.loads(REPORT_METRICS.read_text(encoding="utf-8"))
    out = {
        "available": True,
        "source": str(REPORT_METRICS),
        "explanation": (
            "Differences from report/metrics.json are expected: (1) report/metrics.json "
            "is the research path with 6.5 bps per unit of turnover including 1 bp "
            "slippage and notional reset to target*100k every 4 h; (2) this Nautilus "
            "replay holds fixed quantity between target changes, pays 5.5 bps taker "
            "commissions (repo default) on actual aggTrade fills, and marks funding "
            "with the same open-interval table; (3) report metrics compute Sharpe and "
            "drawdown on the per-4h research series, while this file states both 4h "
            "and daily definitions. The research_original_reset_6p5bps recomputation "
            "is provided to isolate the fixed-quantity/5.5 bps gap."
        ),
        "versions": {},
    }
    for version, cfg in VERSIONS.items():
        key = cfg["report_key"]
        rep_total = report.get(f"{key} TOTAL", {})
        if not rep_total:
            continue
        rep_years = {
            str(y): report.get(f"{key} {y}", {}) for y in cfg["years"]
        }
        ours = versions[version]
        out["versions"][version] = {
            "report_key": key,
            "report_metrics_total": rep_total,
            "report_metrics_years": rep_years,
            "nautilus_total": {
                k: ours["total"].get(k)
                for k in (
                    "total_return_simple_pct",
                    "annual_return_simple_pct",
                    "compounded_total_pct",
                    "annual_return_compounded_pct",
                    "sharpe",
                    "sharpe_daily",
                    "sortino",
                    "max_drawdown_pct",
                    "annual_return_over_drawdown",
                    "stagnation_days",
                    "stagnation_start",
                    "stagnation_end",
                    "stagnation_open",
                    "trades",
                )
            },
            "research_recomputation_total": ours["research_recomputation"],
            "nautilus_years": {
                y: {
                    k: ours["by_year"][y].get(k)
                    for k in (
                        "annual_return_simple_pct",
                        "sharpe",
                        "sortino",
                        "max_drawdown_pct",
                        "trades",
                    )
                }
                for y in ours["by_year"]
            },
        }
    return out


def main() -> int:
    versions = {v: build_version(v) for v in ("P1", "P2")}
    payload = {
        "schema": "btc_multi_signal_full_replay_stats_v1",
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "research_only": True,
        "promotion_warning": (
            "Research only. P1 (no-DOM, 2021-2023) and P2 (v1 with DOM, 2024-2026) "
            "are different model versions and are never joined into one curve. "
            "Not approved for paper or real money."
        ),
        "definitions": {
            "return_unit": (
                "Returns are percent of the fixed 100,000 USDT notional, measured on "
                "the 4h execution grid unless stated. Simple = additive; compounded = "
                "reinvestment of daily returns."
            ),
            "trades": (
                "Consecutive same-sign non-zero position episodes, split on sign flips "
                "or flat periods. Episode PnL is attributed by exact period gross/fee/"
                "funding decomposition: old-position tail q_old*(vwap-p0) and new-"
                "position head q_new*(p1-vwap), commissions split pro-rata on a direct "
                "sign flip, funding charged to the position held after the fill. "
                "Per-year trade stats use episodes whose entry execution timestamp "
                "falls in that year (full episode PnL assigned to entry year)."
            ),
            "win_rate_profit_factor": (
                "Win = trade pnl > 0. Profit factor = sum winning trade pnl / abs(sum "
                "losing trade pnl). Average win/loss are mean trade PnL in % notional."
            ),
            "sharpe": (
                "Primary sharpe = mean/std(population)*sqrt(2190) of per-4h net "
                "returns, matching research metrics. sharpe_daily = mean/std*"
                "sqrt(365) of daily net returns."
            ),
            "sortino": (
                "Daily Sortino = mean(daily)*sqrt(365)/sqrt(mean(min(daily,0)^2)), "
                "same convention as report metrics.json."
            ),
            "max_drawdown": (
                "Peak-to-trough of additive cumulative net return in % of notional "
                "(primary 4h grid; daily variant also reported). annual_return_over_"
                "drawdown = annual_return_simple_pct / max_drawdown_pct."
            ),
            "stagnation": (
                "Longest consecutive run of decision days whose cumulative daily net "
                "is strictly below the prior high-water mark; start/end are the first/"
                "last day of that run; open=true if still under water at window end."
            ),
            "losing_streak": "Longest consecutive run of trades with pnl <= 0.",
            "costs": (
                "Commissions are actual Nautilus fill commissions (5.5 bps taker). "
                "Funding is the research funding table applied to the held position "
                "over open intervals entry < ts < exit (positive = paid, negative = "
                "received). Before costs = gross mark-to-market PnL including real "
                "tick fill price vs research execution-open difference; after costs = "
                "gross - commissions - funding."
            ),
            "duration": (
                "Duration = execution-grid periods held * 4h from entry execution "
                "time to exit execution time; median/mean in hours, long/short split."
            ),
            "monthly": (
                "Monthly table sums daily/period returns by decision UTC month; "
                "net_pct is simple % of notional; net_pct_compounded reinvests daily "
                "returns inside the month."
            ),
            "zero_lag_comparison": (
                "No extra lag shift: schedule execution is decision+5 minutes and "
                "Nautilus fills are compared directly with the research 1m open at "
                "decision+5 minutes and with the fixed-quantity research recomputation "
                "on the same 4h grid."
            ),
        },
        "versions": versions,
        "report_metrics_comparison": _report_comparison(versions),
    }
    target = OUT_ROOT / "stats.json"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    tmp.replace(target)
    print(
        json.dumps(
            {
                "stats": str(target),
                "P1_annual_simple_pct": versions["P1"]["total"][
                    "annual_return_simple_pct"
                ],
                "P2_annual_simple_pct": versions["P2"]["total"][
                    "annual_return_simple_pct"
                ],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
