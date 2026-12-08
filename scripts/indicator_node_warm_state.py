"""Build and inspect offline indicator-node warm checkpoints."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', default=str(ROOT / 'data'))
    parser.add_argument('--out-dir', default=str(ROOT / 'data/indicator_node_state'))
    sub = parser.add_subparsers(dest='command', required=True)
    boot = sub.add_parser('bootstrap')
    boot.add_argument('--end-day', required=True)
    boot.add_argument('--warmup-days', type=int, default=60)
    sub.add_parser('extend')
    sub.add_parser('status')
    args = parser.parse_args()
    from backend_nautilus.live.warm_checkpoint import bootstrap, extend, load_latest, _identity
    if args.command == 'bootstrap':
        bootstrap(args.data_dir, args.out_dir, args.end_day, args.warmup_days)
    elif args.command == 'extend':
        extend(args.data_dir, args.out_dir)
    else:
        files = list(Path(args.out_dir).glob('warm_*.ckpt'))
        print(f'checkpoints: {len(files)}; bytes: {sum(p.stat().st_size for p in files)}')
        if files:
            _, manifest = load_latest(args.out_dir, _identity())
            print('latest:', manifest['end_day'])


if __name__ == '__main__':
    main()
