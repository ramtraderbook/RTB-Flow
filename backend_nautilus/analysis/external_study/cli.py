"""Public CLI for the read-only BTC external-feature study."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sys

from backend_nautilus.analysis.edge_scan.safety import (
    InsufficientMemory, MemoryGuard, lower_priority,
)

from .inputs import EXTERNAL_FILES, require_directory, require_file
from .models import Config, StudyPaths


def cli_main(argv=None) -> int:
    os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
    os.environ.setdefault('OMP_NUM_THREADS', '1')
    os.environ.setdefault('MKL_NUM_THREADS', '1')
    parser = argparse.ArgumentParser(
        prog='external_study.py',
        description='Research-only BTCUSDT external-feature study: Q1-Q5 '
                    'with causal rolling thresholds, timing null, neighbours '
                    'and discovery/confirmation gates. Never touches the '
                    'Cribado cache or feeds signals/bots.',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog='Exit codes: 0 artifacts written, 2 invalid inputs/IO/refusal, '
               '3 memory abort. See docs/EXTERNAL_STUDY.md.')
    parser.add_argument('--stage', required=True,
                        choices=('discovery', 'confirmation'))
    parser.add_argument('--data-dir', required=True, type=Path,
                        help='Read-only data root containing btcusdt/.')
    parser.add_argument('--extra-klines-dir', required=True, type=Path,
                        help='Read-only older 1m klines directory.')
    parser.add_argument('--metrics-file', required=True, type=Path,
                        help='Read-only futures metrics 5m Parquet file.')
    parser.add_argument('--funding-file', required=True, type=Path,
                        help='Read-only funding JSON rows [timestamp_ms, rate].')
    parser.add_argument('--premium-file', required=True, type=Path,
                        help='Read-only premium index 1h Parquet.')
    parser.add_argument('--spot-1h-file', required=True, type=Path,
                        help='Read-only spot 1h klines Parquet.')
    parser.add_argument('--spot-prehistory-dir', required=True, type=Path,
                        help='Read-only spot 1m prehistory directory (YYYY-MM-DD).')
    parser.add_argument('--external-dir', required=True, type=Path,
                        help='Read-only directory containing the five external '
                             'Parquet inputs.')
    parser.add_argument('--discovery-dir', type=Path,
                        help='Discovery output directory (required for confirmation).')
    parser.add_argument('--output', required=True, type=Path,
                        help='New output directory for deterministic artifacts.')
    parser.add_argument('--low-priority', action='store_true',
                        help='Run at below-normal CPU priority where supported.')
    parser.add_argument('--bootstrap-draws', type=int, default=10_000,
                        help='Month-block bootstrap draws (>= 1).')
    parser.add_argument('--timing-null-draws', type=int, default=10_000,
                        help='Timing-null circular-shift draws (>= 1).')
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
            require_file(external_dir / name, f'--external-dir/{name}')
        output = args.output.resolve()
        if output.exists():
            raise ValueError(f'output must be a new directory: {output}')
        inputs = [data_dir.resolve(), extra_dir.resolve(),
                  spot_pre.resolve(), external_dir.resolve()]
        if (any(output.is_relative_to(path) for path in inputs)
                or 'nautilus_indicator_cache' in
                {part.lower() for part in output.parts}):
            raise ValueError('output cannot be inside a data input or the '
                             'Cribado cache')
        discovery_payload = None
        if args.stage == 'confirmation':
            discovery_dir = require_directory(args.discovery_dir,
                                              '--discovery-dir')
            gates_path = discovery_dir / 'gates.json'
            if not gates_path.is_file():
                raise ValueError(
                    f'--discovery-dir has no gates.json: {discovery_dir}')
            try:
                discovery_payload = json.loads(
                    gates_path.read_text(encoding='utf-8'))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(
                    f'invalid discovery gates.json: {exc}') from None
            if (not isinstance(discovery_payload, dict)
                    or discovery_payload.get('stage') != 'discovery'):
                raise ValueError('discovery gates.json is not a discovery report')
        if args.low_priority:
            lower_priority()
        paths = StudyPaths(
            data_dir=data_dir,
            extra_klines_dir=extra_dir,
            metrics_file=metrics_file,
            funding_file=funding_file,
            premium_file=premium_file,
            spot_1h_file=spot_1h_file,
            spot_prehistory_dir=spot_pre,
            external_dir=external_dir,
        )
        config = Config(
            stage=args.stage,
            bootstrap_draws=args.bootstrap_draws,
            timing_null_draws=args.timing_null_draws,
            seed=args.seed,
            cost_bps=13.0,
            min_free_ram_gb=args.min_free_ram_gb,
            max_rss_gb=args.max_rss_gb,
            low_priority=args.low_priority,
        )
        from .engine import run_study
        from .report import write_outputs
        with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
            result = run_study(
                paths, config, discovery_payload=discovery_payload,
                safety_check=guard.check)
            write_outputs(result, output, safety_check=guard.check)
        if args.stage == 'discovery':
            survivors = result.gates_payload.get('survivors', [])
            print('survivors: ' + (','.join(survivors) if survivors else 'none'))
        else:
            confirmed = result.gates_payload.get('confirmed', [])
            print('confirmed: ' + (','.join(confirmed) if confirmed else 'none'))
        print(f'output: {output}')
        return 0
    except InsufficientMemory as exc:
        print(f'external_study: {exc}', file=sys.stderr)
        return 3
    except MemoryError:
        print('external_study: memory allocation failed; scan aborted',
              file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        print(f'external_study: error: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(cli_main())
