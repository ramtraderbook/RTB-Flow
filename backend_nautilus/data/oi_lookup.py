"""OILookup — OI history lookup with graceful degradation on missing data.

Originally a byte-exact replica of replay.py OI lookup dict construction
(lines 730-739) and lookup logic (lines 1391-1392). The retired legacy
`replay.py` is NOT replicated for the miss case anymore: `dict.get(snap_ms, 0.0)`
fabricated an impossible value (BTC perp OI is never 0.0) whenever OI data was
missing (pre-2026-02-13, or any gap). That produced false "OI collapsed -100%"
/ pinned-percentile signals downstream. Per the data-layer-audit fix (FIX A/G1),
`get()` now returns `None` on miss so consumers can explicitly SKIP the period
instead of doing arithmetic on a fabricated 0.0.

FIX 1 (data-layer re-audit, robustness): the map KEY is now snapped to the
5-minute boundary at build time (`(ts // 300_000) * 300_000`), matching the
snap applied to the QUERY in `get()`. With real OI parquet data (always
exactly 5m-aligned) this is a NO-OP — snapped key == raw key, byte-exact with
the legacy construction. It only changes behavior if a future OI parquet ever
contained a non-5m-aligned timestamp (API jitter, format change): without the
snap, every lookup for that period would silently miss (return None) even
though the sample was present, one bucket away from where `get()` looks.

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

# WU1 hardening: OILookup is instantiated once per actor per engine run
# (OITrackerActor, BarStatsActor, OISignalsActor — up to 3x per chunk build),
# and a multi-chunk Cribado build spins a fresh engine (and therefore fresh
# OILookup instances) per chunk. Without dedup, a build over a range with no
# OI data on disk would emit the same "OI dir absent" warning dozens/hundreds
# of times — real signal drowned in repeat-spam. This process-lifetime set
# ensures each distinct missing oi_dir path is warned about exactly ONCE per
# process (each multiprocessing worker process gets its own set, which is
# the correct granularity — still no per-instantiation spam within a worker).
_warned_missing_oi_dirs: set[str] = set()


class OILookup:
    """OI history lookup: 5m-snapped map construction, graceful-degradation get().

    Construction (replay.py:730-739 base, with an intentional deviation):
        oi_dir = os.path.join(data_dir, symbol.lower(), "oi_history")
        for fname in sorted(os.listdir(oi_dir)):
            if fname.endswith(".parquet"):
                try:
                    df_oi = pd.read_parquet(...)
                    for row in df_oi.itertuples(index=False):
                        key_ms = (int(row.timestamp) // 300_000) * 300_000
                        oi_lookup[key_ms] = float(row.sum_open_interest)
                except Exception:
                    pass

    FIX 1 (data-layer re-audit, robustness): unlike the retired legacy, the
    map key is snapped to the 5m boundary (matching the snap `get()` already
    applies to the query) instead of using the raw parquet timestamp
    verbatim. On real OI data — always exactly 5m-aligned — snapped key ==
    raw key, so this is byte-exact/no-op with the legacy construction. It
    only matters as a robustness net against a hypothetical future
    non-5m-aligned OI parquet, where it prevents a silent, avoidable miss.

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
        if not os.path.isdir(oi_dir):
            # WU1 hardening: previously silent — a missing OI dir degraded
            # every OI-dependent indicator to None with zero operator signal.
            # One-shot per distinct path per process (see _warned_missing_oi_dirs
            # docstring above) to avoid repeat-spam across chunk builds.
            if oi_dir not in _warned_missing_oi_dirs:
                _warned_missing_oi_dirs.add(oi_dir)
                logger.warning(
                    "OILookup: OI directory absent — OI-dependent indicators "
                    "will degrade to None for this build. oi_dir=%s "
                    "(re-download with scripts/download_history.py or accept "
                    "the None-degradation per CLAUDE.md OI limitations).",
                    oi_dir,
                )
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
                            # FIX 1: snap the key to the 5m boundary (no-op on
                            # real 5m-aligned data; robustness net if a future
                            # OI parquet is ever not exactly 5m-aligned).
                            key_ms = (int(row.timestamp) // 300_000) * 300_000
                            self.map[key_ms] = float(getattr(row, oi_col))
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
