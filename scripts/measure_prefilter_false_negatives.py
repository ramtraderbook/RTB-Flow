#!/usr/bin/env python
"""Measure Cribado financial-prefilter false negatives offline."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend_nautilus.analysis.prefilter_false_negatives import measure, replay_subprocess


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True, help='Generator SQLite database (read-only)')
    parser.add_argument('--sample', required=True, type=int, help='Maximum sampled candidates')
    parser.add_argument('--seed', required=True, type=int, help='Deterministic sampling seed')
    parser.add_argument('--runs', nargs='+', help='Optional run IDs')
    parser.add_argument('--output', required=True, help='Explicit JSON report path outside data/results')
    parser.add_argument('--data-dir', required=True, help='Historical input directory')
    args = parser.parse_args(argv)
    try:
        out = Path(args.output).resolve()
        db = Path(args.db).resolve()
        data = Path(args.data_dir).resolve()
        forbidden = [ROOT / 'data', ROOT / 'results', data]
        if out == db or any(out == p.resolve() or p.resolve() in out.parents for p in forbidden):
            raise ValueError('output must not be the database or inside data/results')
        if not data.is_dir():
            raise ValueError('data directory does not exist')
        report = measure(db, args.sample, args.seed, lambda c: replay_subprocess(c, data), args.runs)
        out.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
