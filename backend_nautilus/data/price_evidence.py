"""Authoritative raw-Parquet price envelopes for execution preflight."""

from __future__ import annotations

import errno
import hashlib
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from backend_nautilus.execution.economics import canonical_hash


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _days(start: date, end: date):
    day = start
    while day < end:
        yield day
        day += timedelta(days=1)


def build_price_evidence(
    data_root: str | Path,
    *,
    symbol: str,
    date_from: date,
    date_to: date,
    expected_yaml_sha256: str,
    required_days: int | None = None,
) -> dict[str, Any]:
    root = Path(data_root).resolve(strict=True)
    if date_from >= date_to or len(expected_yaml_sha256) != 64:
        raise ValueError("invalid price-evidence binding")
    if required_days is not None and (required_days < 1 or (date_to - date_from).days != required_days):
        raise ValueError(f"price evidence must cover exactly {required_days} days")
    files: list[dict[str, str]] = []
    minima: list[float] = []
    maxima: list[float] = []
    for day in _days(date_from, date_to):
        matches = []
        unresolvable = []
        for path in root.rglob(f"*{day.isoformat()}*.parquet"):
            if path.is_file():
                matches.append(path)
            elif path.is_symlink() and not path.exists():
                unresolvable.append(path)
        if not matches and unresolvable:
            # The day's only candidates are looping or dangling links: a
            # filesystem condition, not a missing day. Report it as an OSError
            # so callers can retry it; beside a real file such links are ignored.
            raise OSError(errno.ELOOP, f"unresolvable symlink in authoritative raw coverage: {unresolvable[0]}")
        matches.sort()
        if not matches:
            raise ValueError(
                f"authoritative raw coverage missing day {day.isoformat()}"
            )
        found_rows = False
        for path in matches:
            frame = pd.read_parquet(path, columns=["timestamp", "price"])
            if frame.empty:
                continue
            ts = pd.to_numeric(frame["timestamp"], errors="coerce")
            prices = pd.to_numeric(frame["price"], errors="coerce")
            day_start = pd.Timestamp(day, tz="UTC").timestamp() * 1000
            day_end = day_start + 86_400_000
            selected = prices[(ts >= day_start) & (ts < day_end)].dropna()
            if selected.empty:
                continue
            if (selected <= 0).any():
                raise ValueError(
                    "authoritative price data contains non-positive prices"
                )
            found_rows = True
            minima.append(float(selected.min()))
            maxima.append(float(selected.max()))
            files.append(
                {"path": path.relative_to(root).as_posix(), "sha256": _file_hash(path)}
            )
        if not found_rows:
            raise ValueError(
                f"authoritative raw coverage has no rows for {day.isoformat()}"
            )
    receipt: dict[str, Any] = {
        "schema_version": "1.0",
        "source": "raw-aggtrades-parquet/v1",
        "symbol": symbol,
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "yaml_sha256": expected_yaml_sha256,
        "min_price": str(min(minima)),
        "max_price": str(max(maxima)),
        "files": files,
    }
    receipt["evidence_sha256"] = canonical_hash(receipt)
    return receipt


def verify_price_evidence(
    receipt: dict[str, Any],
    data_root: str | Path,
    *,
    expected_yaml_sha256: str,
    required_days: int | None = None,
) -> bool:
    supplied = receipt.get("evidence_sha256")
    body = {key: value for key, value in receipt.items() if key != "evidence_sha256"}
    if (
        supplied != canonical_hash(body)
        or body.get("yaml_sha256") != expected_yaml_sha256
    ):
        raise ValueError("price evidence binding mismatch")
    root = Path(data_root).resolve(strict=True)
    for item in body.get("files", []):
        path = (root / item["path"]).resolve(strict=True)
        if root not in path.parents or _file_hash(path) != item["sha256"]:
            raise ValueError("price evidence file hash mismatch")
    replayed = build_price_evidence(
        root,
        symbol=body["symbol"],
        date_from=date.fromisoformat(body["date_from"]),
        date_to=date.fromisoformat(body["date_to"]),
        expected_yaml_sha256=expected_yaml_sha256,
        required_days=required_days,
    )
    if replayed != receipt:
        raise ValueError("price evidence is not independently reproducible")
    return True
