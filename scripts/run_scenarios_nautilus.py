#!/usr/bin/env python3
"""CLI for RTB-Flow Paso 6 Fase C — Stress Scenarios (fee-shock x2 + slippage x5).

Reruns a `VALIDATED` finalist strategy's baseline replay plus N adverse
scenarios (each a fee/slippage multiplier applied to the SAME window), all
as fresh native `nautilus_trade_fill` Replay Nautilus runs (never Cribado
cache), and reports a `ROBUST`/`CAUTION`/`REJECT`/`INCONCLUSIVE` promotion
verdict per `docs/STRATEGY_PROMOTION_WORKFLOW.md` Step 2c.

Mirrors the argparse/CLI style of `scripts/run_wfo_nautilus.py` and
`scripts/latency_stress_sweep.py`. Pure orchestration — reuses
`backend_nautilus/analysis/scenarios/runner.py`, which itself reuses
`wfo/fold_runner.run_segment` verbatim (never re-implements the argv/
read-back guards).

NOTE: Must be run with the .venv-nautilus Python:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        scripts/run_scenarios_nautilus.py ...

Usage:
    python scripts/run_scenarios_nautilus.py \\
        --strategy momentum_long --from 2026-03-01 --to 2026-03-15 --dry-run

    python scripts/run_scenarios_nautilus.py \\
        --strategy momentum_long --from 2026-03-01 --to 2026-03-15 --yes
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import importlib.util
import json
import logging
import os
import sys
import traceback
from datetime import date, datetime, timezone

# -- Path setup ---------------------------------------------------------------
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend_nautilus.analysis.scenarios.contracts import (  # noqa: E402
    ScenarioError,
    ScenarioRunIdentity,
    ScenarioSpec,
)
from backend_nautilus.analysis.scenarios.report import (  # noqa: E402
    DEFAULT_SCENARIO_SPECS,
    FEE_SHOCK_MULTIPLIER,
    SLIPPAGE_MULTIPLIER,
    build_report,
)
from backend_nautilus.analysis.scenarios.runner import run_all_scenarios, _scenario_dir_name  # noqa: E402

logger = logging.getLogger("run_scenarios_nautilus")

_EXIT_CODES = {
    "ROBUST": 0,
    "REJECT": 1,
    "INCONCLUSIVE": 3,
    "CAUTION": 4,
}

# Distinct from REJECT=1: a `ScenarioError` abort (subprocess failure,
# timeout, stale-artifact/read-back guard, non-VALIDATED cell) is a
# fidelity-guard failure, not a legitimate REJECT verdict — see
# docs/STRATEGY_PROMOTION_WORKFLOW.md Step 2c exit-code table.
_EXIT_CODE_ABORT = 5


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="RTB-Flow v1.0 -- Paso 6 Fase C stress scenarios (fee-shock x2 + slippage x5)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/run_scenarios_nautilus.py --strategy momentum_long \\
      --from 2026-03-01 --to 2026-03-15 --dry-run

  python scripts/run_scenarios_nautilus.py --strategy momentum_long \\
      --from 2026-03-01 --to 2026-03-15 --yes
        """,
    )
    parser.add_argument("--strategy", required=True, help="Strategy YAML name (no extension).")
    parser.add_argument("--from", dest="date_from", required=True, help="Window start, YYYY-MM-DD inclusive.")
    parser.add_argument("--to", dest="date_to", required=True, help="Window end, YYYY-MM-DD inclusive.")
    parser.add_argument("--capital", type=float, default=500.0, help="Initial capital in USDT. Default: 500.")
    parser.add_argument("--leverage", type=int, default=5, help="Leverage. Default: 5.")
    parser.add_argument("--slippage-pct", type=float, default=0.01, help="Baseline slippage percentage. Default: 0.01.")
    parser.add_argument("--fees-pct", type=float, default=0.055, help="Baseline taker fee percentage. Default: 0.055.")
    parser.add_argument(
        "--fee-multiplier", type=float, default=FEE_SHOCK_MULTIPLIER,
        help=f"Fee-shock multiplier. Default: {FEE_SHOCK_MULTIPLIER}.",
    )
    parser.add_argument(
        "--slippage-multiplier", type=float, default=SLIPPAGE_MULTIPLIER,
        help=f"Slippage multiplier. Default: {SLIPPAGE_MULTIPLIER}.",
    )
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
        help="Fixed per-replay startup overhead added to the timeout and wall-time estimate. Default: 600.0 (10 min).",
    )
    parser.add_argument(
        "--timeout-safety",
        type=float,
        default=3.0,
        help="Safety multiplier applied to the per-day term of the per-replay subprocess timeout. Default: 3.0.",
    )
    parser.add_argument("--output", default=None, help="Output scenarios.json path. Default: results/scenarios_<run_id>/scenarios.json.")
    parser.add_argument("--work-root", default=None, help="Replay work directory (default: results/scenarios_<run_id>/).")
    parser.add_argument("--dry-run", action="store_true", help="Print plan + estimate, launch nothing, exit 0.")
    parser.add_argument("--yes", "-y", action="store_true", help="Skip the interactive confirmation gate.")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable DEBUG logging.")
    args = parser.parse_args(argv)

    # Input validation (Fase 6C fix): reject nonsensical multipliers and
    # malformed/inverted date windows with an argparse error (exit code 2,
    # same contract as missing required args) instead of letting a
    # negative/zero multiplier silently produce a negative fee/slippage
    # into the replay, or an uncaught ValueError from a malformed date.
    if args.fee_multiplier <= 0:
        parser.error(f"--fee-multiplier must be > 0, got {args.fee_multiplier}")
    if args.slippage_multiplier <= 0:
        parser.error(f"--slippage-multiplier must be > 0, got {args.slippage_multiplier}")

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
    fee_multiplier: float,
    slippage_multiplier: float,
    *,
    capital: float,
    leverage: int,
    fees_pct: float,
    slippage_pct: float,
    symbol: str,
    data_dir: str,
    strategies_dir: str,
) -> str:
    """G6 (judgment-day round 1): the multiplier-aware suffix already
    differentiates the main stress axis, but two runs with the SAME
    strategy/dates/multipliers and DIFFERENT baseline
    capital/leverage/fees_pct/slippage_pct still collided on
    `results/scenarios_<id>/`, silently overwriting the prior run's
    `scenarios.json` audit report. Fold those into a short stable hash too.

    Round-3 fix (FIX C, judgment-day): `symbol`/`data_dir`/`strategies_dir`
    were NOT part of the hash — two runs differing only in `--symbol` (or
    pointing at different YAML content under the same strategy name via a
    different `--strategies-dir`, or a different `--data-dir`) collided on
    the same `run_id`, so G5's pre-clean would destroy the first run's
    output before the second replay. Fold all three into the hash too
    (mirrors the WFO run-id, which already treats `symbol` as material).
    """
    safe_strategy = strategy.replace(os.sep, "_").replace("/", "_")
    config_key = "|".join(
        str(v) for v in (capital, leverage, fees_pct, slippage_pct, symbol, data_dir, strategies_dir)
    )
    config_hash = hashlib.sha256(config_key.encode("utf-8")).hexdigest()[:8]
    return (
        f"{safe_strategy}_{date_from}_{date_to}_fee_x{fee_multiplier:g}_"
        f"slip_x{slippage_multiplier:g}_{config_hash}"
    )


