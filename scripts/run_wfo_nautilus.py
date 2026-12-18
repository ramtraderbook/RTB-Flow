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
import hashlib
import importlib.util
import json
import logging
import math
import os
import sys
import traceback
from datetime import date

import yaml

# -- Path setup ---------------------------------------------------------------
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend_nautilus.analysis.wfo import search_space  # noqa: E402
from backend_nautilus.analysis.wfo.contracts import WfoError, WfoRunIdentity  # noqa: E402
from backend_nautilus.analysis.wfo.fold_runner import run_fold, run_folds  # noqa: E402
from backend_nautilus.analysis.wfo.optimizer import optimize_fold  # noqa: E402
from backend_nautilus.analysis.wfo.purged_folds import generate_folds  # noqa: E402
from backend_nautilus.analysis.wfo.report import build_report  # noqa: E402

logger = logging.getLogger("run_wfo_nautilus")

# G10 (judgment-day round 1) — semantic exit codes, consistent with
# `run_scenarios_nautilus.py`'s `_EXIT_CODES`/`_EXIT_CODE_ABORT`: the CLI
# used to conflate a legitimate FAIL verdict with a `WfoError` abort
# (subprocess/fidelity failure), both returning bare `1`.
_EXIT_CODES = {
    "PASS": 0,
    "WARNING": 4,
    "FAIL": 1,
}

# Distinct from FAIL=1: a `WfoError` abort (subprocess failure, timeout,
# stale-artifact/read-back fidelity guard, missing nautilus_trader, etc.)
# is a fidelity-guard/environment failure, not a legitimate FAIL verdict.
_EXIT_CODE_ABORT = 5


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
    parser.add_argument("--workers", type=int, default=1, help="Maximum concurrent fixed-param segments. Default: 1; incompatible with --optimize when greater than 1.")
    parser.add_argument("--legacy-bar-exits", action="store_true", help="Use legacy bar-close exits in every fold replay.")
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
    # -- Familia B (Optuna) ----------------------------------------------------
    parser.add_argument(
        "--optimize",
        action="store_true",
        help="Run a per-fold Optuna TPE search on the IS window instead of a fixed-param replay "
        "(routes each fold through optimizer.optimize_fold instead of fold_runner.run_fold).",
    )
    parser.add_argument("--n-trials", type=int, default=30, help="Optuna trials per fold. Default: 30.")
    parser.add_argument(
        "--fitness-metric",
        choices=["total_pnl_pct", "sharpe_ratio", "profit_factor", "calmar_ratio"],
        default="total_pnl_pct",
        help="Metric the optimizer maximizes on the IS window. Default: total_pnl_pct "
        "(haircut-aware — for a nautilus_trade_fill segment this is the post-hoc "
        "execution-haircut-adjusted PnL%%, same basis the decay verdict already uses). "
        "sharpe_ratio/profit_factor/calmar_ratio are execution-cost-BLIND ratio metrics "
        "computed from the raw trade ledger — selecting one explicitly prints a WARNING "
        "at run start.",
    )
    parser.add_argument(
        "--min-trades", type=int, default=5, help="Trials with fewer IS trades than this are pruned. Default: 5."
    )
    parser.add_argument("--seed", type=int, default=42, help="Optuna TPE sampler seed. Default: 42.")
    args = parser.parse_args(argv)

    if args.workers < 1:
        parser.error("--workers must be >= 1")

    # B2 (judgment-day round 2): a malformed --from/--to used to raise an
    # unhandled ValueError traceback (exit code 1 — indistinguishable from a
    # legitimate FAIL verdict). Mirror run_scenarios_nautilus.py's date
    # validation: reject via parser.error() (exit code 2, same contract as
    # a missing required arg) instead of letting a bad date crash the CLI.
    try:
        parsed_from = date.fromisoformat(args.date_from)
        parsed_to = date.fromisoformat(args.date_to)
    except ValueError as exc:
        parser.error(f"invalid --from/--to date: {exc}")
        # parser.error() raises SystemExit(2); nothing to do after this point.

    if parsed_from > parsed_to:
        parser.error(f"--from ({args.date_from}) must be <= --to ({args.date_to})")

    return args


