"""Inspect and verify observational source manifests."""
import argparse
import datetime as dt
import json
import os
import tempfile
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend_nautilus.data.source_manifest import build_source_manifest, build_dataset_manifest, verify_manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description='Inspect sources or verify source bytes; no cache gating.')
    subs = parser.add_subparsers(dest='command', required=True)
    inspect = subs.add_parser('inspect', help='Write a source manifest outside the data directory')
    for option in ('data-dir', 'symbol', 'feed', 'from', 'to', 'out'):
        inspect.add_argument('--' + option, required=True)
    verify = subs.add_parser('verify', help='Rehash and verify a manifest')
    verify.add_argument('--manifest', required=True)
    verify.add_argument('--data-dir', required=True)
    verify.add_argument('--profile', choices=['cache_build'])
    try:
        args = parser.parse_args(argv)
        root = Path(args.data_dir).resolve()
        if args.command == 'verify':
            try:
                manifest = json.loads(Path(args.manifest).read_text(encoding='utf-8'))
            except json.JSONDecodeError:
                print('manifest integrity failure: invalid JSON', file=sys.stderr)
                return 1
            result = verify_manifest(manifest, root, profile=args.profile)
        else:
            out = Path(args.out).resolve()
            if out.is_relative_to(root):
                raise ValueError('output must be outside data directory')
            if out.exists() and out.stat().st_nlink > 1:
                raise ValueError('output must not have multiple hard links')
            start = dt.date.fromisoformat(getattr(args, 'from'))
            end = dt.date.fromisoformat(args.to)
            if end < start or args.feed not in ('aggTrades', 'klines_1m', 'oi_history', 'liquidations', 'net_positions', 'funding_rate') or not args.symbol.isalnum():
                raise ValueError('invalid range, feed or symbol')
            base = root / args.symbol.lower() / args.feed
            days = [start + dt.timedelta(days=i) for i in range((end-start).days+1)]
            entries = [build_source_manifest(base / (d.isoformat() + '.parquet'), feed=args.feed, symbol=args.symbol, utc_day=d.isoformat(), data_root=root) for d in days] if args.feed != 'funding_rate' else [build_source_manifest(base / 'funding_rates.json', feed=args.feed, symbol=args.symbol, utc_day=None, data_root=root)]
            inventory = {'symbol': args.symbol, 'feeds': [args.feed], 'days': [d.isoformat() for d in days] if args.feed != 'funding_rate' else [None]}
            manifest = build_dataset_manifest(entries, inventory)
            result = verify_manifest(manifest, root)
            out.parent.mkdir(parents=True, exist_ok=True)
            temp_name = None
            try:
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=out.parent, delete=False) as temp:
                    temp_name = temp.name
                    json.dump(manifest, temp, indent=2)
                os.replace(temp_name, out)
            finally:
                if temp_name is not None and os.path.exists(temp_name):
                    os.unlink(temp_name)
        print(json.dumps(result))
        return 0 if result['status'] == 'CERTIFIED_SOURCE' else 1
    except SystemExit as exc:
        return int(exc.code)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
