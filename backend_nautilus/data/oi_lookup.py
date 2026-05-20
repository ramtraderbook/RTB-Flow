"""OILookup — byte-exact replica of replay.py OI lookup dict construction.

Replicates lines 730-739 (dict construction) and lines 1391-1392 (get logic)
from backend/backtest/replay.py. Any change to the master must be mirrored here.

Usage:
    lookup = OILookup(data_dir)
    oi_val = lookup.get(period_start_ms)  # 5m-snapped, default 0.0
"""
from __future__ import annotations

import os
from pathlib import Path

import pandas as pd


class OILookup:
    """Byte-exact replica of replay.py oi_lookup dict + _get_oi_for_period lookup.

    Construction (replay.py:730-739):
        oi_dir = os.path.join(data_dir, symbol.lower(), "oi_history")
        for fname in sorted(os.listdir(oi_dir)):
            if fname.endswith(".parquet"):
                try:
                    df_oi = pd.read_parquet(...)
                    for row in df_oi.itertuples(index=False):
                        oi_lookup[int(row.timestamp)] = float(row.sum_open_interest)
                except Exception:
                    pass

    Lookup (replay.py:1391-1392):
        snap_ms = (period_start_ms // 300_000) * 300_000
        oi_current = oi_lookup.get(snap_ms, 0.0)
    """

    def __init__(self, data_dir: str | Path, symbol: str = "btcusdt") -> None:
        self.map: dict[int, float] = {}
        oi_dir = os.path.join(str(data_dir), symbol.lower(), "oi_history")
        if os.path.isdir(oi_dir):
            for fname in sorted(os.listdir(oi_dir)):
                if fname.endswith(".parquet"):
                    try:
                        df_oi = pd.read_parquet(os.path.join(oi_dir, fname))
                        for row in df_oi.itertuples(index=False):
                            self.map[int(row.timestamp)] = float(row.sum_open_interest)
                    except Exception:
                        pass

    def get(self, period_start_ms: int) -> float:
        """Return OI for the 5-minute period containing period_start_ms.

        Snapping: floor to nearest 5m boundary (identical to replay.py:1391-1392).
        Returns 0.0 if not found (identical to dict.get default).
        """
        snap_ms = (period_start_ms // 300_000) * 300_000
        return self.map.get(snap_ms, 0.0)