def _run_id(
    strategy: str,
    date_from: str,
    date_to: str,
    k_folds: int,
    *,
    is_days: int,
    oos_days: int,
    purge_days: int,
    embargo_days: int,
    optimize: bool,
    seed: int,
    n_trials: int,
    fitness_metric: str,
    fees_pct: float,
    slippage_pct: float,
    capital: float,
    leverage: int,
    min_trades: int,
    symbol: str,
    data_dir: str,
    strategies_dir: str,
    legacy_bar_exits: bool = False,
) -> str:
    """Run id for `results/wfo_<id>/`. G6 (judgment-day round 1, hardened in
    round 2): two materially different runs (fixed-param vs `--optimize`, or
    different seed/n_trials/fitness_metric/fees/slippage/is-oos-purge-embargo-
    days/capital/leverage/min-trades/symbol) used to collide on
    `strategy+dates+k_folds` alone — the second run's subprocess would
    silently overwrite the first run's `wfo.json` AND its per-fold dirs.
    Round-2 fix: the hash omitted capital/leverage/min_trades/symbol, so two
    runs differing ONLY in leverage collided — and G5's `run_segment`
    pre-clean now actively `rmtree`s the first run's fold dirs before
    overwriting, making the exact silent-overwrite this run-id hash exists to
    prevent actively destructive. A short stable hash of the full
    distinguishing config makes every materially-different config land in
    its own results dir, while an identical rerun (e.g. a retry) still reuses
    the same dir.

    Round-3 fix (FIX C, judgment-day): also fold in `data_dir`/
    `strategies_dir` — different YAML content under the same strategy name
    (via a different `--strategies-dir`) or a different `--data-dir` are
    also materially different runs that should not collide.
    """
    safe_strategy = strategy.replace(os.sep, "_").replace("/", "_")
    # Normalize seed/n_trials to 0 for fixed-param runs (consistent with the
    # honest identity echo, FIX 1): a fixed-param WFO replay has no RNG/Optuna,
    # so two runs differing only in --seed/--n-trials are byte-identical and
    # must share the same results dir instead of leaving duplicate trees.
    hash_seed = seed if optimize else 0
    hash_n_trials = n_trials if optimize else 0
    config_key = "|".join(
        str(v)
        for v in (
            is_days,
            oos_days,
            purge_days,
            embargo_days,
            optimize,
            hash_seed,
            hash_n_trials,
            fitness_metric,
            fees_pct,
            slippage_pct,
            capital,
            leverage,
            min_trades,
            symbol,
            data_dir,
            strategies_dir,
        )
    )
    if legacy_bar_exits:
        config_key += "|legacy_bar_exits"
    config_hash = hashlib.sha256(config_key.encode("utf-8")).hexdigest()[:8]
    return f"{safe_strategy}_{date_from}_{date_to}_k{k_folds}_{config_hash}"


