"""Public CLI for the standalone, read-only swing-horizon study."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import math
from pathlib import Path
import sys

from backend_nautilus.analysis.edge_scan.safety import (
    InsufficientMemory, MemoryGuard, lower_priority,
)
from backend_nautilus.analysis.trend_pullback.cli import _parse_windows, _require_directory


def cli_main(argv=None) -> int:
    from .engine import Config, DIAGNOSTIC_COST_BPS, load_funding_rates, run_study

    parser = argparse.ArgumentParser(
        prog='swing_horizon_study.py',
        description='Research-only BTC swing-horizon diagnostic: 4h/1D momentum, '
                    'Donchian and large-move families with nested decision-bar flow, '
                    'drift baseline and fixed 4h/12h/24h forward holds on labelled UTC '
                    'windows. Never touches the Cribado cache or feeds signals/bots.',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog='Exit codes: 0 reports written, 2 invalid inputs or IO error, 3 memory abort.\n'
               'See docs/SWING_HORIZON_STUDY.md for frozen rules, timing and artifact columns.')
    parser.add_argument('--window', action='append', metavar='LABEL:FROM:TO',
                        help='Inclusive UTC window; repeat in ordered non-overlapping '
                             'order (e.g. design:2020-01-02:2022-12-31).')
    parser.add_argument('--rule-set', choices=('default', 'plateau'), default='default',
                        help='Frozen rule set: default (T1 families) or plateau '
                             '(1D/intraday Donchian grid; seven year windows by default).')
    parser.add_argument('--data-dir', default='data', type=Path,
                        help='Read-only data root containing btcusdt/.')
    parser.add_argument('--extra-klines-dir', type=Path,
                        help='Optional directory of older daily 1m Parquet files; '
                             'fills missing primary slots only.')
    parser.add_argument('--funding-file', type=Path,
                        help='Optional read-only funding_rates.json with rows [timestamp_ms, rate].')
    parser.add_argument('--out', type=Path,
                        help='New output directory; default results/swing_horizon/<UTC timestamp>.')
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
        if args.window:
            windows = _parse_windows(args.window)
        elif args.rule_set == 'plateau':
            from .plateau import plateau_windows
            windows = plateau_windows()
        else:
            windows = _parse_windows(args.window)
        if args.low_priority:
            lower_priority()
        with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
            from .report import write_outputs
            from backend_nautilus.analysis.compression_study.source import CompressionMarketSource

            data_dir = _require_directory(args.data_dir, '--data-dir')
            extra_dir = (_require_directory(args.extra_klines_dir, '--extra-klines-dir')
                         if args.extra_klines_dir is not None else None)
            funding_rates = (load_funding_rates(args.funding_file)
                             if args.funding_file is not None else None)
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
            output = (args.out or Path('results/swing_horizon') / stamp).resolve()
            inputs = [data_dir.resolve(), Path('data').resolve()]
            if extra_dir is not None:
                inputs.append(extra_dir.resolve())
            if (any(output.is_relative_to(path) for path in inputs) or
                    'nautilus_indicator_cache' in {part.lower() for part in output.parts}):
                raise ValueError('output cannot be inside a data input or the Cribado cache')
            if output.exists():
                raise ValueError(f'output must be a new directory: {output}')
            source = CompressionMarketSource(data_dir, extra_dir)
            config = Config(
                windows,
                cost_bps=DIAGNOSTIC_COST_BPS,
                bootstrap_resamples=args.bootstrap_resamples,
                seed=args.seed,
                min_free_ram_gb=args.min_free_ram_gb,
                max_rss_gb=args.max_rss_gb,
                low_priority=args.low_priority,
                rule_set=args.rule_set,
            )
            result = run_study(source, config, funding_rates=funding_rates,
                               safety_check=guard.check)
            write_outputs(result, config, output, safety_check=guard.check)
        print(f'rows: {len(result.rows)}')
        print(f'csv: {output/"results.csv"}')
        print(f'summary: {output/"SUMMARY.md"}')
        if args.rule_set == 'plateau':
            print(f'pooled: {output/"pooled.csv"}')
            print(f'plateau: {output/"plateau_cells.csv"}')
        return 0
    except InsufficientMemory as exc:
        print(f'swing_horizon_study: {exc}', file=sys.stderr)
        return 3
    except MemoryError:
        print('swing_horizon_study: memory allocation failed; scan aborted', file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        print(f'swing_horizon_study: error: {exc}', file=sys.stderr)
        return 2
