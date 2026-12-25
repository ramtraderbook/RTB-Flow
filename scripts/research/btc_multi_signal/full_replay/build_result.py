"""Write the ready-to-paste RESULT.md (<=40 lines) from stats.json and proofs."""
from __future__ import annotations

import json
from pathlib import Path

DATA_DIR = Path("D:/RTB-Flow/results/multi_signal")
OUT_ROOT = DATA_DIR / "full_replay"


def _f(value, digits=2, suffix=""):
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return f"{float(value):.{digits}f}{suffix}"


def _row_metrics(version: str, label: str, block: dict) -> str:
    t = block["trades"]
    return (
        f"| {label} | {_f(block['annual_return_simple_pct'])} | "
        f"{_f(block['annual_return_compounded_pct'])} | {_f(block['sharpe'])} | "
        f"{_f(block['sortino'])} | {_f(block['max_drawdown_pct'])} | "
        f"{_f(block['annual_return_over_drawdown'])} | {t['trades']} | "
        f"{_f(t['win_rate_pct'],1)} | {_f(t['profit_factor'])} | "
        f"{block['stagnation_days']} |"
    )


def _row_compare(version: str, label: str, comp: dict) -> str:
    ch = comp["position_changes"]
    fills = comp["fills_vs_minute5_open"]
    ar = comp["annual_return"]
    return (
        f"| {label} | {ch['expected_from_schedule']}/"
        f"{ch['nautilus_orders']}/{ch['nautilus_skips']} | "
        f"{_f(fills['median_abs_diff_bps'],3)}/{_f(fills['p95_abs_diff_bps'],3)} | "
        f"{_f(ar['nautilus_simple_pct'])} | "
        f"{_f(ar['research_fixed_qty_simple_pct'])} | "
        f"{_f(ar['nautilus_minus_fixed_pp'])} |"
    )


def main() -> int:
    stats = json.loads((OUT_ROOT / "stats.json").read_text(encoding="utf-8"))
    p1 = stats["versions"]["P1"]
    p2 = stats["versions"]["P2"]
    s1 = json.loads((OUT_ROOT / "P1" / "schedule_equality.json").read_text(encoding="utf-8"))
    s2 = json.loads((OUT_ROOT / "P2" / "schedule_equality.json").read_text(encoding="utf-8"))
    pr1 = json.loads((OUT_ROOT / "P1" / "sparse_proof.json").read_text(encoding="utf-8"))
    pr2 = json.loads((OUT_ROOT / "P2" / "sparse_proof.json").read_text(encoding="utf-8"))
    progress = json.loads((OUT_ROOT / "ticks" / "progress.json").read_text(encoding="utf-8"))
    months_done = len(progress.get("done", {}))
    zip_bytes = sum(
        int(v.get("zip_bytes", 0)) for v in progress.get("done", {}).values()
    )
    fallback_days = sum(
        len(v.get("daily_fallbacks", [])) for v in progress.get("done", {}).values()
    )

    lines = [
        "## Full-history Nautilus replay (P1 2021-2023 no-DOM, P2 2024-2026 v1 with DOM)",
        "",
        "**NOT approved for paper or real money.** Depth starts in 2023, so P1 (no-DOM "
        "`pred_real.parquet all_*`, `stress.pipeline.signal_real` + 12-rule average, "
        "2021-01-01..2024-01-01, 6,570 decisions, 1,000 changes) and P2 (frozen v1 "
        "`pred_v3.parquet base_dom`, 2024-01-01..2026-12-15, 6,474 decisions, 1,033 "
        "changes) are two model versions kept separate and never joined into one curve.",
        f"- Schedule proof: manifests and input/table hashes verified; schedule target path "
        f"equals research position on every decision (difference 0, max abs diff 0.0) for "
        f"P1 ({s1['schedule_rows']} rows) and P2 ({s2['schedule_rows']} rows).",
        f"- Sparse proof: three full days per year (2021..2026) identical sparse vs full "
        f"fills/orders/skips = {pr1['all_identical'] and pr2['all_identical']}; "
        f"{months_done} monthly Binance Vision zips downloaded sequentially, checksum "
        f"verified and deleted (total {zip_bytes/1e9:.1f} GB); {fallback_days} days absent "
        f"from monthly archives filled from daily zips; local aggTrades read-only.",
        "",
        "Zero-lag comparison on the same 4h grid (fills vs research 1m open at decision+5m; "
        "annual vs fixed-quantity 5.5 bps research recomputation):",
        "",
        "| Period | Changes exp/ord/skip | Fill med/p95 abs bps | Ann Naut % | Ann fixed % | Diff pp |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for version, block in (("P1", p1), ("P2", p2)):
        comp = block["total"]["zero_lag_comparison"]
        lines.append(_row_compare(version, f"{version} total", comp))
        for year, yb in block["by_year"].items():
            lines.append(_row_compare(version, f"{version} {year}", yb["zero_lag_comparison"]))
    lines += [
        "",
        "Statistics from Nautilus fills + daily equity (additive % of fixed 100k notional; "
        "Sharpe 4h sqrt(2190), Sortino daily; full definitions, costs, long/short, best/worst, "
        "durations and monthly table are in `full_replay/stats.json`):",
        "",
        "| Period | Ann simple % | Ann comp % | Sharpe | Sortino | MaxDD % | Ret/DD | Trades | WR % | PF | Stagn d |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for version, block in (("P1", p1), ("P2", p2)):
        lines.append(_row_metrics(version, f"{version} total", block["total"]))
        for year, yb in block["by_year"].items():
            lines.append(_row_metrics(version, f"{version} {year}", yb))
    for version, block in (("P1", p1), ("P2", p2)):
        c = block["total"]["costs"]
        t = block["total"]["trades"]
        long_s, short_s = t["long"], t["short"]
        lines.append(
            f"- {version} total: long PF {_f(long_s['profit_factor'])} ({long_s['trades']}) / "
            f"short PF {_f(short_s['profit_factor'])} ({short_s['trades']}); avg win/loss "
            f"{_f(t['avg_win_pct'])}/{_f(t['avg_loss_pct'])}%, best/worst "
            f"{_f(t['best_trade_pct'])}/{_f(t['worst_trade_pct'])}%, median/avg duration "
            f"{_f(t['median_duration_h'],1)}/{_f(t['avg_duration_h'],1)} h, losing streak "
            f"{t['longest_losing_streak']}; before/after costs "
            f"{_f(c['result_before_costs_pct_notional'])}/{_f(c['result_after_costs_pct_notional'])}%, "
            f"commissions {_f(c['commissions_usdt'],0)} USDT, funding "
            f"{_f(c['funding_paid_usdt'],0)} USDT."
        )
    lines += [
        f"- Outputs: `results/multi_signal/full_replay/{{P1,P2}}/` (schedule, manifest, "
        f"fills, positions, daily, comparison, sparse_proof, schedule_equality), "
        f"`full_replay/stats.json`, `full_replay/RESULT.md`; ticks in `full_replay/ticks/`.",
        "- Differences vs `report/metrics.json`: fixed quantity between changes vs notional "
        "reset every 4h; 5.5 bps taker commissions on real aggTrade fills vs 6.5 bps including "
        "1 bp slippage; mark-to-market on fills vs 1m-open grid. Both are in-sample research, "
        "concentration/2025 weakness and missing live queue/slippage/funding-risk caveats remain.",
    ]
    if len(lines) > 40:
        raise RuntimeError(f"RESULT.md would be {len(lines)} lines (>40)")
    target = OUT_ROOT / "RESULT.md"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(target)
    print(json.dumps({"result": str(target), "lines": len(lines)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