def _print_fold_plan(
    folds,
    seconds_per_day: float,
    fixed_overhead_s: float,
    *,
    optimize: bool = False,
    n_trials: int = 0,
) -> float:
    total_days = 0
    total_is_days = 0
    total_oos_days = 0
    print("-- WFO fold plan " + "-" * 55)
    for fold in folds:
        is_days = (date.fromisoformat(fold.is_to) - date.fromisoformat(fold.is_from)).days + 1
        oos_days = (date.fromisoformat(fold.oos_to) - date.fromisoformat(fold.oos_from)).days + 1
        total_days += is_days + oos_days
        total_is_days += is_days
        total_oos_days += oos_days
        print(
            f"  fold {fold.fold_id}: IS [{fold.is_from} .. {fold.is_to}] "
            f"gap={fold.gap_days}d OOS [{fold.oos_from} .. {fold.oos_to}]"
        )
    if optimize:
        # Each fold pays n_trials * IS_cost (one fresh IS replay per trial,
        # each with its own fixed startup overhead) + ONE OOS_cost (the
        # single best-params validation replay). Does NOT amortize the
        # fixed overhead across trials or folds.
        n_replays = len(folds) * n_trials + len(folds)
        est_wall_s = (
            len(folds) * n_trials * fixed_overhead_s
            + total_is_days * n_trials * seconds_per_day
            + len(folds) * fixed_overhead_s
            + total_oos_days * seconds_per_day
        )
        print(
            f"  --optimize: n_trials={n_trials}/fold  total IS replay-days (x n_trials): "
            f"{total_is_days * n_trials}  total OOS replay-days: {total_oos_days}  "
            f"replays: {n_replays}  fixed_overhead_s/replay: {fixed_overhead_s:.0f}  "
            f"est. wall time: ~{est_wall_s / 3600.0:.1f}h"
        )
    else:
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
    # A1 (judgment-day round 2): disclose which fill model/execution mode
    # produced every fold's IS/OOS metrics (SegmentMetrics already carries
    # exit_model/execution_mode, but it was never surfaced to a human). All
    # folds share the same fidelity-guarded values, so the first fold's IS
    # metrics are representative.
    if report.folds:
        first_is = report.folds[0].is_metrics
        exit_model_str = first_is.exit_model or "N/A (pre-exit_model artifact)"
        print(f"  exit_model:          {exit_model_str}")
        print(f"  execution_mode:      {first_is.execution_mode}")
        # GROUP A (judgment-day round 3): validation_status was already
        # read back from metrics.json into SegmentMetrics but never
        # surfaced here — a human reading only this summary could not
        # tell WARNING/BLOCKED replays apart from VALIDATED ones.
        print(f"  validation_status:   {first_is.validation_status}")
    print(f"  decay_metric:        {report.decay_metric}")
    print(
        f"  fitness_metric:      {report.fitness_metric} "
        f"(haircut_aware={report.fitness_metric_haircut_aware})"
    )
    for fold in report.folds:
        print(
            f"  fold {fold.fold_id}: IS pnl_pct={fold.is_metrics.total_pnl_pct:.4f} "
            f"OOS pnl_pct={fold.oos_metrics.total_pnl_pct:.4f} decay={fold.decay_pct:.4f}"
        )
    print(f"  oos_profitable_count: {report.oos_profitable_count}/{report.run.k_folds}")
    print(f"  median_decay_pct:    {report.median_decay_pct:.4f}")
    print(f"  verdict:             {report.verdict}")
    if report.dsr is not None:
        print(f"  dsr (fold-min):      {report.dsr:.4f}")
    else:
        print(f"  dsr:                 N/A (fixed-param spike, no trials to deflate)")
    print("-" * 72)


def _resolve_strategy_yaml_path(strategies_dir: str, name: str) -> str | None:
    """Return the path to `name`'s YAML under `strategies_dir` (.yaml or .yml),
    or `None` if neither exists. CLI-layer helper only -- mirrors
    `run_backtest_nautilus.py::_find_strategy_file` without its `sys.exit`
    side effect (by the time this runs, the WFO folds already ran; a `None`
    here just means `wfo.json`'s content-bind field is stamped without a hash
    rather than aborting a completed run). Exact mirror of
    `run_scenarios_nautilus.py::_resolve_strategy_yaml_path` (same pattern
    already used for `scenarios.json`'s `meta.strategy_yaml_sha256`)."""
    for ext in (".yaml", ".yml"):
        candidate = os.path.join(strategies_dir, f"{name}{ext}")
        if os.path.isfile(candidate):
            return candidate
    return None


def _sha256_file(path: str) -> str | None:
    """Return the hex sha256 digest of `path`'s bytes, or `None` if unreadable.
    Exact mirror of `run_scenarios_nautilus.py::_sha256_file`."""
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def _load_base_strategy_dict(strategies_dir: str, strategy: str) -> dict:
    """Resolve `<strategies_dir>/<strategy>.yaml|.yml` and `yaml.safe_load` it.

    Local re-implementation of the lookup order used by
    `run_backtest_nautilus.py::_find_strategy_file` — deliberately NOT
    imported from that module (per the spec's Module Isolation requirement,
    `run_backtest_nautilus.py::main()` must never be imported as a callable
    by anything under `wfo/` or this script; keeping this lookup local
    avoids any accidental import-time coupling to that script's globals).
    """
    for ext in (".yaml", ".yml"):
        path = os.path.join(strategies_dir, f"{strategy}{ext}")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                return yaml.safe_load(fh)
    raise WfoError(
        f"--optimize: strategy '{strategy}' not found in '{strategies_dir}' (.yaml/.yml)"
    )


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


