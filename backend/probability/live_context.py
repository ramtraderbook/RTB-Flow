"""Live session classification for the Setup Probability Engine presenter
path (design.md Decision H, spec.md "Live Scenario Classification and
Freshness").

Reads TODAY's context from already-extracted values off the Legacy live
`IndicatorRegistry` — `volume_5m_zscore` (published by the "general"
module) and `delta_history_5m` (published by the "orderflow" module) — for
the confirmation strata, and classifies the current live price against the
latest Probability Book's OWN recorded `live_prior_day_vp` (JD Round 1
CRITICAL FIX 1 — see `architecture/setup-probability-engine-jd-round1`
apply-progress notes) rather than the registry's `vah_1D`/`val_1D`/`vpoc_1D`.

JD Round 1 CRITICAL FIX 1 (the bug this module used to have): `vah_1D`/
`val_1D`/`vpoc_1D` come from the Legacy period-anchored 1D calculator, which
RESETS at UTC midnight and represents TODAY's still-forming profile — not
D-1's finalized Value Area. Book cells are mined against D-1's FINALIZED VA
(`features/volume_profile.py`), so classifying the live board against the
forming `vah_1D` conditioned every live P̂ on a DIFFERENT feature than the
one the book actually measured. The fix: `runner.build_book()` now resolves
and stores `live_prior_day_vp` (the finalized VA of the LAST day in the
book's `data_range`, plus its `source_date`) on the book artifact itself —
this module reads THAT (via a `ProbabilityBook` handed in by the caller,
never a nautilus import) and additionally verifies `source_date` actually
IS today's true D-1 before trusting it; a stale (not-yet-refreshed) book
degrades honestly via the existing `degraded`/`degraded_reason` contract the
frontend already renders (`ScenarioBoard.tsx`'s STALE badge) instead of
silently presenting a mismatched classification.

Pure stdlib + `backend.probability.{calendar,events,features,types}` — this
module MUST NEVER import `nautilus_trader`, directly or transitively
(design.md §3; enforced by `backend/tests/test_research_routes_import_guard.py`,
which imports `research_routes` and inspects the FULL transitive module
graph).

Testable in isolation: `classify_live_context()` takes plain
`general_values`/`orderflow_values` dicts (the exact shape
`IndicatorRegistry.get_all_values()` already returns) plus a plain
`ProbabilityBook` (pure dataclass, no FastAPI/app-state coupling) — mirrors
the project convention of `events/detector.py` operating on synthetic
snapshot-shaped dicts rather than a live object graph.

Documented deviation (design.md §10 open question, resolved here): the
offline miner's "opening context" is keyed off the UTC-day's captured OPEN
price (a fixed value for the whole day, from a finalized 5m snapshot). The
Legacy live registry does NOT persist a captured UTC-day-open snapshot (no
`open_1D`/`session_open` key exists anywhere in the indicator pipeline — see
apply-progress notes), so the live board classifies against the
CONTINUOUSLY-UPDATING current price instead. This is intentionally a
DIFFERENT feature reusing the SAME classification boundary function
(`classify_opening_context`) — never conflated with the book's fixed-open
semantics. Surfaced honestly via the `price_basis` field on every
`LiveContext` (never silently presented as "the open").

Batch 5 extension — ONH/ONL/IB/gap for the live strip (so the Batch-4
frontend badges left as "pending" can populate):

- **ONH/ONL**: sourced from the ALREADY-PUBLISHED `price_prev_high_daily`/
  `price_prev_low_daily` registry keys (`backend/indicators/general/
  price_levels.py`) — the closest genuinely-available live proxy for
  "prior session range". Disclosed honestly via `on_basis:
  "prior_full_utc_day"`: this is the PRIOR FULL UTC calendar day's
  high/low, a strict SUPERSET of the offline miner's configurable
  overnight window (default last 8h of D-1) — a documented Phase 1
  divergence, never silently presented as the same window.
- **IB/gap**: Phase 1 has NO live registry key isolating "only the first
  N minutes of today" (IB) or "yesterday's finalized close" (gap
  reference) — the live `PriceLevelTracker`/`OHLCVCalculator` only publish
  the CURRENT (still-growing) daily high/low/open/close, not a frozen
  first-60-minutes snapshot or a retained prior close. Rather than
  fabricate an approximation for numbers this precise, `ib_high`/`ib_low`/
  `gap`/`gap_price`/`half_gap_price`/`opening_type` are honestly `None`
  with `ib_basis`/`gap_basis: "unavailable_live"` — spec.md "Honest
  Data-Absence Handling" ("The system MUST NEVER invent numbers"). A
  future live indicator publishing an IB tracker / retained prior-day
  close would slot into these same fields without a schema change.
"""
from __future__ import annotations

