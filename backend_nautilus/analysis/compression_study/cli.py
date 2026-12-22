"""Public CLI for the standalone, read-only compression study."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import math
from pathlib import Path
import sys

from backend_nautilus.analysis.edge_scan.safety import InsufficientMemory, MemoryGuard, lower_priority


def cli_main(argv=None) -> int:
    from .engine import Config, DIAGNOSTIC_COST_BPS, run_study

    parser = argparse.ArgumentParser(
        prog='compression_study.py',
        description='Research-only rolling-box compression and aggressor-imbalance diagnostic on '
                    '5m/15m/1h BTCUSDT klines with fixed 1m forward holds. '
                    'Never touches the Cribado cache or feeds signals/bots.',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog='Exit codes: 0 reports written, 2 invalid inputs or IO error, 3 memory abort.\n'
               'See docs/COMPRESSION_STUDY.md for rules, timing conventions and artifact columns.')
    for window in ('design', 'eval'):
        for boundary in ('from', 'to'):
            parser.add_argument(f'--{window}-{boundary}', required=True,
                                help='Inclusive UTC date (YYYY-MM-DD).')
    parser.add_argument('--data-dir', default='data', type=Path,
                        help='Read-only data root containing btcusdt/.')
    parser.add_argument('--extra-klines-dir', type=Path,
                        help='Optional directory of older daily 1m Parquet files; fills missing primary slots only.')
    parser.add_argument('--out', type=Path,
                        help='New output directory; default results/compression_study/<UTC timestamp>.')
    parser.add_argument('--bootstrap-resamples', type=int, default=1000,
                        help='Deterministic active-day bootstrap draws (2-4000).')
    parser.add_argument('--seed', type=int, default=12345,
                        help='Active-day bootstrap seed.')
    parser.add_argument('--low-priority', action='store_true',
                        help='Run at below-normal CPU priority where supported.')
    parser.add_argument('--min-free-ram-gb', type=float, default=15.0,
                        help='Abort below this available RAM floor, in GiB.')
    parser.add_argument('--max-rss-gb', type=float, default=5.0,
                        help='Abort above this process RSS ceiling, in GiB.')
    args = parser.parse_args(argv)
    try:
        for name in ('min_free_ram_gb', 'max_rss_gb'):
            value = getattr(args, name)
            if not math.isfinite(value) or value < 0 or (name == 'max_rss_gb' and value == 0):
                raise ValueError(f'invalid --{name.replace("_", "-")}')
        if args.seed < 0 or not (2 <= args.bootstrap_resamples <= 4000):
            raise ValueError('require seed >= 0 and 2-4000 bootstrap resamples')
        raw_windows = (args.design_from, args.design_to, args.eval_from, args.eval_to)
        windows = tuple(date.fromisoformat(value) for value in raw_windows)
        if tuple(map(str, windows)) != raw_windows:
            raise ValueError('window dates must use YYYY-MM-DD')
        if not windows[0] <= windows[1] < windows[2] <= windows[3]:
            raise ValueError('design and evaluation must be ordered, non-overlapping UTC windows')
        if args.low_priority:
            lower_priority()
        with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
            from .report import write_outputs
            from .source import CompressionMarketSource

            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
            output = (args.out or Path('results/compression_study') / stamp).resolve()
            inputs = [args.data_dir.resolve(), Path('data').resolve()]
            if args.extra_klines_dir:
                inputs.append(args.extra_klines_dir.resolve())
            if (any(output.is_relative_to(path) for path in inputs) or
                    'nautilus_indicator_cache' in {part.lower() for part in output.parts}):
                raise ValueError('output cannot be inside a data input or the Cribado cache')
            if output.exists():
                raise ValueError(f'output must be a new directory: {output}')
            source = CompressionMarketSource(args.data_dir, args.extra_klines_dir)
            config = Config(
                windows[0], windows[1], windows[2], windows[3],
                cost_bps=DIAGNOSTIC_COST_BPS,
                bootstrap_resamples=args.bootstrap_resamples,
                seed=args.seed,
                min_free_ram_gb=args.min_free_ram_gb,
                max_rss_gb=args.max_rss_gb,
                low_priority=args.low_priority,
            )
            result = run_study(source, config, safety_check=guard.check)
            write_outputs(result, config, output, safety_check=guard.check)
        print(f'rows: {len(result.rows)}')
        print(f'csv: {output/"results.csv"}')
        print(f'summary: {output/"SUMMARY.md"}')
        return 0
    except InsufficientMemory as exc:
        print(f'compression_study: {exc}', file=sys.stderr)
        return 3
    except MemoryError:
        print('compression_study: memory allocation failed; scan aborted', file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        print(f'compression_study: error: {exc}', file=sys.stderr)
        return 2
