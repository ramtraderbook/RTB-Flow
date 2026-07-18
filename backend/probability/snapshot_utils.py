"""Shared snapshot-reading helpers (Batch 5 extraction from
``events/detector.py``).

``Snapshot`` + tolerant OHLC extraction from a snapshot's ``values`` dict —
split out into their own module so ``features/session_structure.py`` (ON/IB/
gap windows) can share them WITHOUT a circular import: ``events/detector.py``
needs ``features/session_structure.py``'s window helpers for the new Study
A/C/D event types (Batch 5), and ``features/session_structure.py`` needs
these read helpers. Both import from here instead of from each other.

``events/detector.py`` re-exports these names (``from
backend.probability.snapshot_utils import ...``) so existing callers
(``outcomes/labels.py``, ``runner.py``) that do
``from backend.probability.events.detector import Snapshot,
read_snapshot_high_low`` keep working unchanged.

Pure stdlib — MUST NEVER import ``nautilus_trader`` (design.md §3).
"""
from __future__ import annotations

from typing import Any

Snapshot = tuple[int, dict[str, Any]]


def read_snapshot_high_low(values: dict[str, Any]) -> tuple[float | None, float | None]:
    """Extract ``(high, low)`` from a snapshot's ``ohlcv_5m_high``/
    ``ohlcv_5m_low`` — tolerant of missing/malformed values, never raises."""
    high = values.get("ohlcv_5m_high")
    low = values.get("ohlcv_5m_low")
    try:
        h = float(high) if high is not None else None
    except (TypeError, ValueError):
        h = None
    try:
        l = float(low) if low is not None else None
    except (TypeError, ValueError):
        l = None
    return h, l


def read_snapshot_open(values: dict[str, Any]) -> float | None:
    """Extract an opening price from a snapshot — prefers
    ``ohlcv_5m_open``, falls back to ``ohlcv_5m_close`` (some cache
    payloads may lack the open of the very first bar)."""
    for key in ("ohlcv_5m_open", "ohlcv_5m_close"):
        raw = values.get(key)
        if raw is not None:
            try:
                return float(raw)
            except (TypeError, ValueError):
                continue
    return None


def read_snapshot_close(values: dict[str, Any]) -> float | None:
    """Extract ``ohlcv_5m_close`` — tolerant, never raises."""
    raw = values.get("ohlcv_5m_close")
    try:
        return float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None
