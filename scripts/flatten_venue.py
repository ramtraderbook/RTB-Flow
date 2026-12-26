#!/usr/bin/env python3
"""Operator tool: show or flatten the Binance USD-M Futures venue position.

Thin wrapper; the logic lives in
``backend_nautilus/live/venue_flatten.py``.

Default is testnet and read-only. Flattening needs an explicit confirmation
(typed, or ``--confirm FLATTEN-<SYMBOL>`` for scripts); mainnet needs
``--mainnet`` plus its own confirmation text.
"""
from __future__ import annotations

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend_nautilus.live.venue_flatten import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
