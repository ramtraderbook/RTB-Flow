#!/usr/bin/env python3
"""Batch SCREENING runner for RTB-Flow Nautilus-native cache evaluator.

Evaluates N strategies over a shared DayCache range (single load per day).
All results are labeled SCREENING — finalists require fresh Nautilus replay.

Usage:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        scripts/run_batch_nautilus.py \\
        --strategy-list momentum_long absorption_fade_long \\
        --from 2026-01-01 --to 2026-01-07

    # Verbose output with custom capital
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        scripts/run_batch_nautilus.py \\
        --strategy-list momentum_long absorption_fade_long institutional_divergence_long \\
        --from 2026-01-01 --to 2026-01-31 \\
        --capital 1000 --leverage 5 --verbose

Notes:
  - Requires the .venv-nautilus environment (nautilus_trader must be importable).
  - Results are SCREENING only; finalists must be re-run with run_backtest_nautilus.py.
  - Maker strategies are evaluated for signals only; financial results are unavailable.
  - Output goes to results/batch_{timestamp}/ (per-strategy metrics.json + summary).
"""

import argparse
import json
import sys
import os
from datetime import datetime, timezone
from pathlib import Path

# ── Path setup ─────────────────────────────────────────────────────────────────
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"

for _p in [NAUTILUS_ROOT, PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
sys.path.insert(0, NAUTILUS_ROOT)
sys.path.insert(0, PROJECT_ROOT)

# ── Venv guard ─────────────────────────────────────────────────────────────────
try:
    import nautilus_trader  # noqa: F401
except ImportError:
    print(
        "ERROR: nautilus_trader not importable.\n"
        "Run with the .venv-nautilus interpreter:\n"
        "  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe "
        "scripts/run_batch_nautilus.py ...",
        file=sys.stderr,
    )
    sys.exit(1)


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Batch SCREENING backtest via Nautilus-native cache (maker signals only, no maker PnL).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--strategy-list",
        nargs="+",
        required=True,
        metavar="STRATEGY",
        help="One or more strategy names (YAML base names, no .yaml extension).",
    )
    p.add_argument("--from", dest="date_from", required=True, metavar="YYYY-MM-DD")
    p.add_argument("--to", dest="date_to", required=True, metavar="YYYY-MM-DD")
    p.add_argument("--capital", type=float, default=500.0, metavar="USDT")
    p.add_argument("--leverage", type=int, default=5)
    p.add_argument("--fees-pct", type=float, default=0.055, dest="fees_pct",
                   help="Taker fee as percentage (default: 0.055 = 0.055%%)")
    p.add_argument("--slippage-pct", type=float, default=0.01, dest="slippage_pct")
    p.add_argument("--cache-dir", default="", dest="cache_dir")
    p.add_argument(
        "--imbalance-warmup-days",
        type=int,
        default=0,
        help=(
            "Opt-in Imbalance aggTrades pre-start warmup lookback in UTC days. "
            "Must match the cache build setting. Default 0 keeps cold cache identity."
        ),
    )
    p.add_argument("--strategies-dir", default="", dest="strategies_dir")
    p.add_argument("--verbose", action="store_true")
    return p.parse_args()


def _summary_row(name: str, metrics: dict) -> dict:
    if metrics.get("execution_ignored") == "maker":
        return {
            "strategy": name,
            "total_trades": None,
            "win_rate": None,
            "pnl_net": None,
            "final_capital": None,
            "result_class": metrics["result_class"],
            "cache_source": metrics["cache_source"],
            "execution_ignored": metrics["execution_ignored"],
            "approximate": metrics["approximate"],
            "execution_note": metrics["execution_note"],
        }
    return {
        "strategy": name,
        "total_trades": metrics.get("total_trades", 0),
        "win_rate": metrics.get("win_rate", 0.0),  # already 0-100 scale
        "pnl_net": metrics.get("total_pnl", 0.0),
        "final_capital": metrics.get("final_capital", 0.0),
        "result_class": metrics.get("result_class", "SCREENING"),
        "cache_source": metrics.get("cache_source", ""),
    }


def _format_pnl(pnl: float | None) -> str:
    return "N/A" if pnl is None else f"${pnl:+,.2f}"


def _print_summary(rows: list[dict]) -> None:
    headers = ["Strategy", "Trades", "Win%", "PnL", "Final $", "Class"]
    widths = [max(len(h), 35) for h in headers]
    widths[0] = max(widths[0], max(len(r["strategy"]) for r in rows) + 2)

    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    hdr = "|" + "|".join(f" {h:<{w}} " for h, w in zip(headers, widths)) + "|"

    print(sep)
    print(hdr)
    print(sep)
    for r in rows:
        trade_count = r["total_trades"]
        win_rate = r["win_rate"]
        capital = r["final_capital"]
        cols = [
            r["strategy"],
            "N/A" if trade_count is None else str(trade_count),
            "N/A" if win_rate is None else (f"{win_rate:.1f}%" if trade_count else "—"),
            _format_pnl(r["pnl_net"]),
            "N/A" if capital is None else f"${capital:,.2f}",
            r["result_class"],
        ]
        print("|" + "|".join(f" {c:<{w}} " for c, w in zip(cols, widths)) + "|")
    print(sep)