def _build_specs(fee_multiplier: float, slippage_multiplier: float) -> list[ScenarioSpec]:
    if fee_multiplier == FEE_SHOCK_MULTIPLIER and slippage_multiplier == SLIPPAGE_MULTIPLIER:
        return list(DEFAULT_SCENARIO_SPECS)
    # C1 (judgment-day round 2): the scenario `name` must be derived from
    # the ACTUAL multiplier in effect, never a hardcoded "5x"/"fee_shock"
    # literal — otherwise `--slippage-multiplier 10` still displays a
    # human-facing name that lies about the real stress applied (the dir
    # name was already correct; only the label was stale).
    return [
        ScenarioSpec(
            name=f"fee_x{fee_multiplier:g}", fees_multiplier=fee_multiplier, slippage_multiplier=1.0
        ),
        ScenarioSpec(
            name=f"slippage_x{slippage_multiplier:g}", fees_multiplier=1.0, slippage_multiplier=slippage_multiplier
        ),
    ]


def _print_plan(
    strategy: str,
    date_from: str,
    date_to: str,
    specs: list[ScenarioSpec],
    seconds_per_day: float,
    fixed_overhead_s: float,
) -> float:
    days = (date.fromisoformat(date_to) - date.fromisoformat(date_from)).days + 1
    n_replays = len(specs) + 1  # baseline + N scenarios
    est_wall_s = n_replays * (fixed_overhead_s + days * seconds_per_day)
    print("-- Stress Scenarios plan " + "-" * 47)
    print(f"  strategy:  {strategy}")
    print(f"  window:    {date_from} -> {date_to} ({days}d)")
    print(f"  scenarios: baseline + {', '.join(s.name for s in specs)}")
    for spec in specs:
        print(f"    {spec.name}: fees x{spec.fees_multiplier}  slippage x{spec.slippage_multiplier}")
    print(f"  replays:   {n_replays}  fixed_overhead_s/replay: {fixed_overhead_s:.0f}  "
          f"est. wall time: ~{est_wall_s / 3600.0:.1f}h")
    print("-" * 72)
    return est_wall_s


