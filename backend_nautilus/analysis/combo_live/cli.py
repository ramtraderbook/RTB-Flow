"""Command line entry point for the BTC combo one-shot live logger."""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path
import sys

from .commands import (
    evaluate_command, health_command, init_command, run_command,
    status_command, verify_command,
)
from .models import (
    DEFAULT_DATA_DIR, DEFAULT_RESEARCH_ROOT, DEFAULT_STATE_DIR, LiveConfig,
    StoredPaths,
)
from .parity import parity_command


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f'invalid date {value!r}; expected YYYY-MM-DD') from None


_COMMON_DEFAULTS = {
    'state_dir': DEFAULT_STATE_DIR,
    'data_dir': DEFAULT_DATA_DIR,
    'extra_klines_dir': DEFAULT_RESEARCH_ROOT / 'klines_1m',
    'metrics_file': DEFAULT_RESEARCH_ROOT / 'futures_metrics_5m.parquet',
    'funding_file': DEFAULT_RESEARCH_ROOT / 'funding_rates_2020_2026.json',
    'premium_file': DEFAULT_RESEARCH_ROOT / 'premium_index_1h.parquet',
    'spot_1h_file': DEFAULT_RESEARCH_ROOT / 'spot_klines_1h.parquet',
    'spot_prehistory_dir': DEFAULT_RESEARCH_ROOT / 'spot_klines_1m_grid',
    'external_dir': DEFAULT_RESEARCH_ROOT / 'external',
}


def _common_parent(*, paths: bool) -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        '--state-dir', type=Path, default=argparse.SUPPRESS,
        help=f'State directory for records/history/lock (default: '
             f'{DEFAULT_STATE_DIR}).')
    if paths:
        common.add_argument(
            '--data-dir', type=Path, default=argparse.SUPPRESS,
            help='Read-only data root containing btcusdt/.')
        common.add_argument(
            '--extra-klines-dir', type=Path, default=argparse.SUPPRESS,
            help='Read-only older 1m klines directory.')
        common.add_argument(
            '--metrics-file', type=Path, default=argparse.SUPPRESS,
            help='Read-only futures metrics 5m Parquet.')
        common.add_argument(
            '--funding-file', type=Path, default=argparse.SUPPRESS,
            help='Read-only funding JSON [timestamp_ms, rate].')
        common.add_argument(
            '--premium-file', type=Path, default=argparse.SUPPRESS,
            help='Read-only premium index 1h Parquet.')
        common.add_argument(
            '--spot-1h-file', type=Path, default=argparse.SUPPRESS,
            help='Read-only spot 1h klines Parquet.')
        common.add_argument(
            '--spot-prehistory-dir', type=Path, default=argparse.SUPPRESS,
            help='Read-only spot 1m prehistory directory.')
        common.add_argument(
            '--external-dir', type=Path, default=argparse.SUPPRESS,
            help='Read-only external study input directory.')
    return common


def _paths_from_args(args) -> StoredPaths:
    return StoredPaths(
        data_dir=Path(args.data_dir),
        extra_klines_dir=Path(args.extra_klines_dir),
        metrics_file=Path(args.metrics_file),
        funding_file=Path(args.funding_file),
        premium_file=Path(args.premium_file),
        spot_1h_file=Path(args.spot_1h_file),
        spot_prehistory_dir=Path(args.spot_prehistory_dir),
        external_dir=Path(args.external_dir),
    )


def _lower_priority_if_requested(args) -> None:
    if getattr(args, 'low_priority', False):
        try:
            from backend_nautilus.analysis.edge_scan.safety import (
                lower_priority,
            )
            lower_priority()
        except Exception:
            pass


def cli_main(argv=None) -> int:
    root_common = _common_parent(paths=True)
    parser = argparse.ArgumentParser(
        prog='combo_live_logger.py',
        parents=[root_common],
        description='One-shot BTC combo virtual live logger (research only). '
                    'No orders, no API keys, no credentials; writes only '
                    'inside --state-dir.')
    sub = parser.add_subparsers(dest='command', required=True)

    p_init = sub.add_parser('init', help='Build compact local history.',
                            parents=[_common_parent(paths=True)])
    p_init.add_argument('--history-days', type=int, default=200)
    p_init.add_argument('--low-priority', action='store_true')

    p_run = sub.add_parser('run', help='Top up and record current T.',
                           parents=[_common_parent(paths=False)])
    p_run.add_argument('--low-priority', action='store_true')

    sub.add_parser('status', help='Read-only human summary.',
                   parents=[_common_parent(paths=False)])

    sub.add_parser('verify', help='Verify append-only hash chain.',
                   parents=[_common_parent(paths=False)])

    sub.add_parser('health', help='Read-only health check (exit 3 on fail).',
                   parents=[_common_parent(paths=False)])

    p_eval = sub.add_parser('evaluate',
                            help='S8 live evidence evaluation.',
                            parents=[_common_parent(paths=False)])
    p_eval.add_argument('--descriptive', action='store_true',
                        help='Print interim numbers labelled not usable for '
                             'decisions (never changes anything).')
    p_eval.add_argument('--draws', type=int, default=10_000)
    p_eval.add_argument('--seed', type=int, default=12_345)

    p_parity = sub.add_parser(
        'parity', help='Compare live path vs combo_study batch signals.',
        parents=[_common_parent(paths=True)])
    p_parity.add_argument('--from', dest='from_day', required=True,
                          type=_parse_date, metavar='YYYY-MM-DD')
    p_parity.add_argument('--to', dest='to_day', required=True,
                          type=_parse_date, metavar='YYYY-MM-DD')

    args = parser.parse_args(argv)
    for name, default in _COMMON_DEFAULTS.items():
        if not hasattr(args, name):
            setattr(args, name, default)
    _lower_priority_if_requested(args)
    if args.command == 'init':
        if args.history_days < 180:
            print('combo_live init: error: --history-days must be >= 180',
                  file=sys.stderr)
            return 2
        config = LiveConfig(history_days=int(args.history_days))
        return init_command(_paths_from_args(args), args.state_dir,
                            config=config)
    if args.command == 'run':
        return run_command(args.state_dir)
    if args.command == 'status':
        return status_command(args.state_dir)
    if args.command == 'verify':
        return verify_command(args.state_dir)
    if args.command == 'health':
        return health_command(args.state_dir)
    if args.command == 'evaluate':
        if args.draws < 1 or args.seed < 0:
            print('combo_live evaluate: error: invalid draws/seed',
                  file=sys.stderr)
            return 2
        return evaluate_command(args.state_dir, descriptive=args.descriptive,
                                draws=args.draws, seed=args.seed)
    if args.command == 'parity':
        try:
            return parity_command(_paths_from_args(args), args.from_day,
                                  args.to_day)
        except Exception as exc:
            print(f'combo_live parity: error: {exc}', file=sys.stderr)
            return 2
    return 2


if __name__ == '__main__':
    raise SystemExit(cli_main())
