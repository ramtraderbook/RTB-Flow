#!/usr/bin/env python3
"""CLI for RTB-Flow Familia B — Walk-Forward Optimization spike (3-fold, fixed params).

Orchestrates a purge/embargo rolling walk-forward: for each fold, runs a
fresh Replay Nautilus (`nautilus_trade_fill`, canonical, NEVER Cribado) on
the IS window and then the OOS window, reads back the metrics, and writes a
single `wfo.json` with per-fold decay and an aggregate PASS/WARNING/FAIL
verdict.

Mirrors the argparse/CLI style of `scripts/run_robustness.py` and
`scripts/run_backtest_nautilus.py`. Pure orchestration — this script never
imports `run_backtest_nautilus.py::main()`, it spawns it as a subprocess per
segment (see `backend_nautilus/analysis/wfo/fold_runner.py`).

NOTE: Must be run with the .venv-nautilus Python (same requirement as
`run_backtest_nautilus.py`):
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        scripts/run_wfo_nautilus.py ...

Usage:
    python scripts/run_wfo_nautilus.py \\
        --strategy momentum_long --from 2026-02-13 --to 2026-05-31 \\
        --k-folds 3 --dry-run

    python scripts/run_wfo_nautilus.py \\
        --strategy momentum_long --from 2026-02-13 --to 2026-05-31 \\
        --k-folds 3 --yes
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import json
import logging
import os
import sys
from datetime import date

# -- Path setup ---------------------------------------------------------------
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend_nautilus.analysis.wfo.contracts import WfoError, WfoRunIdentity  # noqa: E402
from backend_nautilus.analysis.wfo.fold_runner import run_fold  # noqa: E402
from backend_nautilus.analysis.wfo.purged_folds import generate_folds  # noqa: E402
from backend_nautilus.analysis.wfo.report import build_report  # noqa: E402

logger = logging.getLogger("run_wfo_nautilus")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments. Accepts optional argv for test injection."""
    parser = argparse.ArgumentParser(
        description="RTB-Flow v1.0 -- Familia B WFO spike (3-fold, fixed params)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/run_wfo_nautilus.py --strategy momentum_long \\
      --from 2026-02-13 --to 2026-05-31 --k-folds 3 --dry-run

  python scripts/run_wfo_nautilus.py --strategy momentum_long \\
      --from 2026-02-13 --to 2026-05-31 --k-folds 3 --yes

Recommended example window (OI-safe, ~108d): 2026-02-13 -> 2026-05-31.
        """,
    )
    parser.add_argument("--strategy", required=True, help="Strategy YAML name (no extension).")
    parser.add_argument("--from", dest="date_from", required=True, help="Overall window start, YYYY-MM-DD inclusive.")
    parser.add_argument("--to", dest="date_to", required=True, help="Overall window end, YYYY-MM-DD inclusive.")
    parser.add_argument("--k-folds", type=int, default=3, help="Number of rolling folds. Default: 3.")
    parser.add_argument("--is-days", type=int, default=10, help="In-sample window days (pre-purge). Default: 10.")
    parser.add_argument("--oos-days", type=int, default=5, help="Out-of-sample window days; also the fold stride. Default: 5.")
    parser.add_argument("--purge-days", type=int, default=1, help="Days trimmed off the tail of IS. Default: 1.")
    parser.add_argument("--embargo-days", type=int, default=1, help="Dead-space days between purged IS and OOS. Default: 1.")
    parser.add_argument("--capital", type=float, default=500.0, help="Initial capital in USDT. Default: 500.")
    parser.add_argument("--leverage", type=int, default=5, help="Leverage. Default: 5.")
    parser.add_argument("--slippage-pct", type=float, default=0.01, help="Slippage percentage per trade. Default: 0.01.")
    parser.add_argument("--fees-pct", type=float, default=0.055, help="Taker fee percentage. Default: 0.055.")
    parser.add_argument("--symbol", default="btcusdt", help="Symbol in lowercase. Default: btcusdt.")
    parser.add_argument("--data-dir", default=os.path.join(PROJECT_ROOT, "data"), help="Historical data directory.")
    parser.add_argument(
        "--strategies-dir",
        default=os.path.join(PROJECT_ROOT, "backend", "signals", "strategies"),
        help="YAML strategies directory.",
    )
    parser.add_argument("--seconds-per-day", type=float, default=161.0, help="Wall-time estimate + timeout scaling basis. Default: 161.0.")
    parser.add_argument(
        "--fixed-overhead-s",
        type=float,
        default=600.0,
        help="Fixed per-replay startup overhead (data load, warmup, indicator seeding) added to "
        "the timeout and wall-time estimate, on top of the per-day term. Default: 600.0 (10 min).",
    )
    parser.add_argument(
        "--timeout-safety",
        type=float,
        default=3.0,
        help="Safety multiplier applied to the per-day term of the per-segment subprocess "
        "timeout (does not affect the printed wall-time estimate). Increase if real replays "
        "are hitting timeouts. Default: 3.0.",
    )
    parser.add_argument("--output", default=None, help="Output wfo.json path. Default: results/wfo_<run_id>/wfo.json.")
    parser.add_argument("--dry-run", action="store_true", help="Print fold plan + estimate, launch nothing, exit 0.")
    parser.add_argument("--yes", "-y", action="store_true", help="Skip the interactive confirmation gate.")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable DEBUG logging.")
    return parser.parse_args(argv)


def _run_id(strategy: str, date_from: str, date_to: str, k_folds: int) -> str:
    safe_strategy = strategy.replace(os.sep, "_").replace("/", "_")
    return f"{safe_strategy}_{date_from}_{date_to}_k{k_folds}"


def _print_fold_plan(folds, seconds_per_day: float, fixed_overhead_s: float) -> float:
    total_days = 0
    print("-- WFO fold plan " + "-" * 55)
    for fold in folds:
        is_days = (date.fromisoformat(fold.is_to) - date.fromisoformat(fold.is_from)).days + 1
        oos_days = (date.fromisoformat(fold.oos_to) - date.fromisoformat(fold.oos_from)).days + 1
        total_days += is_days + oos_days
        print(
            f"  fold {fold.fold_id}: IS [{fold.is_from} .. {fold.is_to}] "
            f"gap={fold.gap_days}d OOS [{fold.oos_from} .. {fold.oos_to}]"
        )
    # Each of the 2*k_folds replays (IS + OOS per fold) pays its own fixed
    # startup overhead (data load, warmup, indicator seeding) — it does NOT
    # amortize across replays, so it must be added once per replay, not once
    # for the whole run.
    n_replays = 2 * len(folds)
    est_wall_s = n_replays * fixed_overhead_s + total_days * seconds_per_day
    print(
        f"  total replay-days: {total_days}  replays: {n_replays}  "
        f"fixed_overhead_s/replay: {fixed_overhead_s:.0f}  est. wall time: ~{est_wall_s / 3600.0:.1f}h"
    )
    print("-" * 72)
    return est_wall_s


def _print_summary(report) -> None:
    # ASCII-only: Windows console default codepage (cp1252) cannot encode
    # box-drawing unicode chars and would crash the CLI on print().
    print("-- Familia B WFO Summary " + "-" * 47)
    print(f"  strategy:            {report.run.strategy}")
    print(f"  window:              {report.run.date_from} -> {report.run.date_to}")
    print(f"  k_folds:             {report.run.k_folds}")
    print(f"  decay_metric:        {report.decay_metric}")
    for fold in report.folds:
        print(
            f"  fold {fold.fold_id}: IS pnl_pct={fold.is_metrics.total_pnl_pct:.4f} "
            f"OOS pnl_pct={fold.oos_metrics.total_pnl_pct:.4f} decay={fold.decay_pct:.4f}"
        )
    print(f"  oos_profitable_count: {report.oos_profitable_count}/{report.run.k_folds}")
    print(f"  median_decay_pct:    {report.median_decay_pct:.4f}")
    print(f"  verdict:             {report.verdict}")
    print(f"  dsr:                 N/A (fixed-param spike, no trials to deflate)")
    print("-" * 72)


def _nautilus_trader_importable() -> bool:
    """Cheap pre-flight sanity check: is `nautilus_trader` importable by the
    interpreter that will actually launch the replay subprocesses (`run_fold`
    defaults `python_exe=sys.executable`, i.e. the interpreter running THIS
    script)? Kept out of the --dry-run path; only checked right before
    launching real replays."""
    try:
        return importlib.util.find_spec("nautilus_trader") is not None
    except (ImportError, ValueError):
        return False


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    try:
        folds = generate_folds(
            args.date_from,
            args.date_to,
            k_folds=args.k_folds,
            is_days=args.is_days,
            oos_days=args.oos_days,
            purge_days=args.purge_days,
            embargo_days=args.embargo_days,
        )
    except WfoError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    est_wall_s = _print_fold_plan(folds, args.seconds_per_day, args.fixed_overhead_s)

    if args.dry_run:
        return 0

    if not _nautilus_trader_importable():
        print(
            "ERROR: 'nautilus_trader' is not importable by this interpreter. "
            "Run this script with the .venv-nautilus interpreter, e.g.:\n"
            "  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe "
            "scripts/run_wfo_nautilus.py ...",
            file=sys.stderr,
        )
        return 1

    if not args.yes:
        prompt = f"Launch {2 * len(folds)} replays (~{est_wall_s / 3600.0:.1f}h)? [y/N] "
        try:
            answer = input(prompt)
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Aborted.", file=sys.stderr)
            return 1

    run_id = _run_id(args.strategy, args.date_from, args.date_to, args.k_folds)
    out_root = os.path.join(PROJECT_ROOT, "results", f"wfo_{run_id}")
    os.makedirs(out_root, exist_ok=True)

    fold_results = []
    for spec in folds:
        try:
            fold_results.append(
                run_fold(
                    spec,
                    strategy=args.strategy,
                    capital=args.capital,
                    leverage=args.leverage,
                    slippage_pct=args.slippage_pct,
                    fees_pct=args.fees_pct,
                    symbol=args.symbol,
                    data_dir=args.data_dir,
                    strategies_dir=args.strategies_dir,
                    out_root=out_root,
                    seconds_per_day=args.seconds_per_day,
                    fixed_overhead_s=args.fixed_overhead_s,
                    timeout_safety=args.timeout_safety,
                )
            )
        except WfoError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1

    identity = WfoRunIdentity(
        strategy=args.strategy,
        date_from=args.date_from,
        date_to=args.date_to,
        k_folds=args.k_folds,
        is_days=args.is_days,
        oos_days=args.oos_days,
        purge_days=args.purge_days,
        embargo_days=args.embargo_days,
        anchored=False,
    )
    report = build_report(fold_results, identity=identity, decay_metric="total_pnl_pct")

    output_path = args.output or os.path.join(out_root, "wfo.json")
    report_dict = dataclasses.asdict(report)
    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(report_dict, fh, indent=2, sort_keys=True, default=str)

    logger.info("wfo.json written to %s", output_path)
    _print_summary(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