def _validate_slippage_pct(slippage_pct: float) -> None:
    """R3: fail loud upfront on a NEGATIVE --slippage-pct, mirroring
    `run_backtest_nautilus.py::_validate_slippage_pct`. A negative execution
    cost is meaningless and silently INFLATES PnL (a negative haircut) with
    no warning -- unlike exactly 0, which is a legitimate (if cost-blind)
    value and only warrants a WARNING (see the `<= 0` branch in `_run`).

    Rejecting this upfront at CLI arg-validation time (instead of letting it
    fail deep inside the per-fold `run_backtest_nautilus.py` subprocess,
    which exits 2 there) keeps the failure locus obvious to the operator --
    before any fold subprocess is spawned.

    R3 round 2: also fail loud on a non-finite --slippage-pct (NaN/inf).
    `nan < 0` is False in Python, so a NaN would otherwise pass this check
    silently and poison the downstream haircut cost (NaN/inf PnL). Keep this
    byte-identical to `run_backtest_nautilus.py::_validate_slippage_pct`."""
    if not math.isfinite(slippage_pct):
        raise ValueError(
            f"--slippage-pct must be a finite number (got {slippage_pct!r}) — "
            "NaN/inf would poison the execution haircut cost."
        )
    if slippage_pct < 0:
        raise ValueError(
            f"--slippage-pct must be >= 0 (got {slippage_pct!r}) — a negative "
            "execution cost is meaningless and would silently INFLATE PnL."
        )


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    try:
        _validate_slippage_pct(args.slippage_pct)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(2)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    try:
        return _run(args)
    except WfoError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return _EXIT_CODE_ABORT
    except Exception as exc:  # noqa: BLE001 — GROUP D (judgment-day round 3):
        # any non-domain exception (FileExistsError, OSError,
        # PermissionError, ...) must still map to the abort exit code, not
        # an unhandled traceback with exit 1 (== FAIL conflation). WfoError
        # is caught above first so its message/exit code are unchanged.
        # judgment-day round 3 re-judge (FIX 7): print the full traceback
        # too — an operator needs the stack, not just `str(exc)`, to debug
        # a non-domain crash.
        traceback.print_exc(file=sys.stderr)
        print(f"ERROR: {exc}", file=sys.stderr)
        return _EXIT_CODE_ABORT


_RATIO_FITNESS_METRICS = frozenset({"sharpe_ratio", "profit_factor", "calmar_ratio"})