def _print_summary(report) -> None:
    print("-- Stress Scenarios Summary " + "-" * 44)
    print(f"  strategy:      {report.run.strategy}")
    print(f"  window:        {report.run.date_from} -> {report.run.date_to}")
    # A1 (judgment-day round 2): disclose the fill model/execution mode that
    # produced the baseline (ScenarioReport.baseline_metrics already echoes
    # exit_model/execution_mode, populated on every path per A3).
    if report.baseline_metrics is not None:
        exit_model_str = report.baseline_metrics.exit_model or "N/A (pre-exit_model artifact)"
        print(f"  exit_model:    {exit_model_str}")
        print(f"  execution_mode: {report.baseline_metrics.execution_mode}")
        # GROUP A (judgment-day round 3): validation_status was already
        # read back from metrics.json into SegmentMetrics but never
        # surfaced here.
        print(f"  validation_status: {report.baseline_metrics.validation_status}")
    if report.inconclusive:
        print("  promotion_gate: INCONCLUSIVE (no positive baseline edge to stress)")
    else:
        for scenario in report.scenarios:
            print(
                f"  {scenario.name}: baseline_pnl={scenario.baseline_metrics.total_pnl:.2f} "
                f"stressed_pnl={scenario.stressed_metrics.total_pnl:.2f} "
                f"retention={scenario.retention_pct:.2%} "
                f"sign_flipped={scenario.sign_flipped} passed={scenario.passed}"
            )
        print(f"  passed_count:  {report.passed_count}")
        print(f"  failed_count:  {report.failed_count}")
        print(f"  promotion_gate: {report.promotion_gate}")
    print("-" * 72)


def _write_summary_md(report, path: str) -> None:
    exit_model_str = "N/A (pre-exit_model artifact)"
    validation_status_str = "N/A"
    if report.baseline_metrics is not None:
        exit_model_str = report.baseline_metrics.exit_model or exit_model_str
        # judgment-day round 3 re-judge (FIX 9): a pre-read-back artifact can
        # leave `validation_status` as `None` — without the fallback this
        # rendered the literal string "None" in the markdown summary instead
        # of the "N/A" used elsewhere for missing metadata.
        validation_status_str = report.baseline_metrics.validation_status or "N/A"
    lines = [
        f"# Stress Scenarios — {report.run.strategy}",
        "",
        f"- Window: {report.run.date_from} -> {report.run.date_to}",
        "- Execution: nautilus_trade_fill (fresh replay, no cache)",
        # A1 (judgment-day round 2): disclose the exit model that produced
        # the baseline (never surfaced before this fix).
        f"- Exit model: {exit_model_str}",
        # GROUP A (judgment-day round 3): disclose validation_status too.
        f"- validation_status: {validation_status_str}",
        "",
        "## Scenarios",
        "",
    ]
    if report.inconclusive:
        lines.append("INCONCLUSIVE — baseline has 0 trades or non-positive total_pnl.")
    else:
        lines.append("| scenario | baseline pnl | stressed pnl | retention | sign flip | passed |")
        lines.append("|---|---|---|---|---|---|")
        for scenario in report.scenarios:
            lines.append(
                f"| {scenario.name} | {scenario.baseline_metrics.total_pnl:.2f} | "
                f"{scenario.stressed_metrics.total_pnl:.2f} | {scenario.retention_pct:.2%} | "
                f"{'YES' if scenario.sign_flipped else 'no'} | "
                f"{'yes' if scenario.passed else 'NO'} |"
            )
        lines += ["", f"**Promotion gate: {report.promotion_gate}**"]
    lines.append("")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def _nautilus_trader_importable() -> bool:
    try:
        return importlib.util.find_spec("nautilus_trader") is not None
    except (ImportError, ValueError):
        return False


