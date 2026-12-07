"""Launch the loopback-only indicator node."""
import argparse
import os
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def make_parser():
    parser = argparse.ArgumentParser(description='Indicator-only market-data node')
    parser.add_argument('--port', type=int, default=int(os.environ.get('RTB_INDICATOR_NODE_PORT', '8002')))
    parser.add_argument('--symbol', default='BTCUSDT')
    parser.add_argument('--log-level', default='INFO')
    parser.add_argument('--warm-state-dir', default='data/indicator_node_state', help='directory containing warm checkpoints')
    parser.add_argument('--cold-start', action='store_true', help='explicitly start without a warm checkpoint')
    return parser


def main():
    from backend_nautilus.live.indicator_node import run
    args = make_parser().parse_args()
    if not args.cold_start:
        from backend_nautilus.live.warm_startup import require_safe_live_boundary
        require_safe_live_boundary()
    run(args.symbol, args.port, args.log_level)


if __name__ == '__main__':
    main()