import time as _time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from backend.probability.calendar import DAY_MS, utc_day_start_ms
from backend.probability.events.detector import (
    classify_open_vs_overnight_range,
    classify_opening_context,
)
from backend.probability.features.flow_volatility import (
    confirmation_bucket,
    delta_zscore,
    read_volume_z,
)
from backend.probability.types import ProbabilityBook

ON_BASIS_PRIOR_FULL_UTC_DAY = "prior_full_utc_day"
IB_BASIS_UNAVAILABLE_LIVE = "unavailable_live"
GAP_BASIS_UNAVAILABLE_LIVE = "unavailable_live"

# Matches backend/probability/runner.py's _DELTA_Z_WINDOW_BARS_5M — kept as a
# separate documented constant (design.md §3 isolation spirit: no cross-module
# coupling to a miner-path constant from the presenter path).
_DELTA_Z_WINDOW_BARS_5M = 96

PRICE_BASIS_CURRENT = "current_price"
"""The live classification uses the current live price, NOT a captured
UTC-day-open snapshot (see module docstring)."""

CONFIRMATION_PENDING = "confirmation-pending"
CONFIRMATION_CONFIRMED = "confirmed"


def _safe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return f


@dataclass(frozen=True)
class LiveContext:
    """Today's classified opening context. `degraded=True` means every
    classification field is `None` — never a guess (spec.md "Stale registry
    degrades honestly")."""

    symbol: str
    degraded: bool
    degraded_reason: str | None
    price_basis: str
    price: float | None
    opening_context: str | None
    prior_vah: float | None
    prior_val: float | None
    prior_vpoc: float | None
    volume_z_bucket: str | None
    delta_z_bucket: str | None
    # Batch 5 — overnight range (ONH/ONL), Initial Balance, gap (see module
    # docstring "Batch 5 extension" for the honesty disclosure per field).
    on_basis: str | None
    onh: float | None
    onl: float | None
    opening_vs_on: str | None
    ib_basis: str
    ib_high: float | None
    ib_low: float | None
    gap_basis: str
    gap: float | None
    gap_price: float | None
    half_gap_price: float | None
    opening_type: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "degraded": self.degraded,
            "degraded_reason": self.degraded_reason,
            "price_basis": self.price_basis,
            "price": self.price,
            "opening_context": self.opening_context,
            "prior_vah": self.prior_vah,
            "prior_val": self.prior_val,
            "prior_vpoc": self.prior_vpoc,
            "volume_z_bucket": self.volume_z_bucket,
            "delta_z_bucket": self.delta_z_bucket,
            "on_basis": self.on_basis,
            "onh": self.onh,
            "onl": self.onl,
            "opening_vs_on": self.opening_vs_on,
            "ib_basis": self.ib_basis,
            "ib_high": self.ib_high,
            "ib_low": self.ib_low,
            "gap_basis": self.gap_basis,
            "gap": self.gap,
            "gap_price": self.gap_price,
            "half_gap_price": self.half_gap_price,
            "opening_type": self.opening_type,
        }


