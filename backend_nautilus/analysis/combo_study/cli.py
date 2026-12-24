"""Public CLI for the read-only BTC four-signal combo study."""
from __future__ import annotations

import argparse
import math
import os
from pathlib import Path
import sys

from backend_nautilus.analysis.edge_scan.safety import (
    InsufficientMemory, MemoryGuard, lower_priority,
)
from backend_nautilus.analysis.external_study.inputs import EXTERNAL_FILES
from backend_nautilus.analysis.positioning_study.inputs import (
    require_directory, require_file,
)

from .models import Config, StudyPaths


def cli_main(argv=None) -> int:
    os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
    os.environ.setdefault('OMP_NUM_THREADS', '1')
    os.environ.setdefault('MKL_NUM_THREADS', '1')
    parser = argparse.ArgumentParser(
        prog='combo_study.py',
        description='Research-only BTCUSDT combo study: fixed C1 donchian_long '
                    '+ C2 funding_neg_long + C3 smart_vs_crowd + C4 '
                    'coinbase_premium, always divided by 4, netted costs and '
                    'funding, discard gates and nulls. Never touches the '
                    'Cribado cache or feeds signals/bots.',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog='Exit codes: 0 artifacts written, 2 invalid inputs/IO/refusal '
               'with empty stdout and no output, 3 memory abort. '
               'See docs/COMBO_STUDY.md.')
    parser.add_argument('--data-dir', required=True, type=Path,
                        help='Read-only data root containing btcusdt/.')
    parser.add_argument('--extra-klines-dir', required=True, type=Path,
                        help='Read-only older 1m klines directory.')
    parser.add_argument('--metrics-file', required=True, type=Path,
                        help='Read-only futures metrics 5m Parquet file.')
    parser.add_argument('--funding-file', required=True, type=Path,
                        help='Read-only funding JSON rows [timestamp_ms, rate].')
    parser.add_argument('--premium-file', required=True, type=Path,
                        help='Read-only premium index 1h Parquet (validated, '
                             'coverage only).')
    parser.add_argument('--spot-1h-file', required=True, type=Path,
                        help='Read-only spot 1h klines Parquet.')
    parser.add_argument('--spot-prehistory-dir', required=True, type=Path,
                        help='Read-only spot 1m prehistory directory (YYYY-MM-DD).')
    parser.add_argument('--external-dir', required=True, type=Path,
                        help='Read-only directory containing the five external '
                             'Parquet inputs.')
    parser.add_argument('--output', required=True, type=Path,
                        help='New output directory for deterministic artifacts.')
    parser.add_argument('--reconcile-positioning-dirs', nargs=2, type=Path,
                        metavar=('DISCOVERY_DIR', 'CONFIRMATION_DIR'),
                        help='Earlier positioning study discovery/confirmation '
                             'results to reconcile C2(P1) and C3(P4).')
    parser.add_argument('--reconcile-external-dirs', nargs=2, type=Path,
                        metavar=('DISCOVERY_DIR', 'CONFIRMATION_DIR'),
                        help='Earlier external study discovery/confirmation '
                             'results to reconcile C4(Q1).')
    parser.add_argument('--low-priority', action='store_true',
                        help='Run at below-normal CPU priority where supported.')
    parser.add_argument('--bootstrap-draws', type=int, default=10_000,
                        help='Month-block bootstrap draws (>= 1).')
    parser.add_argument('--timing-null-draws', type=int, default=10_000,
                        help='Joint timing-null draws (>= 1).')
    parser.add_argument('--seed', type=int, default=12345,
                        help='Fixed deterministic seed.')
    parser.add_argument('--min-free-ram-gb', type=float, default=0.5,
                        help='Abort below this available RAM floor, in GiB.')
    parser.add_argument('--max-rss-gb', type=float, default=2.5,
                        help='Abort above this process RSS ceiling, in GiB.')
    args = parser.parse_args(argv)
    try:
        for name in ('min_free_ram_gb', 'max_rss_gb'):
            value = getattr(args, name)
            if (not math.isfinite(value) or value < 0
                    or (name == 'max_rss_gb' and value == 0)):
                raise ValueError(f'invalid --{name.replace("_", "-")}')
        if args.bootstrap_draws < 1 or args.timing_null_draws < 1:
            raise ValueError('draws must be positive integers')
        if args.seed < 0:
            raise ValueError('seed must be >= 0')
        data_dir = require_directory(args.data_dir, '--data-dir')
        extra_dir = require_directory(args.extra_klines_dir,
                                      '--extra-klines-dir')
        metrics_file = require_file(args.metrics_file, '--metrics-file')
        funding_file = require_file(args.funding_file, '--funding-file')
        premium_file = require_file(args.premium_file, '--premium-file')
        spot_1h_file = require_file(args.spot_1h_file, '--spot-1h-file')
        spot_pre = require_directory(args.spot_prehistory_dir,
                                     '--spot-prehistory-dir')
        external_dir = require_directory(args.external_dir, '--external-dir')
        for name in EXTERNAL_FILES:
            require_file(Path(external_dir) / name,
                         f'--external-dir/{name}')
        output = Path(args.output).resolve()
        if output.exists():
            raise ValueError(f'output must be a new directory: {output}')
        inputs = [Path(data_dir).resolve(), Path(extra_dir).resolve(),
                  Path(spot_pre).resolve(), Path(external_dir).resolve()]
        if (any(output.is_relative_to(path) for path in inputs)
                or 'nautilus_indicator_cache' in
                {part.lower() for part in output.parts}):
            raise ValueError('output cannot be inside a data input or the '
                             'Cribado cache')
        reconcile_pos = None
        reconcile_ext = None
        for attr, value in (
                ('reconcile_positioning_dirs',
                 args.reconcile_positioning_dirs),
                ('reconcile_external_dirs', args.reconcile_external_dirs)):
            if value is None:
                continue
            pair = []
            for index, directory in enumerate(value):
                resolved = require_directory(
                    directory, f'--{attr.replace("_", "-")}[{index}]')
                require_file(Path(resolved) / 'trades.csv',
                             f'--{attr.replace("_", "-")}[{index}]/trades.csv')
                pair.append(resolved)
            if attr == 'reconcile_positioning_dirs':
                reconcile_pos = (Path(pair[0]), Path(pair[1]))
            else:
                reconcile_ext = (Path(pair[0]), Path(pair[1]))
        if args.low_priority:
            lower_priority()
        paths = StudyPaths(
            data_dir=Path(data_dir),
            extra_klines_dir=Path(extra_dir),
            metrics_file=Path(metrics_file),
            funding_file=Path(funding_file),
            premium_file=Path(premium_file),
            spot_1h_file=Path(spot_1h_file),
            spot_prehistory_dir=Path(spot_pre),
            external_dir=Path(external_dir),
        )
        config = Config(
            bootstrap_draws=args.bootstrap_draws,
            timing_null_draws=args.timing_null_draws,
            seed=args.seed,
            cost_bps=6.5,
            min_free_ram_gb=args.min_free_ram_gb,
            max_rss_gb=args.max_rss_gb,
            low_priority=args.low_priority,
        )
        from .engine import run_study
        from .report import write_outputs
        with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
            result = run_study(
                paths, config,
                reconcile_positioning_dirs=reconcile_pos,
                reconcile_external_dirs=reconcile_ext,
                safety_check=guard.check)
            write_outputs(result, output, safety_check=guard.check)
        print(f"label: {result.gates_payload.get('label')}")
        print(f'output: {output}')
        return 0
    except InsufficientMemory as exc:
        print(f'combo_study: {exc}', file=sys.stderr)
        return 3
    except MemoryError:
        print('combo_study: memory allocation failed; scan aborted',
              file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        print(f'combo_study: error: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(cli_main())
