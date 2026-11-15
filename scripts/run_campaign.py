"""Explicit library intake; no campaign execution or approval."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend_nautilus.campaign.errors import CampaignError
from backend_nautilus.campaign.intake import prepare, persist


def main():
    parser = argparse.ArgumentParser(description='Campaign library intake (not execution or approval).')
    commands = parser.add_subparsers(dest='command', required=True)
    intake = commands.add_parser('import-yaml', description=(
        'Registers a library request only; does not create or advance a Campaign, '
        'mint, evaluate, or grant approval.'))
    for option in ('yaml', 'expected-sha256', 'strategy-id', 'brief', 'db'):
        intake.add_argument('--' + option, required=True)
    args = parser.parse_args()
    try:
        yaml_bytes = Path(args.yaml).read_bytes()
        brief_bytes = Path(args.brief).read_bytes()
        brief = prepare(args.strategy_id, yaml_bytes, args.expected_sha256, brief_bytes)
        result = persist(args.db, args.strategy_id, yaml_bytes, args.expected_sha256, brief)
    except (OSError, ValueError, TypeError, RuntimeError, CampaignError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
