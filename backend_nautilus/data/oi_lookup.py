"""OILookup — OI history lookup with graceful degradation on missing data.

Originally a byte-exact replica of replay.py OI lookup dict construction
(lines 730-739) and lookup logic (lines 1391-1392). The retired legacy
`replay.py` is NOT replicated for the miss case anymore: `dict.get(snap_ms, 0.0)`
fabricated an impossible value (BTC perp OI is never 0.0) whenever OI data was
missing (pre-2026-02-13, or any gap). That produced false "OI collapsed -100%"
/ pinned-percentile signals downstream. Per the data-layer-audit fix (FIX A/G1),
`get()` now returns `None` on miss so consumers can explicitly SKIP the period
instead of doing arithmetic on a fabricated 0.0. Map construction (dict of
snap_ms -> oi) is UNCHANGED and stays byte-exact with the legacy construction.

Usage:
    lookup = OILookup(data_dir)
    oi_val = lookup.get(period_start_ms)  # 5m-snapped; None if no data for that period
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)


class OILookup:
    """OI history lookup: byte-exact map construction, graceful-degradation get().

    Construction (replay.py:730-739, unchanged):
        oi_dir = os.path.join(data_dir, symbol.lower(), "oi_history")
        for fname in sorted(os.listdir(oi_dir)):
            if fname.endswith(".parquet"):
                try:
                    df_oi = pd.read_parquet(...)
                    for row in df_oi.itertuples(index=False):
                        oi_lookup[int(row.timestamp)] = float(row.sum_open_interest)
                except Exception:
                    pass

    FIX C (G4): accepts both `sum_open_interest` (snake_case) and
    `sumOpenInterest` (camelCase) column names — `data_loader.py`'s
    `_AVAILABILITY_SCHEMA_COLUMNS["oi_history"]` explicitly declares both as
    valid, so silently dropping camelCase files (via the old blanket
    `except Exception: pass`) meant an entire day of OI data could vanish
    without any signal. Per-file read failures are now logged as a WARNING
    (with filename + exception) instead of swallowed — a single bad file must
    never abort the whole build.

    Lookup (replay.py:1391-1392, LEGACY reference only — this is what the
    retired legacy code used to do, NOT current behavior):
        snap_ms = (period_start_ms // 300_000) * 300_000
        oi_current = oi_lookup.get(snap_ms, 0.0)

    That `, 0.0)` default is the fabricated-zero bug FIX A/G1 removed — see
    `get()` below for the current (graceful-degradation, returns None on
    miss) behavior.
    """

    def __init__(self, data_dir: str | Path, symbol: str = "btcusdt") -> None:
        self.map: dict[int, float] = {}
        oi_dir = os.path.join(str(data_dir), symbol.lower(), "oi_history")
        if os.path.isdir(oi_dir):
            for fname in sorted(os.listdir(oi_dir)):
                if fname.endswith(".parquet"):
                    fpath = os.path.join(oi_dir, fname)
                    try:
                        df_oi = pd.read_parquet(fpath)
                        columns = set(df_oi.columns)
                        if "sum_open_interest" in columns:
                            oi_col = "sum_open_interest"
                        elif "sumOpenInterest" in columns:
                            oi_col = "sumOpenInterest"
                        else:
                            logger.warning(
                                "OILookup: %s has neither 'sum_open_interest' nor "
                                "'sumOpenInterest' column — skipping file.",
                                fpath,
                            )
                            continue
                        for row in df_oi.itertuples(index=False):
                            self.map[int(row.timestamp)] = float(getattr(row, oi_col))
                    except Exception as exc:
                        logger.warning(
                            "OILookup: failed to read %s — skipping file. Error: %s",
                            fpath, exc,
                        )

    def get(self, period_start_ms: int) -> float | None:
        """Return OI for the 5-minute period containing period_start_ms.

        Snapping: floor to nearest 5m boundary (identical to replay.py:1391-1392).

        Returns None if not found (graceful degradation — FIX A/G1). Callers
        MUST treat None as "no OI data for this period" and skip, never
        perform arithmetic on it. The retired legacy `.get(snap_ms, 0.0)`
        default is intentionally NOT replicated: fabricating 0.0 for a
        never-zero real-world quantity (BTC perp OI) produces false signals
        (e.g. "OI collapsed -100%", pinned percentiles) whenever OI data is
        missing (pre-2026-02-13, or any recording gap).
        """
        snap_ms = (period_start_ms // 300_000) * 300_000
        return self.map.get(snap_ms)