def _disabled_strategies(names: list[str], strategies_dir: str) -> list[str]:
    """Nombres pedidos cuyo YAML declara ``enabled: false``.

    El motor salta una estrategia deshabilitada antes de evaluarla, asi que el
    batch la reportaria como "0 trades". Un YAML ausente o ilegible no se juzga
    aca: el evaluador ya lo maneja.
    """
    import yaml

    root = Path(strategies_dir) if strategies_dir else (
        Path(PROJECT_ROOT) / "backend" / "signals" / "strategies"
    )
    disabled: list[str] = []
    for name in names:
        # Mismas extensiones que acepta strategy_loader.load_strategies.
        for extension in (".yaml", ".yml"):
            try:
                data = yaml.safe_load((root / f"{name}{extension}").read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError):
                continue
            if isinstance(data, dict) and data.get("enabled", True) is False:
                disabled.append(name)
                break
    return disabled


def main() -> None:
    args = _parse_args()

    disabled = _disabled_strategies(args.strategy_list, args.strategies_dir)
    if disabled:
        print(
            f"ERROR: {len(disabled)} requested strategy/ies have 'enabled: false' "
            "and would be skipped by the engine (reported as 0 trades): "
            f"{', '.join(disabled)}\n"
            "  Set 'enabled: true' in the YAML, or remove them from --strategy-list.",
            file=sys.stderr,
        )
        sys.exit(2)

    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        batch_evaluate_from_nautilus_cache,
    )

    print(
        f"\nRTB-Flow Batch SCREENING  |  {len(args.strategy_list)} strategies"
        f"  |  {args.date_from} -> {args.date_to}"
    )
    print("  All results are SCREENING. Finalists require fresh Nautilus replay.\n")

    batch_result = batch_evaluate_from_nautilus_cache(
        strategy_names=args.strategy_list,
        date_from=args.date_from,
        date_to=args.date_to,
        initial_capital=args.capital,
        leverage=args.leverage,
        fees_pct=args.fees_pct,
        slippage_pct=args.slippage_pct,
        strategies_dir=args.strategies_dir,
        cache_dir=args.cache_dir,
        imbalance_warmup_enabled=args.imbalance_warmup_days > 0,
        imbalance_warmup_lookback_days=args.imbalance_warmup_days,
        verbose=args.verbose,
    )

    # Output directory
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    out_dir = Path(PROJECT_ROOT) / "results" / f"batch_{timestamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    # M3/L2 introduced result_class="UNRELIABLE" (unclean eval — dropped
    # registry writes or _evaluate() errors) and INVALID (contract/config
    # error, e.g. an inactive-module exit_condition). Neither is a batch
    # bug — both are legitimate, expected classifications a ranking
    # consumer must be able to see and exclude. Only an UNKNOWN class would
    # indicate an evaluator bug.
    _KNOWN_RESULT_CLASSES = {"SCREENING", "UNRELIABLE", "INVALID"}
    flagged_rows: list[dict] = []

    summary_rows: list[dict] = []
    for name, (trades, metrics, _strategy) in batch_result.items():
        result_class = metrics.get("result_class")
        assert result_class in _KNOWN_RESULT_CLASSES, (
            f"BUG: {name} emitted unknown result_class={result_class!r} — "
            f"expected one of {sorted(_KNOWN_RESULT_CLASSES)}"
        )
        assert metrics.get("cache_source") == "nautilus_native", (
            f"BUG: {name} cache_source={metrics.get('cache_source')!r}"
        )

        metrics_path = out_dir / f"{name}.json"
        with open(metrics_path, "w") as fh:
            json.dump(metrics, fh, indent=2, default=str)

        row = _summary_row(name, metrics)
        summary_rows.append(row)
        if result_class in ("UNRELIABLE", "INVALID"):
            flagged_rows.append({"strategy": name, "result_class": result_class})

        if args.verbose:
            activity = (f"{len(metrics['entry_times'])} entry signals" if row.get("execution_ignored") == "maker"
                        else f"{len(trades)} trades")
            print(f"  {name}: {activity}  PnL={_format_pnl(row['pnl_net'])}  [{result_class}]")

    # Summary table
    print("\nBatch summary:")
    _print_summary(summary_rows)
    for note in dict.fromkeys(row["execution_note"] for row in summary_rows if "execution_note" in row):
        print(f"  {note}")

    if flagged_rows:
        print(
            f"\n  WARNING: {len(flagged_rows)} strategy/ies flagged non-SCREENING "
            "(excluded from any promotion decision):"
        )
        for row in flagged_rows:
            print(f"    - {row['strategy']}: {row['result_class']}")

    # Combined summary JSON
    summary_path = out_dir / "batch_summary.json"
    with open(summary_path, "w") as fh:
        json.dump(
            {
                "batch_ts": timestamp,
                "date_from": args.date_from,
                "date_to": args.date_to,
                "strategies": len(args.strategy_list),
                "result_class": "SCREENING",
                "flagged_strategies": flagged_rows,
                "cache_source": "nautilus_native",
                "note": (
                    "All results are SCREENING-only. "
                    "Candidates passing threshold require fresh Nautilus replay "
                    "(run_backtest_nautilus.py) before being treated as validated. "
                    "See 'flagged_strategies' for any UNRELIABLE/INVALID results — "
                    "these must never be promoted regardless of PnL/WR."
                ),
                "rows": summary_rows,
            },
            fh,
            indent=2,
            default=str,
        )

    print(f"\nResults written to: {out_dir}")
    print(
        "  REMINDER: SCREENING results only. "
        "Run run_backtest_nautilus.py for finalists.\n"
    )


if __name__ == "__main__":
    main()
