"""Partial isolated timing harness; timing execution is deliberately disabled."""
import argparse
import json
import os
import re
import sys
from pathlib import Path


# Explicit selection: do not rely on an implicit all-slots switch.
SLOTS = ('vwap', 'ohlcv', 'bar_stats', 'general_accumulators', 'oi_tracker',
         'volume_profile', 'vwap_multiperiod', 'price_levels', 'funding',
         'net_positions', 'cvd', 'delta', 'changepoint', 'flow_ema',
         'aggressive', 'absorption', 'imbalance', 'trapped', 'sweep',
         'footprint', 'extras', 'velocity', 'level_rejection',
         'flow_confluence', 'oi_signals', 'liquidation', 'technical')


def compare_replay(off: Path, on: Path) -> None:
    """Compare all replay output, excluding only lane provenance from metrics."""
    for name in ('metrics', 'trades', 'equity'):
        values = []
        for directory in (off, on):
            try:
                value = json.loads((directory / f'{name}.json').read_text(encoding='utf-8'))
            except (OSError, ValueError) as exc:
                raise ValueError(f'{name} missing or invalid') from exc
            if name == 'metrics':
                if not isinstance(value, dict):
                    raise ValueError('metrics invalid')
                value.pop('indicator_engine', None)
            elif not isinstance(value, list):
                raise ValueError(f'{name} invalid')
            values.append(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False))
        if values[0] != values[1]:
            raise ValueError(f'{name} mismatch')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true', help='Print a deterministic plan without executing it')
    parser.add_argument('--run-id', default='dry-run-plan', help='Single safe name for the run target')
    args = parser.parse_args()
    if not args.dry_run:
        parser.exit(2, 'Harness incomplete: no timing or planned execution is available.\n')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', args.run_id):
        parser.error('invalid run-id')
    root = Path(__file__).resolve().parents[2]
    runs_root = root / 'results' / 'rust_engine' / 'engine_ab_runs'
    if runs_root.resolve() != runs_root:
        parser.error('run root must not resolve outside its expected path')
    run_dir = runs_root / args.run_id
    if os.path.lexists(run_dir):
        parser.error('run target already exists')
    data = str(root / 'results' / 'rust_engine' / 'pilot_input')
    runs = []
    for workload in ('replay', 'cache'):
        for index, lane in enumerate(('OFF', 'ON', 'ON', 'OFF'), 1):
            target = str(run_dir / f'{workload}-{index}-{lane.lower()}')
            script = 'run_backtest_nautilus.py' if workload == 'replay' else 'build_cache_nautilus.py'
            command = [str(Path(sys.executable).resolve()), str(root / 'scripts' / script)]
            if workload == 'replay':
                command += ['--strategy', '05142026_test_generator_manual_vah_position_only',
                            '--capital', '500', '--leverage', '5']
            command += ['--from', '2026-08-01', '--to', '2026-08-01', '--data-dir', data]
            if workload == 'replay':
                command += ['--execution-mode', 'nautilus_trade_fill', '--output', target]
            else:
                command += ['--workers', '1', '--no-checkpoint', '--cache-dir', target]
            runs.append({'workload': workload, 'lane': lane, 'command': command,
                         'env_set': {'RTB_NATIVE_ENGINE': ','.join(SLOTS)} if lane == 'ON' else {},
                         'env_unset': [] if lane == 'ON' else ['RTB_NATIVE_ENGINE']})
    print(json.dumps({'run_dir': str(run_dir), 'runs': runs}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
