"""Public CLI for the standalone, read-only trend-pullback study."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import math
from pathlib import Path
import sys

from backend_nautilus.analysis.edge_scan.safety import (
    InsufficientMemory, MemoryGuard, lower_priority,
)


def _parse_windows(raw_windows) -> tuple:
    from .engine import LABEL_PATTERN, Window, validate_windows

    if not raw_windows:
        raise ValueError('at least one --window LABEL:FROM:TO is required')
    parsed = []
    for item in raw_windows:
        parts = item.split(':')
        if len(parts) != 3:
            raise ValueError(f'invalid --window {item!r}; expected LABEL:YYYY-MM-DD:YYYY-MM-DD')
        label, first_raw, last_raw = parts
        if not label or LABEL_PATTERN.fullmatch(label) is None:
            raise ValueError(f'invalid window label: {label!r}')
        try:
            first = date.fromisoformat(first_raw)
            last = date.fromisoformat(last_raw)
        except ValueError:
            raise ValueError(f'window dates must use YYYY-MM-DD: {item!r}') from None
        if str(first) != first_raw or str(last) != last_raw:
            raise ValueError(f'window dates must use YYYY-MM-DD: {item!r}')
        if first > last:
            raise ValueError(f'invalid window range: {label}')
        parsed.append(Window(label, first, last))
    return validate_windows(parsed)


def _require_directory(path: Path, option: str) -> Path:
    if not path.is_dir():
        raise ValueError(f'{option} must be an existing directory: {path}')
    return path


def cli_main(argv=None) -> int:
    from .engine import Config, DIAGNOSTIC_COST_BPS, run_study

    parser = argparse.ArgumentParser(
        prog='trend_pullback_study.py',
        description='Research-only BTC trend-pullback diagnostic: 1h EMA20 trend, '
                    '15m pullback/ATR14 geometry, 5m strict trigger, nested common '
                    'cohort A/B/C and fixed 1m forward holds on labelled UTC windows. '
                    'Never touches the Cribado cache or feeds signals/bots.',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog='Exit codes: 0 reports written, 2 invalid inputs or IO error, 3 memory abort.\n'
               'See docs/TREND_PULLBACK_STUDY.md for frozen rules, timing and artifact columns.')
    parser.add_argument('--window', action='append', metavar='LABEL:FROM:TO',
                        help='Inclusive UTC window; repeat in ordered non-overlapping '
                             'order (e.g. design:2020-01-02:2022-12-31).')
    parser.add_argument('--data-dir', default='data', type=Path,
                        help='Read-only data root containing btcusdt/.')
    parser.add_argument('--extra-klines-dir', type=Path,
                        help='Optional directory of older daily 1m Parquet files; '
                             'fills missing primary slots only.')
    parser.add_argument('--out', type=Path,
                        help='New output directory; default results/trend_pullback/<UTC timestamp>.')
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
        windows = _parse_windows(args.window)
        if args.low_priority:
            lower_priority()
        with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
            from .report import write_outputs
            from .engine import DIAGNOSTIC_COST_BPS as COST
            from backend_nautilus.analysis.compression_study.source import CompressionMarketSource

            data_dir = _require_directory(args.data_dir, '--data-dir')
            extra_dir = (_require_directory(args.extra_klines_dir, '--extra-klines-dir')
                         if args.extra_klines_dir is not None else None)
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
            output = (args.out or Path('results/trend_pullback') / stamp).resolve()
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
                cost_bps=COST,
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
        print(f'trend_pullback_study: {exc}', file=sys.stderr)
        return 3
    except MemoryError:
        print('trend_pullback_study: memory allocation failed; scan aborted', file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        print(f'trend_pullback_study: error: {exc}', file=sys.stderr)
        return 2