def _degraded(symbol: str, reason: str) -> LiveContext:
    return LiveContext(
        symbol=symbol,
        degraded=True,
        degraded_reason=reason,
        price_basis=PRICE_BASIS_CURRENT,
        price=None,
        opening_context=None,
        prior_vah=None,
        prior_val=None,
        prior_vpoc=None,
        volume_z_bucket=None,
        delta_z_bucket=None,
        on_basis=None,
        onh=None,
        onl=None,
        opening_vs_on=None,
        ib_basis=IB_BASIS_UNAVAILABLE_LIVE,
        ib_high=None,
        ib_low=None,
        gap_basis=GAP_BASIS_UNAVAILABLE_LIVE,
        gap=None,
        gap_price=None,
        half_gap_price=None,
        opening_type=None,
    )


def _expected_prior_day_str(now_ms: int) -> str:
    """The UTC calendar date (`YYYY-MM-DD`) that IS today's true D-1,
    relative to `now_ms` — used to detect a STALE book (JD Round 1 FIX 1)."""
    prior_day_start_ms = utc_day_start_ms(now_ms) - DAY_MS
    return datetime.fromtimestamp(prior_day_start_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def classify_live_context(
    *,
    symbol: str,
    is_stale: bool,
    price: float | None,
    general_values: dict[str, Any] | None,
    orderflow_values: dict[str, Any] | None,
    prior_day_book: ProbabilityBook | None,
    now_ms: int | None = None,
) -> LiveContext:
    """Classify TODAY's live opening context against `prior_day_book`'s
    OWN recorded `live_prior_day_vp` (JD Round 1 FIX 1 — never the Legacy
    registry's still-forming `vah_1D`/`val_1D`/`vpoc_1D`). Degrades honestly
    (never guesses) when the registry snapshot is stale/WS-reconnecting,
    when no price is available, when no book with a resolvable
    `live_prior_day_vp` exists, or when that book's prior-day VA is STALE
    (its `source_date` isn't actually today's D-1 — spec.md "Live Scenario
    Classification and Freshness", "Stale registry degrades honestly")."""
    if is_stale:
        return _degraded(symbol, "registry snapshot is stale or WS is reconnecting")

    price_f = _safe_float(price)
    if price_f is None:
        return _degraded(symbol, "no live price available yet")

    general_values = general_values or {}
    orderflow_values = orderflow_values or {}

    if prior_day_book is None or prior_day_book.live_prior_day_vp is None:
        return _degraded(
            symbol,
            "no Probability Book with a finalized live_prior_day_vp for "
            "study_id='B' (vp_prior_day) — run POST /books/build (or "
            "rebuild an older book) before trusting the live Scenario Board",
        )

    live_vp = prior_day_book.live_prior_day_vp
    resolved_now_ms = int(_time.time() * 1000) if now_ms is None else now_ms
    expected_prior_date = _expected_prior_day_str(resolved_now_ms)
    if live_vp.source_date != expected_prior_date:
        return _degraded(
            symbol,
            f"latest Probability Book's prior-day Value Area is stale "
            f"(book_id={prior_day_book.book_id!r} dated {live_vp.source_date!r}, "
            f"expected D-1={expected_prior_date!r} for today) — refresh the "
            "book (scripts/refresh_probability_books.py) before trusting "
            "the live Scenario Board",
        )

    prior_vah = _safe_float(live_vp.vah)
    prior_val = _safe_float(live_vp.val)
    prior_vpoc = _safe_float(live_vp.vpoc)
    if prior_vah is None or prior_val is None or prior_vpoc is None:
        return _degraded(symbol, "prior-day VAH/VAL/VPOC not yet published")
    if prior_vah <= prior_val:
        return _degraded(symbol, "malformed prior-day Value Area (vah <= val)")

    opening_context = classify_opening_context(
        price_f, prior_vah=prior_vah, prior_val=prior_val, prior_vpoc=prior_vpoc
    )

    volume_z = read_volume_z(general_values, timeframe="5m")
    delta_bars = orderflow_values.get("delta_history_5m")
    delta_z = delta_zscore(delta_bars, window_bars=_DELTA_Z_WINDOW_BARS_5M)

    # ── Batch 5: ONH/ONL from the already-published prior-FULL-UTC-day
    # high/low (see module docstring "Batch 5 extension"). `None`/`on_basis
    # =None` when not yet published or malformed — never fabricated.
    onh = _safe_float(general_values.get("price_prev_high_daily"))
    onl = _safe_float(general_values.get("price_prev_low_daily"))
    on_basis: str | None = None
    opening_vs_on: str | None = None
    if onh is not None and onl is not None and onh > onl:
        on_basis = ON_BASIS_PRIOR_FULL_UTC_DAY
        opening_vs_on = classify_open_vs_overnight_range(price_f, onh=onh, onl=onl)
    else:
        onh = None
        onl = None

    return LiveContext(
        symbol=symbol,
        degraded=False,
        degraded_reason=None,
        price_basis=PRICE_BASIS_CURRENT,
        price=price_f,
        opening_context=opening_context,
        prior_vah=prior_vah,
        prior_val=prior_val,
        prior_vpoc=prior_vpoc,
        volume_z_bucket=confirmation_bucket(volume_z),
        delta_z_bucket=confirmation_bucket(delta_z),
        on_basis=on_basis,
        onh=onh,
        onl=onl,
        opening_vs_on=opening_vs_on,
        # Phase 1: no live registry key isolates a first-60-minutes-only IB
        # window or a retained prior-day close (gap reference) — honestly
        # unavailable rather than fabricated (module docstring "Batch 5
        # extension").
        ib_basis=IB_BASIS_UNAVAILABLE_LIVE,
        ib_high=None,
        ib_low=None,
        gap_basis=GAP_BASIS_UNAVAILABLE_LIVE,
        gap=None,
        gap_price=None,
        half_gap_price=None,
        opening_type=None,
    )


@dataclass(frozen=True)
class MatchedScenario:
    """A book cell matched against the live opening context, tagged
    `confirmed`/`confirmation-pending` (spec.md "Study B — Prior-Day Value
    Area", "Confirmation stratum narrows the cell")."""

    cell_key: str
    filters: dict[str, Any]
    n: int
    p_hat: float | None
    ci_low: float | None
    ci_high: float | None
    method: str | None
    status: str
    confirmation: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "cell_key": self.cell_key,
            "filters": self.filters,
            "n": self.n,
            "p_hat": self.p_hat,
            "ci": {"low": self.ci_low, "high": self.ci_high, "method": self.method},
            "status": self.status,
            "confirmation": self.confirmation,
        }


