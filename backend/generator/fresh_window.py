"""Content-bound selector for bounded Validate Fresh."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

SELECTOR = "screening-signal-trailing-7d/v1"
HOLDOUT_SELECTOR = "admission-holdout-7d/v1"


def split_design_holdout_window(start: date, end: date) -> tuple[tuple[date, date], tuple[date, date]]:
    """Split inclusive requested dates into design and seven-day holdout windows."""
    holdout_start = end - timedelta(days=6)
    design_end = holdout_start - timedelta(days=1)
    if (design_end - start).days + 1 < 14:
        raise ValueError("La ventana de diseño debe contener al menos 14 días")
    return (start, design_end), (holdout_start, end)


def _hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def select_fixed_holdout_window(
    *, ledger: dict[str, Any], holdout: dict[str, str],
    coverage_start: date, coverage_exclusive_end: date,
) -> dict[str, Any]:
    """Seal the admission-owned inclusive holdout as an exclusive Replay interval."""
    start = date.fromisoformat(holdout["date_from"])
    end = date.fromisoformat(holdout["date_to"]) + timedelta(days=1)
    if end - start != timedelta(days=7):
        raise ValueError("holdout must contain exactly seven days")
    if coverage_start > start or coverage_exclusive_end < end:
        raise ValueError("authoritative raw coverage does not cover selected window")
    observations = ledger.get("observations")
    if not isinstance(observations, list) or not observations:
        raise ValueError("accepted signal ledger is empty")
    sealed = {
        "schema_version": "1.0", "selector": HOLDOUT_SELECTOR,
        "date_from": start.isoformat(), "date_to": end.isoformat(),
        "ledger_sha256": ledger.get("ledger_sha256") or _hash(ledger),
        "coverage_from": coverage_start.isoformat(),
        "coverage_to": coverage_exclusive_end.isoformat(),
    }
    sealed["sealed_window_sha256"] = _hash(sealed)
    return sealed


def verify_fixed_holdout_window(
    sealed: dict[str, Any], ledger: dict[str, Any], *, holdout: dict[str, str],
    coverage_start: date, coverage_exclusive_end: date,
) -> bool:
    expected = select_fixed_holdout_window(
        ledger=ledger, holdout=holdout, coverage_start=coverage_start,
        coverage_exclusive_end=coverage_exclusive_end,
    )
    if sealed != expected:
        raise ValueError("sealed holdout window mismatch")
    return True


def select_bounded_fresh_window(
    *,
    ledger: dict[str, Any],
    is_start: date,
    is_exclusive_end: date,
    coverage_start: date,
    coverage_exclusive_end: date,
) -> dict[str, Any]:
    observations = ledger.get("observations")
    if not isinstance(observations, list) or not observations:
        raise ValueError("accepted signal ledger is empty")
    ordered = sorted(observations, key=lambda row: int(row["timestamp_ms"]))
    anchor_ms = int(ordered[-1]["timestamp_ms"])
    try:
        anchor = datetime.fromtimestamp(anchor_ms / 1000, tz=timezone.utc)
    except (OSError, OverflowError) as exc:
        raise ValueError("signal timestamp is outside the supported range") from exc
    anchor_day = anchor.date()
    if not (is_start <= anchor_day < is_exclusive_end):
        raise ValueError("accepted signal is outside IS")
    end = anchor_day + timedelta(days=1)
    start = end - timedelta(days=7)
    if start < is_start or end > is_exclusive_end:
        raise ValueError("selected Fresh interval must contain exactly seven IS days")
    if coverage_start > start or coverage_exclusive_end < end:
        raise ValueError("authoritative raw coverage does not cover selected window")
    sealed = {
        "schema_version": "1.0",
        "selector": SELECTOR,
        "date_from": start.isoformat(),
        "date_to": end.isoformat(),
        "anchor_timestamp_ms": anchor_ms,
        "ledger_sha256": ledger.get("ledger_sha256") or _hash(ledger),
        "is_from": is_start.isoformat(),
        "is_to": is_exclusive_end.isoformat(),
        "coverage_from": coverage_start.isoformat(),
        "coverage_to": coverage_exclusive_end.isoformat(),
    }
    sealed["sealed_window_sha256"] = _hash(sealed)
    return sealed


def verify_sealed_window(
    sealed: dict[str, Any],
    ledger: dict[str, Any],
    *,
    is_start: date,
    is_exclusive_end: date,
    coverage_start: date,
    coverage_exclusive_end: date,
) -> bool:
    supplied = sealed.get("sealed_window_sha256")
    body = {
        key: value for key, value in sealed.items() if key != "sealed_window_sha256"
    }
    if supplied != _hash(body) or sealed.get("selector") != SELECTOR:
        raise ValueError("sealed Fresh window hash mismatch")
    expected_ledger = ledger.get("ledger_sha256") or _hash(ledger)
    if sealed.get("ledger_sha256") != expected_ledger:
        raise ValueError("sealed Fresh ledger mismatch")
    observations = ledger.get("observations")
    if not isinstance(observations, list) or not observations:
        raise ValueError("accepted signal ledger is empty")
    anchor_ms = max(int(row["timestamp_ms"]) for row in observations)
    if int(sealed["anchor_timestamp_ms"]) != anchor_ms:
        raise ValueError("sealed Fresh anchor mismatch")
    selected_from = date.fromisoformat(str(sealed["date_from"]))
    selected_to = date.fromisoformat(str(sealed["date_to"]))
    is_from = date.fromisoformat(str(sealed["is_from"]))
    is_to = date.fromisoformat(str(sealed["is_to"]))
    coverage_from = date.fromisoformat(str(sealed["coverage_from"]))
    coverage_to = date.fromisoformat(str(sealed["coverage_to"]))
    if (is_from, is_to) != (is_start, is_exclusive_end):
        raise ValueError("sealed Fresh IS authority mismatch")
    if (coverage_from, coverage_to) != (
        coverage_start,
        coverage_exclusive_end,
    ):
        raise ValueError("sealed Fresh coverage authority mismatch")
    if selected_to - selected_from != timedelta(days=7):
        raise ValueError("sealed Fresh rule requires exactly seven days")
    try:
        anchor_day = datetime.fromtimestamp(anchor_ms / 1000, tz=timezone.utc).date()
    except (OSError, OverflowError) as exc:
        raise ValueError("signal timestamp is outside the supported range") from exc
    if selected_to != anchor_day + timedelta(days=1):
        raise ValueError("sealed Fresh rule does not trail the latest signal")
    if not (is_from <= selected_from < selected_to <= is_to):
        raise ValueError("sealed Fresh window is outside IS authority")
    if coverage_from > selected_from or coverage_to < selected_to:
        raise ValueError("sealed Fresh coverage does not cover selected window")
    return True
