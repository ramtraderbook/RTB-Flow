"""Run the offline synthetic LLM generator benchmark."""
from __future__ import annotations

import argparse
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Evaluate scripted generator responses offline.')
    parser.add_argument('--output', required=True, help='Output directory (never under data/)')
    parser.add_argument('--split', choices=('all', 'dev', 'eval', 'holdout'), default='all')
    parser.add_argument('--real-api', action='store_true', help='Reserved; real API mode is unavailable')
    parser.add_argument('--max-budget-usd', type=float, help='Required for the reserved real API mode')
    args = parser.parse_args(argv)
    if args.real_api:
        if args.max_budget_usd is None or not math.isfinite(args.max_budget_usd) or args.max_budget_usd <= 0:
            print('error: --real-api requires --max-budget-usd > 0', file=sys.stderr)
        else:
            print('real API mode not implemented in M5a', file=sys.stderr)
        return 2
    output = Path(args.output).resolve()
    data = (ROOT / 'data').resolve()
    if output == data or data in output.parents:
        print('error: output under data/ is forbidden', file=sys.stderr)
        return 2
    from backend.generator.evals.dataset import load_cases
    from backend.generator.evals.runner import run_benchmark
    cases = load_cases()
    if args.split != 'all':
        cases = [case for case in cases if case.split == args.split]
    run_benchmark(cases, output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
