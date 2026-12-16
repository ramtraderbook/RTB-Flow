"""CLI implementation for the edge-scan research tool."""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence
import math

from backend_nautilus.analysis.edge_scan.safety import MemoryGuard, InsufficientMemory, lower_priority

from backend_nautilus.analysis.edge_scan.models import ScanConfig
from backend_nautilus.analysis.edge_scan.report import write_outputs
from backend_nautilus.analysis.edge_scan.source import (
    CacheCoverageError,
    CacheDayLoadError,
    fill_missing_ohlc_from_klines_columns,
    stream_compact_bars,
)
from backend_nautilus.backtest.cache import CACHE_DIR_DEFAULT


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="edge_scan.py",
        description=(
            "Research-only edge scan: measure conditional forward returns of "
            "registry keys from the existing Nautilus Cribado 5m cache. "
            "Reads the cache read-only; never builds or modifies it and never "
            "feeds the Signal Engine or bots."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--design-from", required=True, help="Design window start date (UTC YYYY-MM-DD, inclusive).")
    parser.add_argument("--design-to", required=True, help="Design window end date (UTC YYYY-MM-DD, inclusive).")
    parser.add_argument("--holdout-from", required=True, help="Holdout window start date (UTC YYYY-MM-DD, inclusive).")
    parser.add_argument("--holdout-to", required=True, help="Holdout window end date (UTC YYYY-MM-DD, inclusive).")
    parser.add_argument(
        "--horizons",
        default="3,6,12",
        help="Comma-separated forward horizons in 5m bars (default 3,6,12 = 15m,30m,60m).",
    )
    parser.add_argument("--cost-bps", type=float, default=13.0, help="Round-trip cost subtracted from gross return, in bps.")
    parser.add_argument("--min-n", type=int, default=60, help="Minimum design N per condition x horizon x side (holdout survivor floor is min_n/2).")
    parser.add_argument("--out", default=None, help="Output directory (default: results/edge_scan/<UTC timestamp>). Writes conditions.csv and SUMMARY.md.")
    parser.add_argument(
        "--native-engine",
        default=None,
        help="Comma-separated RTB_NATIVE_ENGINE slot list (e.g. Lab's 27-slot Rust selection). Sets RTB_NATIVE_ENGINE before resolving code_hash; omit to honor the existing env.",
    )
    parser.add_argument("--cache-dir", default=str(CACHE_DIR_DEFAULT), help="Nautilus Cribado cache directory (read-only).")
    parser.add_argument("--data-dir", default="data", help="Data root for klines_1m fallback when snapshots lack OHLC.")
    parser.add_argument("--symbol", default="btcusdt", help="Symbol (lowercase cache/data convention).")
    parser.add_argument("--bh-q", type=float, default=0.05, help="Benjamini-Hochberg FDR level.")
    parser.add_argument("--bootstrap-resamples", type=int, default=2000, help="Day block-bootstrap resamples (fixed deterministic seed).")
    parser.add_argument("--seed", type=int, default=12345, help="Fixed seed for deterministic day block bootstrap.")
    parser.add_argument("--pairs-top-k", type=int, default=None, help="Evaluate pairs among the top K design singles per side, horizon and regime.")
    parser.add_argument("--triples-top-k", type=int, default=None, help="Evaluate triples among the top K design singles per side, horizon and regime.")
    parser.add_argument("--max-pairs", type=int, default=20000, help="Abort before pair evaluation if the selected pair count exceeds this limit.")
    parser.add_argument("--low-priority", action="store_true", help="Run at below-normal CPU priority where supported.")
    parser.add_argument("--min-free-ram-gb", type=float, default=15, help="Abort with exit 3 if available system RAM falls below this GiB threshold.")
    parser.add_argument("--max-rss-gb", type=float, default=5, help="Abort with exit 3 if this process's RSS exceeds this GiB limit.")
    parser.add_argument(
        "--regime",
        choices=("trend", "session"),
        default=None,
        help="Optional regime split: trend uses design terciles of trailing returns; session uses UTC close time (ASIA, EUROPE, US, LATE)." ,
    )
    parser.add_argument(
        "--regime-key",
        default=None,
        help="Alternative regime split: use this existing categorical/boolean registry key as the regime label (mutually exclusive with --regime).",
    )
    parser.add_argument(
        "--regime-lookback-days",
        type=float,
        default=3.0,
        help="Trailing lookback window in days for --regime trend (default 3).",
    )
    return parser


def _parse_horizons(raw: str) -> tuple[int, ...]:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        raise ValueError("horizons must be a comma-separated list of positive integers")
    vals = []
    for part in parts:
        try:
            v = int(part)
        except ValueError as exc:
            raise ValueError(f"invalid horizon: {part!r}") from exc
        if v <= 0:
            raise ValueError(f"horizon must be > 0, got {v}")
        vals.append(v)
    return tuple(sorted(set(vals)))


def cli_main(
    argv: Sequence[str] | None = None,
    *,
    context_resolver: Callable[[], Any] | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not math.isfinite(args.min_free_ram_gb) or args.min_free_ram_gb < 0:
        print("edge_scan: error: --min-free-ram-gb must be finite and nonnegative", file=sys.stderr)
        return 2
    if not math.isfinite(args.max_rss_gb) or args.max_rss_gb <= 0:
        print("edge_scan: error: --max-rss-gb must be finite and positive", file=sys.stderr)
        return 2
    if args.low_priority:
        lower_priority()
    try:
        with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
            return _cli_with_args(args, context_resolver, guard)
    except InsufficientMemory as exc:
        print(f"edge_scan: {exc}", file=sys.stderr)
        return 3
    except MemoryError:
        print("edge_scan: memory allocation failed; scan aborted", file=sys.stderr)
        return 3


def _cli_with_args(args: Any, context_resolver: Callable[[], Any] | None, guard: MemoryGuard) -> int:
    try:
        horizons = _parse_horizons(args.horizons)
        config = ScanConfig(
            design_from=args.design_from,
            design_to=args.design_to,
            holdout_from=args.holdout_from,
            holdout_to=args.holdout_to,
            horizons=horizons,
            cost_bps=float(args.cost_bps),
            min_n=int(args.min_n),
            bh_q=float(args.bh_q),
            bootstrap_resamples=int(args.bootstrap_resamples),
            seed=int(args.seed),
            regime=args.regime,
            regime_key=args.regime_key,
            regime_lookback_days=float(args.regime_lookback_days),
            pairs_top_k=args.pairs_top_k, triples_top_k=args.triples_top_k,
            max_pairs=args.max_pairs,
        )
        # Validate config early (same checks the engine uses).
        from backend_nautilus.analysis.edge_scan.engine import _validate_config

        _validate_config(config)
    except ValueError as exc:
        print(f"edge_scan: error: {exc}", file=sys.stderr)
        return 2

    if args.native_engine is not None:
        os.environ["RTB_NATIVE_ENGINE"] = args.native_engine

    if context_resolver is not None:
        try:
            context = context_resolver()
        except Exception as exc:
            print(f"edge_scan: error resolving cache context: {exc}", file=sys.stderr)
            return 2
    else:
        try:
            from backend_nautilus.backtest.cache import resolve_nautilus_cache_context

            context = resolve_nautilus_cache_context(symbol=args.symbol)
        except Exception as exc:
            print(f"edge_scan: error resolving cache context: {exc}", file=sys.stderr)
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
        columns = fill_missing_ohlc_from_klines_columns(
            columns, args.data_dir, symbol=args.symbol, safety_check=guard.check
        )
    except CacheDayLoadError as exc:
        print(f"edge_scan: {exc}", file=sys.stderr)
        return 2
    except CacheCoverageError as exc:
        print(f"edge_scan: {exc}", file=sys.stderr)
        return 2

    from backend_nautilus.analysis.edge_scan.engine import run_scan_from_columns

    try:
        result = run_scan_from_columns(columns, config, safety_check=guard.check)
        guard.check()
    except ValueError as exc:
        print(f"edge_scan: error: {exc}", file=sys.stderr)
        return 2

    metadata = {
        "code_hash": context.code_hash,
        "native_engine": os.environ.get("RTB_NATIVE_ENGINE", ""),
        "design_from": config.design_from,
        "design_to": config.design_to,
        "design_covered_count": design_cov.covered_count,
        "design_total_count": design_cov.total_count,
        "holdout_from": config.holdout_from,
        "holdout_to": config.holdout_to,
        "holdout_covered_count": holdout_cov.covered_count,
        "holdout_total_count": holdout_cov.total_count,
        "horizons": ",".join(str(h) for h in config.horizons),
        "cost_bps": config.cost_bps,
        "min_n": config.min_n,
    }

    if args.out is not None:
        out_dir = Path(args.out)
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = Path("results") / "edge_scan" / stamp

    guard.check()
    csv_path, md_path = write_outputs(result, out_dir, metadata, safety_check=guard.check)
    print(f"code_hash: {context.code_hash}")
    print(
        f"design_window: {config.design_from}..{config.design_to} "
        f"covered={design_cov.covered_count}/{design_cov.total_count} days"
    )
    print(
        f"holdout_window: {config.holdout_from}..{config.holdout_to} "
        f"covered={holdout_cov.covered_count}/{holdout_cov.total_count} days"
    )
    if result.regime_mode is not None:
        print(f"regime_mode: {result.regime_mode}")
        if result.regime_key is not None:
            print(f"regime_key: {result.regime_key}")
        print(
            f"regime_none_bars: design={result.none_design_bars} "
            f"holdout={result.none_holdout_bars}"
        )
    print(f"family_size: {result.family_size}")
    print(f"survivors: {len(result.survivors)}")
    print(f"csv: {csv_path}")
    print(f"summary: {md_path}")
    return 0
