"""Offline deterministic audit of raw backtest inputs."""
import argparse
import json
import sys
from pathlib import Path

# Allow invocation by path from any working directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend_nautilus.audit.tape_integrity import audit_inputs


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', required=True)
    parser.add_argument('--symbol', default='btcusdt')
    parser.add_argument('--from', dest='date_from', required=True)
    parser.add_argument('--to', dest='date_to', required=True)
    parser.add_argument('--l2', action='store_true')
    parser.add_argument('--output', required=True)
    args = parser.parse_args(argv)
    root = Path(args.data_dir).resolve()
    output = Path(args.output).resolve()
    if not root.is_dir() or not args.symbol or Path(args.symbol).name != args.symbol or args.symbol in ('.', '..'):
        parser.error('data directory or symbol is invalid')
    if output == root or root in output.parents:
        parser.error('output must be outside the data directory')
    try:
        quality, manifest = audit_inputs(root, args.symbol, args.date_from, args.date_to, args.l2)
    except ValueError as exc:
        parser.error(str(exc))
    output.mkdir(parents=True, exist_ok=True)
    for name, value in (('data_quality.json', quality), ('source_manifest.json', manifest)):
        (output / name).write_text(json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + '\n', encoding='utf-8', newline='\n')
    return {'PASS': 0, 'FAIL': 1, 'UNKNOWN': 3}[quality['status']]


if __name__ == '__main__':
    sys.exit(main())
