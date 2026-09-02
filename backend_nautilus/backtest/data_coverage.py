"""Deterministic filename coverage for Replay Nautilus raw historical feeds."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path


_RAW_FEEDS: tuple[str, ...] = ("aggTrades", "oi_history", "liquidations")


def _inclusive_dates(date_from: str, date_to: str) -> list[str]:
    start = date.fromisoformat(date_from)
    end = date.fromisoformat(date_to)
    if start > end:
        raise ValueError("date_from must be on or before date_to")
    dates: list[str] = []
    current = start
    while current <= end:
        dates.append(current.isoformat())
        current += timedelta(days=1)
    return dates


def historical_feed_coverage(
    data_root: str | Path,
    symbol: str,
    date_from: str,
    date_to: str,
) -> dict:
    """Return sorted requested/present/missing filename coverage for raw feeds.

    This inspects only canonical ``YYYY-MM-DD.parquet`` paths and never opens
    files, so it is deterministic and side-effect-free.
    """
    requested_dates = _inclusive_dates(date_from, date_to)
    root = Path(data_root) / symbol
    feeds: dict[str, dict[str, list[str]]] = {}
    present_by_feed: dict[str, set[str]] = {}
    for feed in _RAW_FEEDS:
        present = [
            day for day in requested_dates
            if (root / feed / f"{day}.parquet").is_file()
        ]
        present_by_feed[feed] = set(present)
        feeds[feed] = {
            "present_dates": present,
            "missing_dates": [day for day in requested_dates if day not in present_by_feed[feed]],
        }
    overlap = [
        day for day in requested_dates
        if all(day in present_by_feed[feed] for feed in _RAW_FEEDS)
    ]
    return {
        "requested_dates": requested_dates,
        "feeds": feeds,
        "three_way_overlap_dates": overlap,
    }