def match_scenarios(context: LiveContext, book: ProbabilityBook) -> list[MatchedScenario]:
    """Match `context.opening_context` against `book`'s cells.

    An unconditional cell (no `volume_z_bucket` filter) for the SAME opening
    context is always returned, tagged `confirmation-pending` — the
    confirmation stratum has not yet been checked/matched. A stratified cell
    (has a `volume_z_bucket` filter) is returned ONLY when it matches the
    live `volume_z_bucket`, tagged `confirmed`; a stratified cell for a
    DIFFERENT bucket is silently excluded (it is simply not the live
    scenario — not a data-absence case). Returns `[]` when the context is
    degraded or unclassifiable — never guesses (spec.md "Stale registry
    degrades honestly")."""
    if context.degraded or context.opening_context is None:
        return []

    out: list[MatchedScenario] = []
    for cell in book.cells:
        if cell.filters.get("opening_context") != context.opening_context:
            continue

        cell_bucket = cell.filters.get("volume_z_bucket")
        if cell_bucket is None:
            confirmation = CONFIRMATION_PENDING
        elif cell_bucket == context.volume_z_bucket:
            confirmation = CONFIRMATION_CONFIRMED
        else:
            continue  # stratified cell for a DIFFERENT live bucket — not a match

        out.append(
            MatchedScenario(
                cell_key=cell.cell_key,
                filters=dict(cell.filters),
                n=cell.n,
                p_hat=cell.outcomes.p_hat,
                ci_low=cell.outcomes.ci_low,
                ci_high=cell.outcomes.ci_high,
                method=cell.outcomes.method,
                status=cell.status,
                confirmation=confirmation,
            )
        )
    return out