def _run(args: argparse.Namespace) -> int:
    if args.optimize and args.workers > 1:
        print("ERROR: --optimize cannot be combined with --workers > 1", file=sys.stderr)
        return _EXIT_CODE_ABORT
    # H2 (c)-slice fidelity fix (fix/fill-fidelity-r2): the CLI default is
    # now "total_pnl_pct" (haircut-aware), so a ratio metric only reaches
    # here when the operator EXPLICITLY opted back into it via --fitness-metric.
    # Loud, non-blocking disclosure — the operator opted in, we just make the
    # execution-cost-blindness impossible to miss.
    if args.optimize and args.fitness_metric in _RATIO_FITNESS_METRICS:
        print(
            f"WARNING: fitness metric '{args.fitness_metric}' is execution-cost-BLIND "
            "(computed from the raw, pre-execution-haircut trade ledger); "
            "'total_pnl_pct' is haircut-aware and is the default.",
            file=sys.stderr,
        )
    # L1 (fill-fidelity R2): --slippage-pct 0 disables the post-hoc execution
    # haircut entirely (nautilus_trade_fill mode). Loud, non-blocking
    # disclosure — the operator opted in, we just make the
    # execution-cost-blindness impossible to miss.
    if args.slippage_pct <= 0:
        print(
            "WARNING: execution haircut disabled (--slippage-pct 0) -- "
            "VALIDATED verdicts will be execution-cost-blind.",
            file=sys.stderr,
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
        return _EXIT_CODE_ABORT

    est_wall_s = _print_fold_plan(
        folds,
        args.seconds_per_day,
        args.fixed_overhead_s,
        optimize=args.optimize,
        n_trials=args.n_trials,
    )

    if args.workers > 1:
        print(f"  concurrent segments: up to {args.workers} (--workers)")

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
        return _EXIT_CODE_ABORT

    # TOCTOU fix (judgment-day round 1, GRUPO E -- WARNING): hash the
    # strategy YAML HERE, at strategy-load time -- BEFORE any fold subprocess
    # is spawned (mirrors the analogous fix in `run_backtest_nautilus.py`'s
    # `main()`) -- instead of re-reading the file from disk AFTER the entire
    # k-fold run completes (potentially hours later for a long WFO). Each
    # per-fold `run_backtest_nautilus.py` subprocess ALSO independently
    # stamps its own `metrics.json["strategy_yaml_sha256"]` at ITS OWN
    # load time now (same fix, that CLI); this run-level hash is the
    # aggregate stamp `wfo.json`'s content-bind field uses (`WfoGate.
    # evaluate`, `campaign/gates/analysis_gates.py`). A residual gap remains
    # between THIS hash and the file each individual fold subprocess opens
    # later in the run -- closing that fully would require re-hashing
    # per-fold and cross-checking against this run-level value, out of scope
    # for this fix; documented, not hidden.
    _wfo_strategy_yaml_path = _resolve_strategy_yaml_path(args.strategies_dir, args.strategy)
    _strategy_yaml_sha256_at_load = (
        _sha256_file(_wfo_strategy_yaml_path) if _wfo_strategy_yaml_path is not None else None
    )

    n_replays_prompt = (len(folds) * args.n_trials + len(folds)) if args.optimize else (2 * len(folds))
    if not args.yes:
        prompt = f"Launch {n_replays_prompt} replays (~{est_wall_s / 3600.0:.1f}h)? [y/N] "
        try:
            answer = input(prompt)
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Aborted.", file=sys.stderr)
            # Round-2 fix (FIX 5, judgment-day): a declined/EOF confirmation
            # prompt used to return the SAME code (1) as a legitimate FAIL
            # verdict — automation reading the exit code could not tell
            # "user said no" apart from "strategy failed". Reuse the
            # abort code so it's distinguishable from both PASS/WARNING/FAIL.
            return _EXIT_CODE_ABORT

    run_id = _run_id(
        args.strategy,
        args.date_from,
        args.date_to,
        args.k_folds,
        is_days=args.is_days,
        oos_days=args.oos_days,
        purge_days=args.purge_days,
        embargo_days=args.embargo_days,
        optimize=args.optimize,
        seed=args.seed,
        n_trials=args.n_trials,
        fitness_metric=args.fitness_metric,
        fees_pct=args.fees_pct,
        slippage_pct=args.slippage_pct,
        capital=args.capital,
        leverage=args.leverage,
        min_trades=args.min_trades,
        symbol=args.symbol,
        data_dir=args.data_dir,
        strategies_dir=args.strategies_dir,
        legacy_bar_exits=args.legacy_bar_exits,
    )
    out_root = os.path.join(PROJECT_ROOT, "results", f"wfo_{run_id}")
    os.makedirs(out_root, exist_ok=True)

    base_dict = None
    space = None
    if args.optimize:
        try:
            base_dict = _load_base_strategy_dict(args.strategies_dir, args.strategy)
        except WfoError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return _EXIT_CODE_ABORT
        space = search_space.build_space(base_dict)
        tmp_root = os.path.join(out_root, "_trials_tmp")

    fold_results = []
    # --optimize with --workers > 1 was refused at the top of _run().
    parallel = args.workers > 1
    if parallel:
        try:
            fold_results = run_folds(
                folds,
                workers=args.workers,
                legacy_bar_exits=args.legacy_bar_exits,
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
        except WfoError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return _EXIT_CODE_ABORT
    for spec in ([] if parallel else folds):
        try:
            if args.optimize:
                fold_results.append(
                    optimize_fold(
                        spec,
                        base_dict=base_dict,
                        strategy=args.strategy,
                        space=space,
                        n_trials=args.n_trials,
                        fitness_metric=args.fitness_metric,
                        min_trades=args.min_trades,
                        seed=args.seed,
                        out_root=out_root,
                        tmp_root=tmp_root,
                        legacy_bar_exits=args.legacy_bar_exits,
                        capital=args.capital,
                        leverage=args.leverage,
                        slippage_pct=args.slippage_pct,
                        fees_pct=args.fees_pct,
                        symbol=args.symbol,
                        data_dir=args.data_dir,
                        seconds_per_day=args.seconds_per_day,
                        fixed_overhead_s=args.fixed_overhead_s,
                        timeout_safety=args.timeout_safety,
                        python_exe=sys.executable,
                    )
                )
            else:
                fold_results.append(
                    run_fold(
                        spec,
                        legacy_bar_exits=args.legacy_bar_exits,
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
            return _EXIT_CODE_ABORT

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
        # A2 (judgment-day round 2) — echo the PnL-material replay params.
        capital=args.capital,
        leverage=args.leverage,
        fees_pct=args.fees_pct,
        slippage_pct=args.slippage_pct,
        # FIX 1 (judgment-day round 2 re-judge): n_trials/seed only mean
        # something when Optuna actually ran (--optimize). Echoing the CLI
        # defaults on a fixed-param run would dishonestly claim trials that
        # never happened, violating the n_trials-honesty invariant.
        seed=args.seed if args.optimize else 0,
        n_trials=args.n_trials if args.optimize else 0,
        optimize=args.optimize,
    )
    if args.optimize:
        report = build_report(
            fold_results, identity=identity, decay_metric="total_pnl_pct", fitness_metric=args.fitness_metric
        )
    else:
        report = build_report(fold_results, identity=identity, decay_metric="total_pnl_pct")

    output_path = args.output or os.path.join(out_root, "wfo.json")
    from backend_nautilus.analysis.wfo.contracts import segment_receipt_dict
    report_dict = dataclasses.asdict(report, dict_factory=segment_receipt_dict)
    # Task 4.0 (campaign-governance-layer): content-bind hash for the WFO
    # gate (campaign/gates/analysis_gates.py::WfoGate), same field name/
    # mechanism `scenarios.json`'s `meta.strategy_yaml_sha256` already uses
    # (design.md D-5) -- top-level here (not nested under `meta`), matching
    # exactly what `WfoGate.evaluate` already reads via
    # `payload.get("strategy_yaml_sha256")`. Additive envelope key only, NOT
    # a `WfoReport` dataclass field (`contracts.py`/`report.py` untouched, no
    # SCHEMA_VERSION bump) -- no fold/decay/verdict math reads or depends on
    # this field. `None` (missing/unreadable YAML) keeps old artifacts and
    # any consumer that never reads this field parsing unchanged; the gate's
    # `assert_content_bound` already refuses an absent/`None` field, which is
    # the INTENDED fail-closed behavior for an unbound artifact.
    #
    # GRUPO E fix (judgment-day round 1 -- WARNING): reuse the hash captured
    # at strategy-load time (BEFORE any fold subprocess was spawned, see
    # `_run()` above) instead of re-reading the file from disk NOW -- after
    # the entire k-fold run has already completed, potentially hours later.
    report_dict["strategy_yaml_sha256"] = _strategy_yaml_sha256_at_load
    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(report_dict, fh, indent=2, sort_keys=True, default=str)

    logger.info("wfo.json written to %s", output_path)
    _print_summary(report)
    # G10 (judgment-day round 1) — semantic exit code from the verdict
    # (PASS=0/WARNING=4/FAIL=1), consistent with run_scenarios_nautilus.py's
    # promotion-gate mapping, instead of an unconditional 0.
    return _EXIT_CODES.get(report.verdict, 1)


if __name__ == "__main__":
    sys.exit(main())
