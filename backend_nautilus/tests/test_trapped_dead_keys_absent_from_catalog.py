"""Trapped dead-key catalog hygiene (finding #5, Slice 2.2).

trapped_{longs,shorts}_count_pct_{4h,1D}, trapped_volume_pct_{4h,1D} and
trapped_severity_{4h,1D} (8 keys) are permanently None because there is no 4h/1D
snapshot history (TRAPPED_SNAPSHOT_HISTORY = {"5m","15m","1h"} only). They must
NOT be advertised in the LLM semantic catalog, while the 5m/15m/1h percentile
variants and the base active flags stay.
"""
from __future__ import annotations

from backend.signals.semantic_validator import load_semantic_catalog

DEAD_KEYS = [
    "trapped_longs_count_pct_4h",
    "trapped_shorts_count_pct_4h",
    "trapped_volume_pct_4h",
    "trapped_severity_4h",
    "trapped_longs_count_pct_1D",
    "trapped_shorts_count_pct_1D",
    "trapped_volume_pct_1D",
    "trapped_severity_1D",
]

LIVE_KEYS = [
    "trapped_severity_1h",       # 5m/15m/1h percentile variant populates after >=5 snapshots
    "trapped_volume_pct_1h",
    "trapped_longs_active_4h",   # base active flag is live
    "trapped_shorts_active_1D",
]


def test_dead_trapped_4h_1d_keys_absent_from_catalog() -> None:
    catalog = load_semantic_catalog()
    present = [k for k in DEAD_KEYS if k in catalog]
    assert present == [], f"Dead trapped 4h/1D keys still advertised: {present}"


def test_live_trapped_keys_retained() -> None:
    catalog = load_semantic_catalog()
    missing = [k for k in LIVE_KEYS if k not in catalog]
    assert missing == [], f"Live trapped keys wrongly removed: {missing}"
