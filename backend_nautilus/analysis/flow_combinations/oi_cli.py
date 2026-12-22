"""Companion CLI for the research-only OI-conditioning extension."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import date, datetime, timezone
import math
import os
from pathlib import Path
import sys
from typing import Any, Callable, Sequence

from backend_nautilus.analysis.edge_scan.safety import (
    InsufficientMemory,
    MemoryGuard,
    lower_priority,
)
from backend_nautilus.analysis.edge_scan.source import (
    CacheCoverageError,
    CacheDayLoadError,
    stream_compact_bars,
)
from backend_nautilus.analysis.flow_combinations.cli import _validate_config
from backend_nautilus.analysis.flow_combinations.engine import (
    MissingRequiredKeysError,
    ScreenConfig,
    run_screen,
)
from backend_nautilus.analysis.flow_combinations.klines import load_klines_window
from backend_nautilus.analysis.flow_combinations.oi_conditioning import (
    DEFAULT_PRIOR_PADDING_MINUTES,
    OiConditioner,
    load_oi_window,
    write_oi_outputs,
)
from backend_nautilus.backtest.cache import CACHE_DIR_DEFAULT


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flow_oi_conditioning.py",
        description=(
            "Research-only OI-conditioning extension over the frozen flow-combination "
            "screen: splits the admitted price+flow cohort by strictly-prior raw OI "
            "change using existing Nautilus Cribado 5m observations, exact 1m klines "
            "and read-only external OI Parquet. Never builds/modifies the cache or "
            "feeds the Signal Engine/bots."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--design-from", required=True, help="Design window start UTC date (YYYY-MM-DD, inclusive).")
    parser.add_argument("--design-to", required=True, help="Design window end UTC date (YYYY-MM-DD, inclusive).")
    parser.add_argument("--holdout-from", required=True, help="Holdout window start UTC date (YYYY-MM-DD, inclusive).")
    parser.add_argument("--holdout-to", required=True, help="Holdout window end UTC date (YYYY-MM-DD, inclusive).")
    parser.add_argument("--cache-dir", default=str(CACHE_DIR_DEFAULT), help="Nautilus Cribado cache directory (read-only).")
    parser.add_argument("--data-dir", default="data", help="Primary read-only data root containing <symbol>/klines_1m/ and <symbol>/oi_history/.")
    parser.add_argument(
        "--extra-klines-dir",
        default=None,
        help="Optional external existing directory of daily 1m parquet files; fills missing primary minutes only (invalid/non-directory fails closed).",
    )
    parser.add_argument("--symbol", default="btcusdt", help="Symbol (lowercase cache/data convention).")
    parser.add_argument("--cost-bps", type=float, default=13.0, help="Fixed diagnostic cost reference in bps (never simulated PnL).")
    parser.add_argument("--bootstrap-resamples", type=int, default=1000, help="Deterministic day-block bootstrap draws.")
    parser.add_argument("--seed", type=int, default=12345, help="Day-block bootstrap seed.")
    parser.add_argument("--out", default=None, help="Output directory (default: results/flow_oi_conditioning/<UTC timestamp>).")
    parser.add_argument(
        "--native-engine",
        default=None,
        help="Comma-separated RTB_NATIVE_ENGINE slot list for cache identity resolution; omit to honor existing env.",
    )
    parser.add_argument("--low-priority", action="store_true", help="Run at below-normal CPU priority where supported.")
    parser.add_argument("--min-free-ram-gb", type=float, default=15, help="Abort with exit 3 below this available RAM floor (GiB).")
    parser.add_argument("--max-rss-gb", type=float, default=5, help="Abort with exit 3 above this process RSS ceiling (GiB).")
    return parser


def cli_main(
    argv: Sequence[str] | None = None,
    *,
    context_resolver: Callable[[], Any] | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not math.isfinite(args.min_free_ram_gb) or args.min_free_ram_gb < 0:
        print("flow_oi_conditioning: error: --min-free-ram-gb must be finite and nonnegative", file=sys.stderr)
        return 2
    if not math.isfinite(args.max_rss_gb) or args.max_rss_gb <= 0:
        print("flow_oi_conditioning: error: --max-rss-gb must be finite and positive", file=sys.stderr)
        return 2
    try:
        config = ScreenConfig(
            design_from=args.design_from,
            design_to=args.design_to,
            holdout_from=args.holdout_from,
            holdout_to=args.holdout_to,
            symbol=args.symbol,
            cost_bps=float(args.cost_bps),
            bootstrap_resamples=int(args.bootstrap_resamples),
            seed=int(args.seed),
        )
        _validate_config(config)
    except ValueError as exc:
        print(f"flow_oi_conditioning: error: {exc}", file=sys.stderr)
        return 2
    if args.extra_klines_dir is not None:
        extra_path = Path(args.extra_klines_dir)
        if not extra_path.is_dir():
            print(
                "flow_oi_conditioning: error: --extra-klines-dir is not an existing directory: "
                f"{extra_path}",
                file=sys.stderr,
            )
            return 2
    if args.low_priority:
        lower_priority()
    try:
        with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
            return _cli_with_args(args, config, context_resolver, guard)
    except InsufficientMemory as exc:
        print(f"flow_oi_conditioning: {exc}", file=sys.stderr)
        return 3
    except MemoryError:
        print("flow_oi_conditioning: memory allocation failed; scan aborted", file=sys.stderr)
        return 3


def _cli_with_args(
    args: Any,
    config: ScreenConfig,
    context_resolver: Callable[[], Any] | None,
    guard: MemoryGuard,
) -> int:
    if args.native_engine is not None:
        os.environ["RTB_NATIVE_ENGINE"] = args.native_engine
    try:
        if context_resolver is not None:
            context = context_resolver()
        else:
            from backend_nautilus.backtest.cache import resolve_nautilus_cache_context

            context = resolve_nautilus_cache_context(symbol=args.symbol)
    except Exception as exc:
        print(f"flow_oi_conditioning: error resolving cache context: {exc}", file=sys.stderr)
        return 2
    cache_dir = Path(args.cache_dir)
    try:
        columns, design_cov, holdout_cov = stream_compact_bars(
            context,
            design_from=config.design_from,
            design_to=config.design_to,
            holdout_from=config.holdout_from,
            holdout_to=config.holdout_to,
            cache_dir=cache_dir,
            safety_check=guard.check,
        )
        guard.check()
        design_grid = load_klines_window(
            config.design_from,
            config.design_to,
            data_dir=args.data_dir,
            extra_klines_dir=args.extra_klines_dir,
            symbol=args.symbol,
            safety_check=guard.check,
        )
        guard.check()
        holdout_grid = load_klines_window(
            config.holdout_from,
            config.holdout_to,
            data_dir=args.data_dir,
            extra_klines_dir=args.extra_klines_dir,
            symbol=args.symbol,
            safety_check=guard.check,
        )
        guard.check()
        design_oi = load_oi_window(
            config.design_from,
            config.design_to,
            data_dir=args.data_dir,
            symbol=config.symbol,
            prior_padding_minutes=DEFAULT_PRIOR_PADDING_MINUTES,
            safety_check=guard.check,
        )
        guard.check()
        holdout_oi = load_oi_window(
            config.holdout_from,
            config.holdout_to,
            data_dir=args.data_dir,
            symbol=config.symbol,
            prior_padding_minutes=DEFAULT_PRIOR_PADDING_MINUTES,
            safety_check=guard.check,
        )
        guard.check()
        conditioner = OiConditioner({"design": design_oi, "holdout": holdout_oi})
        run_screen(
            columns,
            design_grid=design_grid,
            holdout_grid=holdout_grid,
            config=config,
            safety_check=guard.check,
            cohort_sink=conditioner,
        )
        guard.check()
        result = conditioner.result()
    except CacheDayLoadError as exc:
        print(f"flow_oi_conditioning: {exc}", file=sys.stderr)
        return 2
    except CacheCoverageError as exc:
        print(f"flow_oi_conditioning: {exc}", file=sys.stderr)
        return 2
    except MissingRequiredKeysError as exc:
        print(f"flow_oi_conditioning: error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"flow_oi_conditioning: error: {exc}", file=sys.stderr)
        return 2
    design_calendar_days = (
        date.fromisoformat(config.design_to) - date.fromisoformat(config.design_from)
    ).days + 1
    holdout_calendar_days = (
        date.fromisoformat(config.holdout_to) - date.fromisoformat(config.holdout_from)
    ).days + 1
    metadata = {
        "code_hash": context.code_hash,
        "native_engine": os.environ.get("RTB_NATIVE_ENGINE", ""),
        "symbol": config.symbol,
        "cache_dir": str(cache_dir),
        "data_dir": str(args.data_dir),
        "extra_klines_dir": args.extra_klines_dir or "",
        "design_from": config.design_from,
        "design_to": config.design_to,
        "holdout_from": config.holdout_from,
        "holdout_to": config.holdout_to,
        "design_calendar_days": design_calendar_days,
        "holdout_calendar_days": holdout_calendar_days,
        "old_benchmark_calendar_attainable_design": design_calendar_days >= 120,
        "old_benchmark_calendar_attainable_holdout": holdout_calendar_days >= 90,
        "design_covered_count": design_cov.covered_count,
        "design_total_count": design_cov.total_count,
        "holdout_covered_count": holdout_cov.covered_count,
        "holdout_total_count": holdout_cov.total_count,
        "cost_bps": config.cost_bps,
        "bootstrap_resamples": config.bootstrap_resamples,
        "seed": config.seed,
        "kline_coverage_design": asdict(design_grid.coverage),
        "kline_coverage_holdout": asdict(holdout_grid.coverage),
    }
    if args.out is not None:
        out_dir = Path(args.out)
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = Path("results") / "flow_oi_conditioning" / stamp
    try:
        guard.check()
        csv_path, md_path = write_oi_outputs(
            result, out_dir, metadata, safety_check=guard.check
        )
    except (OSError, ValueError) as exc:
        print(f"flow_oi_conditioning: error: {exc}", file=sys.stderr)
        return 2
    print(f"code_hash: {context.code_hash}")
    print(
        f"design_window: {config.design_from}..{config.design_to} "
        f"covered={design_cov.covered_count}/{design_cov.total_count} days"
    )
    print(
        f"holdout_window: {config.holdout_from}..{config.holdout_to} "
        f"covered={holdout_cov.covered_count}/{holdout_cov.total_count} days"
    )
    for label, cov in zip(("design", "holdout"), result.coverage):
        print(
            f"oi_coverage_{label}: files_present={cov.files_present} "
            f"files_missing={cov.files_missing} valid_slots={cov.valid_slots} "
            f"invalid_slots={cov.invalid_slots} missing_slots={cov.missing_slots}"
        )
    print(f"rows: {len(result.rows)}")
    print(f"csv: {csv_path}")
    print(f"summary: {md_path}")
    return 0
