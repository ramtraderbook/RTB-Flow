#!/usr/bin/env python3
"""CLI for RTB-Flow Familia A robustness analysis (post-processing, offline).

Reads `trades.json` / `metrics.json` / `equity.json` from an existing
`results/nautilus_*/` directory (written by `run_backtest_nautilus.py`),
computes bootstrap CIs, Monte Carlo trade-order permutation, Deflated
Sharpe Ratio, what-if scenarios and PBO/CSCV, and writes a single
`robustness.json` next to the source artifacts.

Mirrors the argparse style of `scripts/run_backtest_nautilus.py`. Pure
post-processing — runs NO backtest, imports nothing from indicators/,
signals/, depth/ (see backend_nautilus/analysis/ design docs).

Usage:
    python scripts/run_robustness.py \\
        --input results/nautilus_20260310_.../ \\
        --n-trials 25

    python scripts/run_robustness.py \\
        --input results/nautilus_20260310_.../ \\
        --n-trials 25 --seed 7 --n-resamples 5000 --n-permutations 5000 \\
        --output results/nautilus_20260310_.../robustness.json --verbose
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
import sys
import traceback

# ── Path setup ───────────────────────────────────────────────────────────────
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend_nautilus.analysis import runner  # noqa: E402
from backend_nautilus.analysis.contracts import RobustnessInputError  # noqa: E402
from backend_nautilus.analysis.loader import load_run  # noqa: E402

logger = logging.getLogger("run_robustness")


def _strategy_yaml_sha256_from_metrics(metrics: dict) -> str | None:
    """Return `metrics["strategy_yaml_sha256"]`, or `None` if `metrics` is
    not a dict or lacks the field (an artifact written before
    `run_backtest_nautilus.py` started stamping the hash at strategy-load
    time -- see that CLI's `_save_outputs`/`main`).

    This CLI (`run_robustness.py`) takes `--input <results dir>`, not
    `--strategy`/`--strategies-dir` -- unlike `run_backtest_nautilus.py`/
    `run_wfo_nautilus.py`/`run_scenarios_nautilus.py`, there is no YAML
    path here to independently hash. `robustness.json` is DERIVED from an
    existing backtest's artifacts, so the most faithful content-bind is to
    PROPAGATE the exact hash the source backtest already stamped into its
    own `metrics.json` at ITS load time, rather than re-hashing a YAML that
    may have changed on disk since that backtest ran.

    Finding F (judgment day round 1 de fix -- SUGGESTION): this now takes
    the ALREADY-PARSED `metrics` dict (`RunInputs.metrics`, populated by
    the SINGLE `loader.load_run` read of `metrics.json`) instead of
    re-opening `metrics.json` from disk a second time. The previous version
    read `metrics.json` TWICE -- once via `load_run` for run identity/
    trades, once here for the hash -- leaving a swap window: a file
    replaced on disk between the two reads would stamp a hash from
    DIFFERENT content than the identity/trades actually analysed. Callers
    that never went through `load_run` (none today) get `None`, same
    fail-soft contract as before.

    Fail-soft to `None`, mirroring `run_backtest_nautilus.py::_sha256_file`
    / `run_wfo_nautilus.py::_sha256_file`'s fail-soft-to-`None` contract --
    a missing/unreadable/pre-Phase-4 source is not a reason to abort an
    otherwise-completed robustness analysis. The downstream gate
    (`SensitivityGate.evaluate`, `backend_nautilus/campaign/gates/
    analysis_gates.py`) already refuses a `None`/absent hash via
    `assert_content_bound` -- that refusal is the INTENDED fail-closed
    behavior for an unbound artifact, not something this CLI works around.
    """
    if not isinstance(metrics, dict):
        return None
    value = metrics.get("strategy_yaml_sha256")
    return value if isinstance(value, str) else None


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments. Accepts optional argv for test injection."""
    parser = argparse.ArgumentParser(
        description="RTB-Flow v1.0 — Familia A Robustness Analysis (offline post-processing)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/run_robustness.py --input results/nautilus_.../ --n-trials 25
  python scripts/run_robustness.py --input results/nautilus_.../ --n-trials 25 \\
      --seed 7 --n-resamples 5000 --n-permutations 5000 --verbose
        """,
    )
    parser.add_argument(
        "--input",
        required=True,
        help="Path to a results/nautilus_*/ dir containing trades.json/metrics.json/equity.json.",
    )
    parser.add_argument(
        "--n-trials",
        type=int,
        default=None,
        help=(
            "Declared count of trials/configs tested (DSR deflation input). "
            "CONDITIONALLY REQUIRED: needed only when 'dsr' is in --analyses "
            "(the default selection includes it). No silent default — that "
            "dishonestly inflates DSR. When DSR runs it must be >= 2 (n_trials<2 "
            "saturates DSR to a degenerate value, see stats/dsr.py's guard). "
            "Ignored entirely when DSR is not selected."
        ),
    )
    parser.add_argument(
        "--analyses",
        default=None,
        help=(
            "Comma-separated subset of {bootstrap,montecarlo,dsr,pbo,whatif} to run "
            "(e.g. --analyses bootstrap,montecarlo). Default: all five. An empty "
            "selection or an unknown name is rejected with exit code 1."
        ),
    )
    parser.add_argument(
        "--seed", type=int, default=42,
        help=(
            "Seed for SeedSequence(seed).spawn(...) — each stochastic analysis "
            "(bootstrap, montecarlo) draws from its own independent RNG stream "
            "derived from this seed, not a single shared generator. Default: 42."
        ),
    )
    parser.add_argument(
        "--n-resamples", type=int, default=10_000,
        help="Bootstrap resample draws. Default: 10000.",
    )
    parser.add_argument(
        "--n-permutations", type=int, default=10_000,
        help="Monte Carlo trade-order permutations. Default: 10000.",
    )
    parser.add_argument("--mc-sims", type=int, default=1000, help="Stress path count (default 1000).")
    parser.add_argument("--mc-cost-per-trade", type=float, default=0.0, help="Extra quote-currency cost per trade.")
    parser.add_argument("--mc-slippage-max", type=float, default=0.0, help="Maximum uniform extra slippage per trade.")
    parser.add_argument("--mc-dropout-p", type=float, default=0.1, help="Trade dropout probability (default 0.1).")
    parser.add_argument("--mc-ruin-floor", type=float, default=0.5, help="Ruin equity floor as fraction of capital.")
    parser.add_argument("--trial-definition", default="caller-supplied", help="Provenance of DSR trial count.")
    parser.add_argument(
        "--capital", type=float, default=None,
        help="Override initial_capital if metrics.json lacks 'capital'. Default: None.",
    )
    parser.add_argument(
        "--output", default=None,
        help="Output JSON path. Default: <input>/robustness.json.",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Enable DEBUG logging.",
    )
    parser.add_argument(
        "--yes", "-y", action="store_true",
        help="No-op accepted for argv-contract parity with run_wfo_nautilus.py / "
             "run_scenarios_nautilus.py / run_backtest_nautilus.py (all three use it "
             "to skip an interactive confirmation prompt, or -- for "
             "run_backtest_nautilus.py -- accept it purely for parity, since that CLI "
             "has no prompt either). This CLI has no interactive prompt of its own, so "
             "the flag is parsed and otherwise ignored -- it exists so "
             "JobManager.spawn() (backend_nautilus/api/_subprocess_job.py), which "
             "unconditionally appends '--yes' to every spawned command, does not fail "
             "argparse (campaign-governance-layer Phase 8: SENSITIVITY_PASSED gained a "
             "real spawn path via backend_nautilus/campaign/driver.py).",
    )
    return parser.parse_args(argv)


def _print_summary(report) -> None:
    # Every stat block may be None (its analysis was not selected). Each line
    # guards its block and prints an explicit "not selected" marker instead of
    # dereferencing None (which would raise AttributeError).
    overfit = report.overfit_stats
    montecarlo = report.montecarlo
    whatif = report.whatif
    # ASCII-only output: Windows console default codepage (cp1252) cannot
    # encode box-drawing unicode chars and would crash the CLI on print().
    print("-- Familia A Robustness Summary " + "-" * 40)
    print(f"  strategy:          {report.run.strategy}")
    print(f"  analyses_run:      {', '.join(report.analyses_run)}")
    # A1 (judgment-day round 2): RunIdentity already carries exit_model/
    # execution_mode/validation_status, but they were never surfaced to a
    # human — disclose which fill model produced these trades.
    exit_model_str = report.run.exit_model or "N/A (pre-exit_model artifact)"
    print(f"  exit_model:        {exit_model_str}")
    print(f"  execution_mode:    {report.run.execution_mode}")
    print(f"  validation_status: {report.run.validation_status}")
    print(f"  n_trades:          {report.run.n_trades}")
    print(f"  observed_sharpe:   {report.run.observed_sharpe:.4f}")
    print(f"  observed_pnl_net:  {report.run.observed_pnl_net:.2f}")

    if overfit is not None and overfit.n_trials is not None:
        dsr_str = f"{overfit.dsr:.4f}" if overfit.dsr is not None else "N/A (insufficient_data)"
        print(f"  DSR (n_trials={overfit.n_trials}): {dsr_str}")
    else:
        print("  DSR:               not selected")

    if montecarlo is not None:
        print(f"  MC p_value:        {montecarlo.p_value:.4f}")
    else:
        print("  MC p_value:        not selected")

    if overfit is not None and overfit.pbo_status != "not_selected":
        pbo_str = overfit.pbo if overfit.pbo is not None else "N/A"
        print(f"  PBO:               {pbo_str} ({overfit.pbo_status})")
    else:
        print("  PBO:               not selected")

    if whatif is not None:
        worst_whatif_delta = min(
            whatif.ex_worst_trade_pnl - whatif.baseline_pnl_net,
            whatif.ex_best_trade_pnl - whatif.baseline_pnl_net,
            whatif.ex_top3_winners_pnl - whatif.baseline_pnl_net,
            whatif.high_fee_pnl - whatif.baseline_pnl_net,
            whatif.missed_signal_pnl - whatif.baseline_pnl_net,
        )
        print(f"  worst what-if delta: {worst_whatif_delta:.2f}")
    else:
        print("  worst what-if delta: not selected")
    print("-" * 72)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    # Parse --analyses into a selection list (None = all five). The runner is
    # the authoritative validator for empty/unknown names (RobustnessInputError,
    # caught below); here we only split the string.
    selected = None
    if args.analyses is not None:
        selected = [name.strip() for name in args.analyses.split(",") if name.strip()]

    dsr_selected = selected is None or "dsr" in selected

    # n_trials is CONDITIONALLY required: only when DSR runs. Reject a missing
    # or <2 value at the boundary (n_trials<2 saturates DSR to a degenerate
    # value/None — see stats/dsr.py's honest floor) instead of launching a
    # meaningless run. When DSR is not selected, n_trials is ignored entirely.
    if dsr_selected:
        if args.n_trials is None:
            print(
                "ERROR: --n-trials is required when 'dsr' is selected (the default "
                "selection includes it) — omitting it dishonestly inflates the "
                "Deflated Sharpe Ratio (see stats/dsr.py).",
                file=sys.stderr,
            )
            return 1
        if args.n_trials < 2:
            print(
                f"ERROR: --n-trials must be >= 2 (got {args.n_trials}) — n_trials<2 "
                "makes the Deflated Sharpe Ratio degenerate/undefined (see stats/dsr.py).",
                file=sys.stderr,
            )
            return 1

    # GROUP E2 (judgment-day round 3) — n_resamples/n_permutations < 1 used
    # to reach `np.percentile` on an empty distribution downstream
    # (IndexError), not a clear CLI rejection at the boundary.
    if args.n_resamples < 1:
        print(
            f"ERROR: --n-resamples must be >= 1 (got {args.n_resamples}).",
            file=sys.stderr,
        )
        return 1
    if args.n_permutations < 1:
        print(
            f"ERROR: --n-permutations must be >= 1 (got {args.n_permutations}).",
            file=sys.stderr,
        )
        return 1

    try:
        inputs = load_run(args.input, capital_override=args.capital)
    except RobustnessInputError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    # Parity with run_wfo_nautilus.py / run_scenarios_nautilus.py (FIX 7): a
    # non-domain crash (OSError, PermissionError, ...) should surface its
    # traceback for the operator and exit non-zero, not escape main() as an
    # unclassified interpreter traceback.
    try:
        report = runner.run(
            inputs=inputs,
            seed=args.seed,
            n_trials=args.n_trials,
            n_resamples=args.n_resamples,
            n_permutations=args.n_permutations,
            analyses=selected,
            mc_sims=args.mc_sims,
            mc_cost_per_trade=args.mc_cost_per_trade,
            mc_slippage_max=args.mc_slippage_max,
            mc_dropout_p=args.mc_dropout_p,
            mc_ruin_floor=args.mc_ruin_floor,
            trial_definition=args.trial_definition,
        )

        output_path = args.output or os.path.join(args.input, "robustness.json")
        report_dict = dataclasses.asdict(report)
        # Gap-fix (campaign-governance-layer, Phase 7 follow-up): content-bind
        # hash for `SensitivityGate` (backend_nautilus/campaign/gates/
        # analysis_gates.py), same field name/mechanism `wfo.json`/
        # `scenarios.json` already use (design.md D-5) -- top-level here (not
        # nested under a sub-block), matching exactly what
        # `SensitivityGate.evaluate` already reads via
        # `payload.get("strategy_yaml_sha256")`. This PROPAGATES the hash the
        # source backtest already stamped into `metrics.json` (see
        # `_strategy_yaml_sha256_from_metrics` docstring above) rather than
        # re-hashing a YAML directly -- this CLI has no `--strategy`/
        # `--strategies-dir` to hash from, only `--input`. Additive envelope
        # key only, NOT a `RobustnessReport` dataclass field
        # (`analysis/contracts.py` untouched, no `schema_version` bump) -- no
        # stat/verdict math reads or depends on this field. `None`
        # (metrics.json missing/unreadable/lacking the field -- an artifact
        # predating Phase 4) keeps old artifacts, and any consumer that never
        # reads this field, parsing unchanged.
        report_dict["strategy_yaml_sha256"] = _strategy_yaml_sha256_from_metrics(inputs.metrics)
        report_dict["config"] = {"mc_sims": args.mc_sims, "mc_cost_per_trade": args.mc_cost_per_trade,
                                 "mc_slippage_max": args.mc_slippage_max, "mc_dropout_p": args.mc_dropout_p,
                                 "mc_ruin_floor": args.mc_ruin_floor}
        with open(output_path, "w", encoding="utf-8") as fh:
            json.dump(report_dict, fh, indent=2, sort_keys=True, default=str)

        logger.info("robustness.json written to %s", output_path)
        _print_summary(report)
        return 0
    except RobustnessInputError as exc:
        # Empty/unknown --analyses selection (or DSR-without-n_trials, if it
        # slipped past the CLI guard): an actionable domain error, not a crash.
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 — surface any infra failure cleanly
        traceback.print_exc(file=sys.stderr)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
