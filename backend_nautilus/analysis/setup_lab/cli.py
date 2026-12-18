"""CLI for the isolated, read-only setup research tool."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import math
from pathlib import Path
import sys

from backend_nautilus.analysis.edge_scan.safety import InsufficientMemory, MemoryGuard, lower_priority


def cli_main(argv=None) -> int:
    from .setups import FAMILIES

    parser = argparse.ArgumentParser(
        prog='setup_lab.py',
        description='Research-only 5m/15m/1h setups with 1m trade simulation. '
                    'Never accesses the Cribado cache or feeds signals/bots.',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog='Exit codes: 0 reports written, 2 invalid inputs or IO error, 3 memory abort. '
               'See docs/SETUP_LAB.md for the event definitions, exit grid and statistics.')
    for window in ('design','holdout'):
        for boundary in ('from','to'):
            parser.add_argument(f'--{window}-{boundary}', required=True, help='Inclusive UTC date (YYYY-MM-DD).')
    parser.add_argument('--data-dir', default='data', type=Path, help='Read-only data root containing btcusdt/.')
    parser.add_argument('--extra-klines-dir', type=Path, help='Optional directory of daily 1m Parquet files; fills missing primary slots only.')
    parser.add_argument('--out', type=Path, help='New output directory; default results/setup_lab/<UTC timestamp>.')
    parser.add_argument('--setups', default='all', help='All families, or comma-separated names: ' + ', '.join(FAMILIES))
    parser.add_argument('--taker-bps', type=float, default=5.5, help='Taker cost per side in bps.')
    parser.add_argument('--slippage-bps', type=float, default=1., help='Slippage cost per side in bps.')
    parser.add_argument('--min-n', type=int, default=60, help='Minimum design N for significance; holdout needs max(30, ceil(min-n/2)).')
    parser.add_argument('--bh-q', type=float, default=.05, help='FDR level across the entire selected design grid.')
    parser.add_argument('--bootstrap-resamples', type=int, default=1000, help='Deterministic day-block bootstrap draws (2–4000).')
    parser.add_argument('--seed', type=int, default=12345, help='Day-block bootstrap seed.')
    parser.add_argument('--low-priority', action='store_true', help='Run at below-normal CPU priority where supported.')
    parser.add_argument('--min-free-ram-gb', type=float, default=15., help='Abort below this available RAM floor, in GiB.')
    parser.add_argument('--max-rss-gb', type=float, default=5., help='Abort above this process RSS ceiling, in GiB.')
    args = parser.parse_args(argv)
    try:
        for name in ('taker_bps','slippage_bps','min_free_ram_gb','max_rss_gb'):
            value = getattr(args, name)
            if not math.isfinite(value) or value < 0 or (name == 'max_rss_gb' and value == 0):
                raise ValueError(f'invalid --{name.replace("_", "-")}')
        if not (0 < args.bh_q < 1 and args.min_n > 0 and args.seed >= 0 and 2 <= args.bootstrap_resamples <= 4000):
            raise ValueError('require 0 < bh-q < 1, min-n > 0, seed >= 0 and 2–4000 bootstrap resamples')
        windows = tuple(date.fromisoformat(x) for x in (args.design_from,args.design_to,args.holdout_from,args.holdout_to))
        if tuple(map(str, windows)) != (args.design_from,args.design_to,args.holdout_from,args.holdout_to):
            raise ValueError('window dates must use YYYY-MM-DD')
        if not windows[0] <= windows[1] < windows[2] <= windows[3]:
            raise ValueError('design and holdout must be ordered, non-overlapping UTC windows')
        selected = set(FAMILIES) if args.setups == 'all' else {k.strip() for k in args.setups.split(',')}
        if selected-set(FAMILIES):
            raise ValueError(f'unknown setup families: {", ".join(sorted(selected-set(FAMILIES)))}')
        if args.low_priority:
            lower_priority()
        with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
            from .engine import Config, run
            from .report import write_outputs
            from .source import MarketSource

            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
            output = (args.out or Path('results/setup_lab')/stamp).resolve()
            inputs = [args.data_dir.resolve(), Path('data').resolve()]
            if args.extra_klines_dir:
                inputs.append(args.extra_klines_dir.resolve())
            if (any(output.is_relative_to(p) for p in inputs) or
                    'nautilus_indicator_cache' in {x.lower() for x in output.parts}):
                raise ValueError('output cannot be inside a data input or the Cribado cache')
            if output.exists():
                raise ValueError(f'output must be a new directory: {output}')
            source = MarketSource(args.data_dir, args.extra_klines_dir)
            config = Config(windows[:2], windows[2:], selected, 2*(args.taker_bps+args.slippage_bps),
                            args.min_n, args.bh_q, args.bootstrap_resamples, args.seed)
            if not math.isfinite(config.cost_bps):
                raise ValueError('round-trip cost must be finite')
            result = run(source, config, safety_check=guard.check)
            write_outputs(result, config, source.funding_schema, output, safety_check=guard.check)
        print(f'family_size: {len(result.rows)}')
        print(f'survivors: {sum(row["survivor"] for row in result.rows)}')
        print(f'csv: {output/"trades_summary.csv"}')
        print(f'summary: {output/"SUMMARY.md"}')
        return 0
    except InsufficientMemory as exc:
        print(f'setup_lab: {exc}', file=sys.stderr)
        return 3
    except MemoryError:
        print('setup_lab: memory allocation failed; scan aborted', file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        print(f'setup_lab: error: {exc}', file=sys.stderr)
        return 2
