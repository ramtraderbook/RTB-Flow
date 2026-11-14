#!/usr/bin/env python3
"""Fresh Replay lookahead audit: evidence, not proof."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.analysis.lookahead_audit import audit


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Audit entry signals using truncated fresh replays; evidence, not proof.')
    strategies = parser.add_mutually_exclusive_group(required=True)
    strategies.add_argument('--strategy', help='Strategy name in backend/signals/strategies')
    strategies.add_argument('--yaml', type=Path, help='Candidate YAML path')
    parser.add_argument('--from', dest='start', required=True, help='First UTC date, YYYY-MM-DD')
    parser.add_argument('--to', dest='end', required=True, help='Last UTC date, inclusive, YYYY-MM-DD')
    parser.add_argument('--data-dir', type=Path, required=True, help='Historical data root')
    parser.add_argument('--cutoffs', type=int, default=3, help='Number of deterministic cutoffs (default: 3)')
    parser.add_argument('--output', type=Path, required=True, help='JSON report path outside input data and repository data/results' )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    error_output = None
    try:
        output = args.output.resolve()
        if any(output == root or root in output.parents for root in
               ((ROOT / 'data').resolve(), (ROOT / 'results').resolve())):
            raise ValueError('output must be outside repository data/results')
        if args.cutoffs < 1 or date.fromisoformat(args.end) < date.fromisoformat(args.start):
            raise ValueError('invalid date window or cutoff count')
        if args.strategy:
            if Path(args.strategy).name != args.strategy or args.strategy in ('.', '..'):
                raise ValueError('invalid strategy name')
            strategy = ROOT / 'backend/signals/strategies' / (args.strategy + '.yaml')
        else:
            strategy = args.yaml
        strategy, data, output = strategy.resolve(), args.data_dir.resolve(), args.output.resolve()
        if output == data or data in output.parents or output == strategy:
            raise ValueError('output must be outside input data and must not overwrite the strategy')
        if not strategy.is_file() or strategy.suffix not in ('.yaml', '.yml') or not data.is_dir():
            raise ValueError('strategy YAML or data directory does not exist')
        error_output = output
        report = audit(strategy, args.start, args.end, data, args.cutoffs)
        output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        print(f"{report['status']}: {report['disclaimer']}")
        if report.get('first_divergence'):
            print(json.dumps(report['first_divergence']))
        print(f'Report: {output}')
        return 1 if report['status'] == 'divergence' else 0
    except Exception as exc:
        print(f'audit error: {exc}', file=sys.stderr)
        if error_output is not None:
            try:
                error_output.write_text(json.dumps({'status': 'error', 'message': str(exc),
                    'disclaimer': 'Evidence, not proof of absence of lookahead or leakage.'}, indent=2) + '\n', encoding='utf-8')
            except OSError as report_error:
                print(f'error writing report: {report_error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
