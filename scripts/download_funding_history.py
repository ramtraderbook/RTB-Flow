#!/usr/bin/env python
"""Owner-run fetcher for Binance USDT-M funding-rate history (BTCUSDT).

Fetches ``/fapi/v1/fundingRate`` (public REST, paged 1000 rows/request),
snaps each ``fundingTime`` to the nearest 8h UTC grid point using PURE
INTEGER arithmetic (no float ``round()`` — R2-006), rejects any row whose
snap distance exceeds 5 seconds, and writes an idempotent-merge JSON table to
``data/btcusdt/funding_rate/funding_rates.json`` (gitignored — historical
market data, like aggTrades, not a small static schedule).

NOT part of CI. Run manually / on a schedule:

    python scripts/download_funding_history.py --from 2025-01-01

See openspec/changes/2026-07-12-nautilus-funding-settlement/design.md
"Downloader & Table Grid Contract" for the full derivation.

Snapping a timestamp is NOT interpolation — the rate value is stored
VERBATIM; no rate is ever fabricated for any window (Q3's no-interpolation
rule is untouched).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from typing import List, Optional, Tuple

import httpx

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from backend_nautilus.backtest.funding_rates import FUNDING_GRID_MS  # noqa: E402

logger = logging.getLogger("download_funding_history")

_GRID_MS = FUNDING_GRID_MS  # R2-002: single source of truth
_SNAP_TOLERANCE_MS = 5_000  # reject any row whose snap distance exceeds this
_SYMBOL = "BTCUSDT"
_ENDPOINT = "https://fapi.binance.com/fapi/v1/fundingRate"
_PAGE_LIMIT = 1000

_OUT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data", "btcusdt", "funding_rate", "funding_rates.json",
)


def _snap_to_grid(funding_time_ms: int) -> int:
    """Snap ``funding_time_ms`` to the nearest 8h-grid point.

    Pure integer arithmetic (R2-006 — no float ``round()``):
    ``((t + 14_400_000) // 28_800_000) * 28_800_000``
    (add half-window, floor-divide, scale back up).
    """
    return ((funding_time_ms + _GRID_MS // 2) // _GRID_MS) * _GRID_MS


def _fetch_page(
    symbol: str, start_ms: int, end_ms: Optional[int], limit: int = _PAGE_LIMIT
) -> List[dict]:
    params = {"symbol": symbol, "startTime": start_ms, "limit": limit}
    if end_ms is not None:
        params["endTime"] = end_ms
    resp = httpx.get(_ENDPOINT, params=params, timeout=30.0)
    resp.raise_for_status()
    return resp.json()


def fetch_all(symbol: str, start_ms: int, end_ms: Optional[int]) -> List[dict]:
    """Page through ``/fapi/v1/fundingRate`` from ``start_ms`` to ``end_ms``
    (or up to "now" if ``end_ms`` is None). Returns raw rows, ascending."""
    all_rows: List[dict] = []
    cursor = start_ms
    while True:
        page = _fetch_page(symbol, cursor, end_ms)
        if not page:
            break
        all_rows.extend(page)
        last_time = int(page[-1]["fundingTime"])
        if len(page) < _PAGE_LIMIT:
            break
        # Advance past the last row's raw timestamp to avoid an infinite loop
        # on a page boundary landing exactly on a duplicate timestamp.
        cursor = last_time + 1
        if end_ms is not None and cursor > end_ms:
            break
        time.sleep(0.2)  # polite pacing, public REST rate limits
    return all_rows


def snap_and_validate(raw_rows: List[dict]) -> Tuple[List[Tuple[int, float]], List[dict]]:
    """Snap each raw row's fundingTime to the 8h grid.

    Returns ``(snapped_rows, rejected_rows)``. ``snapped_rows`` is a list of
    ``(funding_time_ms, rate)`` sorted ascending by grid time, deduped
    (identical raw rows merged first). Any row whose snap distance exceeds
    ``_SNAP_TOLERANCE_MS`` is REJECTED (never silently kept, never silently
    snapped from far away — that would indicate a Binance schedule change or
    corrupt data). Two DISTINCT raw rows snapping to the SAME grid point is
    an error (raised), not silently deduped.
    """
    seen_raw: dict[Tuple[int, str], float] = {}
    raw_rates_by_ms: dict[int, set] = {}
    for row in raw_rows:
        raw_ms = int(row["fundingTime"])
        rate = float(row["fundingRate"])
        # Idempotent merge: identical raw (time, rate) pairs collapse.
        seen_raw[(raw_ms, f"{rate:.10f}")] = rate
        raw_rates_by_ms.setdefault(raw_ms, set()).add(f"{rate:.10f}")

    # R4-004/JA-C-003: two raw rows with the IDENTICAL fundingTime but
    # DIFFERENT fundingRate must be rejected loudly, not silently
    # last-write-wins once they snap to the same grid point. Detected here
    # (same raw_ms, not just same grid_ms) BEFORE the snap loop below —
    # consistent with the cross-timestamp collision rejection further down.
    for raw_ms, rates in raw_rates_by_ms.items():
        if len(rates) > 1:
            raise ValueError(
                f"raw fundingTime={raw_ms} has {len(rates)} DIFFERENT "
                f"fundingRate values in the fetched data: {sorted(rates)}. "
                f"This indicates a corrupt/inconsistent Binance response — "
                f"investigate before re-running."
            )

    snapped: dict[int, Tuple[float, int]] = {}  # grid_ms -> (rate, raw_ms)
    rejected: List[dict] = []
    for (raw_ms, _), rate in seen_raw.items():
        grid_ms = _snap_to_grid(raw_ms)
        distance = abs(raw_ms - grid_ms)
        if distance > _SNAP_TOLERANCE_MS:
            rejected.append(
                {"raw_funding_time_ms": raw_ms, "rate": rate,
                 "snap_target_ms": grid_ms, "distance_ms": distance}
            )
            continue
        if grid_ms in snapped and snapped[grid_ms][1] != raw_ms:
            raise ValueError(
                f"two distinct raw rows snap to the same grid point "
                f"{grid_ms}: existing raw_ms={snapped[grid_ms][1]}, "
                f"new raw_ms={raw_ms} (distance={distance}ms). This "
                f"indicates a Binance schedule change or corrupt data — "
                f"investigate before re-running."
            )
        snapped[grid_ms] = (rate, raw_ms)

    snapped_rows = sorted(
        [(grid_ms, rate) for grid_ms, (rate, _raw_ms) in snapped.items()]
    )
    return snapped_rows, rejected


def merge_with_existing(
    existing_rows: List[list], new_rows: List[Tuple[int, float]]
) -> List[list]:
    """Idempotent merge: new rows overwrite/extend the existing table by
    grid key, VERBATIM rate values kept as-is (no averaging, no interp)."""
    merged: dict[int, float] = {int(r[0]): float(r[1]) for r in existing_rows}
    for grid_ms, rate in new_rows:
        merged[grid_ms] = rate
    return [[k, merged[k]] for k in sorted(merged.keys())]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--from", dest="date_from", required=True,
                         help="Start date YYYY-MM-DD (UTC).")
    parser.add_argument("--to", dest="date_to", default=None,
                         help="End date YYYY-MM-DD (UTC). Default: now.")
    parser.add_argument("--symbol", default=_SYMBOL)
    parser.add_argument("--out", default=_OUT_PATH,
                         help="Output JSON table path.")
    return parser.parse_args()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _parse_args()

    start_dt = datetime.strptime(args.date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    start_ms = int(start_dt.timestamp() * 1000)
    end_ms = None
    if args.date_to:
        end_dt = datetime.strptime(args.date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        end_ms = int(end_dt.timestamp() * 1000)

    logger.info("Fetching %s funding history from %s to %s ...",
                args.symbol, args.date_from, args.date_to or "now")
    raw_rows = fetch_all(args.symbol, start_ms, end_ms)
    logger.info("Fetched %d raw rows.", len(raw_rows))

    snapped_rows, rejected = snap_and_validate(raw_rows)
    if rejected:
        logger.warning(
            "%d row(s) REJECTED (snap distance > %dms) — see output for detail:",
            len(rejected), _SNAP_TOLERANCE_MS,
        )
        for r in rejected:
            logger.warning("  rejected: %s", r)

    existing_rows: List[list] = []
    if os.path.exists(args.out):
        with open(args.out, "r", encoding="utf-8") as f:
            existing = json.load(f)
            existing_rows = existing.get("rows", [])

    merged_rows = merge_with_existing(existing_rows, snapped_rows)

    out_dir = os.path.dirname(args.out)
    os.makedirs(out_dir, exist_ok=True)
    table = {
        "schema_version": "1.0",
        "symbol": args.symbol,
        "source_url": _ENDPOINT,
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
        "rows": merged_rows,
    }
    # R4-003: write atomically (temp file + os.replace) so an interrupt
    # (Ctrl-C, crash, power loss) mid-write never leaves a truncated/corrupt
    # JSON on disk — a partial write would then fail-soft to "table absent"
    # or raise FundingTableError with a confusing signal on the next run.
    tmp_out = f"{args.out}.tmp-{os.getpid()}"
    with open(tmp_out, "w", encoding="utf-8") as f:
        json.dump(table, f, indent=2)
    os.replace(tmp_out, args.out)

    logger.info(
        "Wrote %d total rows (%d new, %d rejected) to %s. Coverage: %s .. %s",
        len(merged_rows), len(snapped_rows), len(rejected), args.out,
        merged_rows[0][0] if merged_rows else None,
        merged_rows[-1][0] if merged_rows else None,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