# ── Gate 6C: receipt meta stamp (CLI layer only — contracts.py/report.py untouched) ──


def _resolve_strategy_yaml_path(strategies_dir: str, name: str) -> str | None:
    """Return the path to `name`'s YAML under `strategies_dir` (.yaml or .yml),
    or `None` if neither exists. CLI-layer helper only -- mirrors
    `run_live_nautilus.py::_find_strategy_file` without its sys.exit side
    effect (by the time this runs, `run_all_scenarios` already resolved and
    used the same file; a `None` here just means the receipt meta block will
    be stamped without a content-bind hash rather than aborting a completed
    run)."""
    for ext in (".yaml", ".yml"):
        candidate = os.path.join(strategies_dir, f"{name}{ext}")
        if os.path.isfile(candidate):
            return candidate
    return None


def _sha256_file(path: str) -> str | None:
    """Return the hex sha256 digest of `path`'s bytes, or `None` if unreadable."""
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def _build_receipt_meta(args: argparse.Namespace) -> dict:
    """Gate 6C: CLI-layer `meta` block stamped into `scenarios.json`, exact
    mirror of the `meta` block `latency_stress_sweep.py` writes for the M1
    latency-receipt gate. Content-binds this receipt to the strategy name and
    the CURRENT strategy YAML's sha256 (edited-after-run detection), and
    records a UTC `generated_at` timestamp used for receipt-age/expiry
    purposes by `run_live_nautilus.py::_check_robustness_receipt`. This is
    write-time metadata only -- no report math, no dataclass schema change
    (contracts.py/report.py untouched)."""
    yaml_path = _resolve_strategy_yaml_path(args.strategies_dir, args.strategy)
    yaml_sha256 = _sha256_file(yaml_path) if yaml_path else None
    return {
        "strategy": args.strategy,
        "strategy_yaml_sha256": yaml_sha256,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    try:
        return _run(args)
    except ScenarioError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return _EXIT_CODE_ABORT
    except Exception as exc:  # noqa: BLE001 — GROUP D (judgment-day round 3):
        # any non-domain exception (FileExistsError, OSError,
        # PermissionError, ...) must still map to the abort exit code, not
        # an unhandled traceback with exit 1 (== REJECT conflation).
        # ScenarioError is caught above first so its message/exit code are
        # unchanged.
        # judgment-day round 3 re-judge (FIX 7): print the full traceback
        # too — an operator needs the stack, not just `str(exc)`, to debug
        # a non-domain crash.
        traceback.print_exc(file=sys.stderr)
        print(f"ERROR: {exc}", file=sys.stderr)
        return _EXIT_CODE_ABORT


def _run(args: argparse.Namespace) -> int:
    if not os.path.isdir(args.strategies_dir):
        print(f"ERROR: --strategies-dir is not a directory: {args.strategies_dir}", file=sys.stderr)
        return _EXIT_CODE_ABORT
    specs = _build_specs(args.fee_multiplier, args.slippage_multiplier)

    est_wall_s = _print_plan(
        args.strategy, args.date_from, args.date_to, specs, args.seconds_per_day, args.fixed_overhead_s
    )

    if args.dry_run:
        return 0

    if not _nautilus_trader_importable():
        print(
            "ERROR: 'nautilus_trader' is not importable by this interpreter. "
            "Run this script with the .venv-nautilus interpreter, e.g.:\n"
            "  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe "
            "scripts/run_scenarios_nautilus.py ...",
            file=sys.stderr,
        )
        # B1 (judgment-day round 2): distinct from REJECT=1 — a missing
        # nautilus_trader is an environment/fidelity failure, never a
        # legitimate REJECT promotion_gate (no replay ever ran).
        return _EXIT_CODE_ABORT

    n_replays = len(specs) + 1
    if not args.yes:
        prompt = f"Launch {n_replays} replays (~{est_wall_s / 3600.0:.1f}h)? [y/N] "
        try:
            answer = input(prompt)
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Aborted.", file=sys.stderr)
            # Round-2 fix (FIX 5, judgment-day): a declined/EOF confirmation
            # prompt used to return the SAME code (1) as a legitimate FAIL
            # promotion_gate — automation reading the exit code could not
            # tell "user said no" apart from "strategy failed". Reuse the
            # abort code so it's distinguishable from both PASS/WARNING/FAIL.
            return _EXIT_CODE_ABORT

    run_id = _run_id(
        args.strategy,
        args.date_from,
        args.date_to,
        args.fee_multiplier,
        args.slippage_multiplier,
        capital=args.capital,
        leverage=args.leverage,
        fees_pct=args.fees_pct,
        slippage_pct=args.slippage_pct,
        symbol=args.symbol,
        data_dir=args.data_dir,
        strategies_dir=args.strategies_dir,
    )
    out_root = args.work_root or os.path.join(PROJECT_ROOT, "results", f"scenarios_{run_id}")
    if args.work_root:
        marker = os.path.join(out_root, '.scenarios-work-root')
        if os.path.exists(out_root) and os.listdir(out_root) and not os.path.isfile(marker):
            raise ScenarioError('refusing non-empty unowned --work-root')
        os.makedirs(out_root, exist_ok=True)
        with open(marker, 'a', encoding='utf-8'):
            pass
    else:
        os.makedirs(out_root, exist_ok=True)
    if args.output:
        # Create the custom --output parent before the (hours-long) replays so
        # a missing directory cannot discard a finished run at write time.
        os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)

    identity = ScenarioRunIdentity(
        strategy=args.strategy,
        date_from=args.date_from,
        date_to=args.date_to,
        capital=args.capital,
        leverage=args.leverage,
        baseline_fees_pct=args.fees_pct,
        baseline_slippage_pct=args.slippage_pct,
    )

    initial_meta = _build_receipt_meta(args)
    try:
        baseline_metrics, scenario_results_raw = run_all_scenarios(
            identity,
            specs,
            out_root,
            symbol=args.symbol,
            data_dir=args.data_dir,
            strategies_dir=args.strategies_dir,
            seconds_per_day=args.seconds_per_day,
            timeout_safety=args.timeout_safety,
            fixed_overhead_s=args.fixed_overhead_s,
        )
    except ScenarioError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return _EXIT_CODE_ABORT

    if _build_receipt_meta(args)["strategy_yaml_sha256"] != initial_meta["strategy_yaml_sha256"]:
        print("ERROR: strategy YAML changed during scenarios; receipt not written.", file=sys.stderr)
        return _EXIT_CODE_ABORT
    expected = initial_meta['strategy_yaml_sha256']
    if args.strategies_dir and not expected:
        raise ScenarioError('staged strategy YAML unavailable')
    if expected:
        # Only completed cells exist: a non-positive baseline skips all stresses.
        for directory in ['baseline'] + [_scenario_dir_name(spec) for spec, _ in scenario_results_raw]:
            with open(os.path.join(out_root, directory, 'metrics.json'), encoding='utf-8') as fh:
                metrics = json.load(fh)
            if metrics.get('strategy_yaml_sha256') != expected:
                raise ScenarioError('replay strategy digest mismatch')
    report = build_report(identity, baseline_metrics, scenario_results_raw)

    output_path = args.output or os.path.join(out_root, "scenarios.json")
    from backend_nautilus.analysis.wfo.contracts import segment_receipt_dict
    report_dict = dataclasses.asdict(report, dict_factory=segment_receipt_dict)
    # Gate 6C: stamp a CLI-layer meta block (strategy, content-bind hash,
    # generated_at) -- see docs/ROBUSTNESS_PROMOTION_GATE_6C_DESIGN.md decision
    # #2. Additive envelope key, NOT a ScenarioReport dataclass field --
    # contracts.py/report.py are untouched, no SCHEMA_VERSION bump.
    report_dict["meta"] = initial_meta
    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(report_dict, fh, indent=2, sort_keys=True, default=str)

    summary_md_path = os.path.join(os.path.dirname(output_path) or ".", "SUMMARY.md")
    _write_summary_md(report, summary_md_path)

    logger.info("scenarios.json written to %s", output_path)
    _print_summary(report)

    return _EXIT_CODES.get(report.promotion_gate, 1)


if __name__ == "__main__":
    sys.exit(main())
