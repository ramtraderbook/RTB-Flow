"""Public CLI for the standalone Donchian robustness study."""
from __future__ import annotations

import argparse
import math
import os
from pathlib import Path
import sys

from backend_nautilus.analysis.edge_scan.safety import (
    InsufficientMemory, MemoryGuard, lower_priority,
)


def _require_directory(value: Path, option: str) -> Path:
    if value is None or not value.exists() or not value.is_dir():
        raise ValueError(f'{option} must be an existing directory: {value}')
    return value


def cli_main(argv=None) -> int:
    os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
    os.environ.setdefault('OMP_NUM_THREADS', '1')
    os.environ.setdefault('MKL_NUM_THREADS', '1')
    from .engine import Config, load_funding_rates, run_study

    parser = argparse.ArgumentParser(
        prog='swing_robustness_study.py',
        description='Research-only robustness diagnostic for LONG daily Donchian '
                    '1D lb20 H=720: concentration, funding, stops, timing null '
                    'and unseen spot proxy. Never feeds signals/bots or touches '
                    'the Cribado cache.',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog='Exit codes: 0 reports written, 2 invalid inputs/IO/reconciliation '
               'error, 3 memory abort. See docs/SWING_ROBUSTNESS_STUDY.md.')
    parser.add_argument('--data-dir', required=True, type=Path,
                        help='Read-only futures data root containing btcusdt/.')
    parser.add_argument('--extra-klines-dir', required=True, type=Path,
                        help='Read-only older 1m klines directory (fills missing slots).')
    parser.add_argument('--funding-file', required=True, type=Path,
                        help='Read-only funding JSON with [timestamp_ms, rate] rows.')
    parser.add_argument('--spot-klines-dir', required=True, type=Path,
                        help='Read-only spot 1m klines directory (YYYY-MM-DD.parquet).')
    parser.add_argument('--output', required=True, type=Path,
                        help='New output directory for deterministic artifacts.')
    parser.add_argument('--reconcile-dir', type=Path,
                        help='Optional plateau report directory (pooled.csv/results.csv) '
                             'to reconcile primary seen no-stop count and gross mean.')
    parser.add_argument('--low-priority', action='store_true',
                        help='Run at below-normal CPU priority where supported.')
    parser.add_argument('--min-free-ram-gb', type=float, default=0.5,
                        help='Abort below this available RAM floor, in GiB.')
    parser.add_argument('--max-rss-gb', type=float, default=2.5,
                        help='Abort above this process RSS ceiling, in GiB.')
    parser.add_argument('--bootstrap-draws', type=int, default=10000,
                        help='Monthly-block bootstrap draws (>= 1).')
    parser.add_argument('--timing-null-draws', type=int, default=10000,
                        help='Timing-null circular-shift draws (>= 1).')
    parser.add_argument('--seed', type=int, default=12345,
                        help='Fixed deterministic seed (bootstrap; null uses seed+1).')
    args = parser.parse_args(argv)
    try:
        for name in ('min_free_ram_gb', 'max_rss_gb'):
            value = getattr(args, name)
            if not math.isfinite(value) or value < 0 or (name == 'max_rss_gb' and value == 0):
                raise ValueError(f'invalid --{name.replace("_", "-")}')
        if args.bootstrap_draws < 1 or args.timing_null_draws < 1:
            raise ValueError('draws must be positive integers')
        if args.seed < 0:
            raise ValueError('seed must be >= 0')
        data_dir = _require_directory(args.data_dir, '--data-dir')
        extra_dir = _require_directory(args.extra_klines_dir, '--extra-klines-dir')
        spot_dir = _require_directory(args.spot_klines_dir, '--spot-klines-dir')
        funding_rates = load_funding_rates(args.funding_file)
        output = args.output.resolve()
        if output.exists():
            raise ValueError(f'output must be a new directory: {output}')
        inputs = [data_dir.resolve(), extra_dir.resolve(), spot_dir.resolve()]
        if (any(output.is_relative_to(path) for path in inputs)
                or 'nautilus_indicator_cache' in {part.lower() for part in output.parts}):
            raise ValueError('output cannot be inside a data input or the Cribado cache')
        if args.low_priority:
            lower_priority()
        config = Config(
            bootstrap_draws=args.bootstrap_draws,
            timing_null_draws=args.timing_null_draws,
            seed=args.seed,
            min_free_ram_gb=args.min_free_ram_gb,
            max_rss_gb=args.max_rss_gb,
            low_priority=args.low_priority,
        )
        with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
            from .report import write_outputs

            result = run_study(
                data_dir, extra_dir, spot_dir, funding_rates, config,
                reconcile_dir=args.reconcile_dir, safety_check=guard.check)
            write_outputs(result, output, safety_check=guard.check)
        print(f"verdict: {result.gates['verdict']}")
        print(f'output: {output}')
        return 0
    except InsufficientMemory as exc:
        print(f'swing_robustness_study: {exc}', file=sys.stderr)
        return 3
    except MemoryError:
        print('swing_robustness_study: memory allocation failed; scan aborted',
              file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        print(f'swing_robustness_study: error: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(cli_main())
