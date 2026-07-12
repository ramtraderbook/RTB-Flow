"""Binance USDT-M perpetual funding-rate table accessor (BTCUSDT).

Reads the gitignored, owner-fetched funding-rate table
(``data/btcusdt/funding_rate/funding_rates.json``, produced by
``scripts/download_funding_history.py``) and exposes:

- ``load_table(path)``     — cached load + hard validation (8h-grid alignment,
  monotonicity, sanity cap).
- ``get_rate(b_ms)``       — EXACT-match lookup on the snapped 8h-grid key.
- ``table_meta()``         — provenance dict for report disclosure.

Used by the bar-close funding-settlement accrual seam in
``backend_nautilus/signals/yaml_signal_strategy.py`` (native lane only, v1).
See ``openspec/changes/2026-07-12-nautilus-funding-settlement/design.md`` for
the full derivation.

Mirrors ``margin_tiers.py``'s fail-soft posture, with ONE deliberate
difference: the funding table is gitignored and legitimately absent on a
fresh clone (owner-run fetch step), so file-not-found logs at INFO (not
CRITICAL) — see ``load_table``.

**8h-grid contract.** Binance settles funding at 00:00/08:00/16:00 UTC —
exact 28,800,000ms multiples. The DOWNLOADER snaps each raw ``fundingTime``
(which arrives with millisecond jitter) to the nearest grid point; this
loader hard-validates every row is ALREADY on-grid and rejects (raises) any
table that is not — a stale/hand-edited/unsnapped table must never silently
half-model funding.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

FUNDING_GRID_MS = 28_800_000  # 8h in milliseconds — single source of truth
# (R2-002): imported by yaml_signal_strategy.py, download_funding_history.py,
# and the funding test modules instead of each redeclaring the literal.
_GRID_MS = FUNDING_GRID_MS  # module-local alias, kept for internal brevity
_RATE_ABS_CAP = 0.0075  # Binance BTCUSDT-published funding-rate sanity cap

_DATA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data", "btcusdt", "funding_rate", "funding_rates.json",
)


class FundingTableError(Exception):
    """Raised when the funding-rate table fails to load or validate.

    Any I/O, JSON, schema, or sanity-check failure raises this instead of
    letting a malformed/corrupted table silently produce wrong funding
    charges. Callers (``yaml_signal_strategy._accrue_funding`` via
    ``_record_funding_table_error``) catch this to disable the accrual seam
    gracefully rather than crash the backtest run.

    NOTE: a plain file-not-found is NOT routed through this exception — see
    ``load_table``'s explicit ``FileNotFoundError`` handling, which is the
    expected (INFO, non-critical) un-provisioned state on a fresh clone.
    """


@dataclass(frozen=True)
class _FundingTable:
    """Loaded, validated view of the funding-rate table."""

    rates: Dict[int, float]  # funding_time_ms (on-grid) -> rate
    schema_version: str
    symbol: str
    source_url: str
    retrieved_at_utc: str

    def coverage(self) -> tuple[Optional[int], Optional[int]]:
        if not self.rates:
            return None, None
        keys = sorted(self.rates.keys())
        return keys[0], keys[-1]


_TABLE: Optional[_FundingTable] = None
_TABLE_LOADED: bool = False  # distinguishes "never tried" from "tried, None"
# JD-B-002: cached validation-FAILURE outcome. Previously only the "absent"
# outcome was cached (`_TABLE_LOADED=True, _TABLE=None`) — a broken/corrupt
# file re-raised `FundingTableError` on EVERY call, re-opening and
# re-validating the file from scratch each time. Caching the error message
# lets repeated calls short-circuit without touching disk again.
_TABLE_ERROR: Optional[str] = None


def _validate_rows(rows: List[list], path: str) -> Dict[int, float]:
    """Hard-validate schema/grid-alignment/monotonicity/sanity-cap.

    Raises ``FundingTableError`` on ANY violation — never returns a
    partially-invalid table.
    """
    if not rows:
        raise FundingTableError(f"funding table at {path!r} has no rows")

    rates: Dict[int, float] = {}
    prev_ms: Optional[int] = None
    for i, row in enumerate(rows):
        try:
            funding_time_ms = int(row[0])
            rate = float(row[1])
        except (TypeError, ValueError, IndexError) as exc:
            raise FundingTableError(
                f"row {i}: unparsable [funding_time_ms, rate] pair {row!r}: "
                f"{type(exc).__name__}: {exc}"
            ) from exc
        if funding_time_ms % _GRID_MS != 0:
            raise FundingTableError(
                f"row {i}: funding_time_ms={funding_time_ms} is OFF the 8h UTC "
                f"grid ({_GRID_MS}ms) — table must be snapped by the downloader "
                f"before loading (see scripts/download_funding_history.py)"
            )
        if prev_ms is not None and funding_time_ms <= prev_ms:
            raise FundingTableError(
                f"row {i}: funding_time_ms must be strictly increasing "
                f"(prev={prev_ms}, found={funding_time_ms})"
            )
        if abs(rate) > _RATE_ABS_CAP:
            raise FundingTableError(
                f"row {i}: |rate|={abs(rate)} exceeds sanity cap {_RATE_ABS_CAP} "
                f"at funding_time_ms={funding_time_ms}"
            )
        rates[funding_time_ms] = rate
        prev_ms = funding_time_ms
    return rates


def load_table(path: Optional[str] = None) -> Optional[_FundingTable]:
    """Load + validate the funding-rate table, caching the result.

    Returns ``None`` (fail-soft, INFO log) when the table file is absent —
    the expected state on a fresh clone before the owner runs
    ``scripts/download_funding_history.py``. Raises ``FundingTableError`` on
    ANY schema/grid/sanity violation of a table that DOES exist (provisioned
    but broken — genuinely CRITICAL, logged by the caller via
    ``_record_funding_table_error``).

    Cached at module scope after the first call (mirrors ``margin_tiers``);
    pass an explicit ``path`` (test-only) to bypass the cache for that call
    without polluting the singleton — tests should reset the module-level
    cache via ``_reset_cache_for_tests`` when exercising multiple tables.
    """
    global _TABLE, _TABLE_LOADED, _TABLE_ERROR
    resolved_path = path or _DATA_PATH
    if path is None and _TABLE_LOADED:
        if _TABLE_ERROR is not None:
            # JD-B-002: replay the cached failure instead of re-reading and
            # re-validating a table already known to be broken.
            raise FundingTableError(_TABLE_ERROR)
        return _TABLE

    if not os.path.exists(resolved_path):
        logger.info(
            "[funding] funding table not provisioned at %r — funding_modeled=False "
            "for this run. Run scripts/download_funding_history.py to provision it.",
            resolved_path,
        )
        if path is None:
            _TABLE = None
            _TABLE_LOADED = True
        return None

    try:
        with open(resolved_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        rows = raw.get("rows", [])
        rates = _validate_rows(rows, resolved_path)
        table = _FundingTable(
            rates=rates,
            schema_version=str(raw.get("schema_version", "")),
            symbol=str(raw.get("symbol", "")),
            source_url=str(raw.get("source_url", "")),
            retrieved_at_utc=str(raw.get("retrieved_at_utc", "")),
        )
    except FundingTableError as exc:
        if path is None:
            _TABLE = None
            _TABLE_LOADED = True
            _TABLE_ERROR = str(exc)
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        wrapped = FundingTableError(
            f"failed to load/parse funding table at {resolved_path!r}: "
            f"{type(exc).__name__}: {exc}"
        )
        if path is None:
            _TABLE = None
            _TABLE_LOADED = True
            _TABLE_ERROR = str(wrapped)
        raise wrapped from exc

    if path is None:
        _TABLE = table
        _TABLE_LOADED = True
        _TABLE_ERROR = None
    return table


def get_rate(funding_time_ms: int) -> Optional[float]:
    """Return the exact-match funding rate for an on-grid ``funding_time_ms``.

    ``None`` when the table isn't loaded or the boundary has no row (a
    missing window — the caller counts this via ``funding_windows_missing``,
    never fabricates 0.0). No tolerance/nearest-match logic — the downloader
    already snapped every row to the grid, so exact-match is correct.
    """
    table = _TABLE if _TABLE_LOADED else load_table()
    if table is None:
        return None
    return table.rates.get(int(funding_time_ms))


def table_meta() -> Optional[dict]:
    """Provenance dict for report disclosure, or ``None`` if unloaded/absent."""
    table = _TABLE if _TABLE_LOADED else load_table()
    if table is None:
        return None
    coverage_from_ms, coverage_to_ms = table.coverage()
    return {
        "retrieved_at_utc": table.retrieved_at_utc,
        "schema_version": table.schema_version,
        "symbol": table.symbol,
        "source_url": table.source_url,
        "coverage_from_ms": coverage_from_ms,
        "coverage_to_ms": coverage_to_ms,
        "rows": len(table.rates),
    }


def _reset_cache_for_tests() -> None:
    """Test-only: clear the module-level singleton so a test can load a
    different synthetic table without cross-test pollution."""
    global _TABLE, _TABLE_LOADED, _TABLE_ERROR
    _TABLE = None
    _TABLE_LOADED = False
    _TABLE_ERROR = None
