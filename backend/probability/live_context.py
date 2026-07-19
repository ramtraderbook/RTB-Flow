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
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from backend.probability.calendar import DAY_MS, utc_day_start_ms
from backend.probability.events import specs_phase1
from backend.probability.events.detector import (
    classify_open_vs_overnight_range,
    classify_opening_context,
)
from backend.probability.features.flow_volatility import (
    confirmation_bucket,
    delta_zscore,
    read_volume_z,
)
from backend.probability.types import Cell, ProbabilityBook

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

# spe-ui-explainers (freshness-tolerance fix) — how many calendar days a
# book's `live_prior_day_vp.source_date` may lag today's true D-1 before the
# live board hard-degrades to empty. A book anchored 0 < stale_days <=
# LIVE_BOOK_MAX_STALE_DAYS is still USEFUL (a 1-2-day-old prior-day Value
# Area is a perfectly serviceable anchor) so it is surfaced WITH an honest
# warning instead of being hidden; only beyond this tolerance (or a
# malformed/future `source_date`) does the board degrade to empty. See
# module docstring / `classify_live_context` for the full rationale — this
# was previously a hard `== expected D-1` equality check that blanked the
# board every day from 00:00 UTC until the daily refresh finished, and any
# time the refresh failed outright.
LIVE_BOOK_MAX_STALE_DAYS = 7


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
    # spe-dynamic-conditional-probabilities — TODAY's realized "dynamic/
    # sequential" precondition (if any), derived from the running daily
    # high/low vs the ON/VA reference levels (see `_resolve_precondition`
    # docstring). `None` when degraded, the reference levels aren't
    # published, or NEITHER/BOTH extremes have been touched so far (honest
    # degrade — never a guess).
    on_precondition: str | None
    va_precondition: str | None
    # spe-ui-explainers (freshness-tolerance fix) — MILD book-vintage
    # staleness (0 < stale_days <= LIVE_BOOK_MAX_STALE_DAYS) no longer hard-
    # degrades the board; instead these fields honestly disclose the vintage
    # so the frontend can render a warning banner ON TOP of the (still
    # rendered) scenarios. All `False`/`None` when the book is exactly
    # today's D-1, or when the context is hard-degraded for any reason
    # (registry-stale, no book, too-stale book, etc — see `_degraded`).
    book_stale: bool
    book_stale_days: int | None
    book_source_date: str | None
    book_stale_note: str | None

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
            "on_precondition": self.on_precondition,
            "va_precondition": self.va_precondition,
            "book_stale": self.book_stale,
            "book_stale_days": self.book_stale_days,
            "book_source_date": self.book_source_date,
            "book_stale_note": self.book_stale_note,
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
        on_precondition=None,
        va_precondition=None,
        book_stale=False,
        book_stale_days=None,
        book_source_date=None,
        book_stale_note=None,
    )


def _resolve_precondition(
    *, extreme_a_touched: bool, extreme_b_touched: bool, label_a: str, label_b: str,
) -> str | None:
    """XOR-only resolution: TODAY's running high/low (`price_high_daily`/
    `price_low_daily`) tells us WHETHER an extreme has been touched so far,
    but not WHEN — so "which fired first" is only unambiguous when EXACTLY
    ONE of the two has fired so far (the other hasn't happened yet, so the
    fired one is trivially "first"). Both fired (already past the point a
    forward-looking conditional is useful) or neither fired (no precondition
    yet) return `None` — never a guess (spe-dynamic-conditional-
    probabilities, honest-degrade convention already established throughout
    this module)."""
    if extreme_a_touched and not extreme_b_touched:
        return label_a
    if extreme_b_touched and not extreme_a_touched:
        return label_b
    return None


def _expected_prior_day_str(now_ms: int) -> str:
    """The UTC calendar date (`YYYY-MM-DD`) that IS today's true D-1,
    relative to `now_ms` — used to detect a STALE book (JD Round 1 FIX 1)."""
    prior_day_start_ms = utc_day_start_ms(now_ms) - DAY_MS
    return datetime.fromtimestamp(prior_day_start_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def _days_between(later: str, earlier: str) -> int | None:
    """Calendar days between two `YYYY-MM-DD` strings (`later - earlier`).
    `None` if either fails to parse — the caller treats an unparseable
    difference as the conservative "too stale" path rather than crashing or
    guessing (spe-ui-explainers freshness-tolerance fix)."""
    try:
        d_later = datetime.strptime(later, "%Y-%m-%d").date()
        d_earlier = datetime.strptime(earlier, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    return (d_later - d_earlier).days


def select_freshest_data_book(
    books: Iterable[ProbabilityBook], *, now_ms: int | None = None
) -> ProbabilityBook | None:
    """The LIVE anchor selector (spe-ui-explainers "freshest-data book" fix)
    — picks the book whose DATA is most current, never the one most
    recently BUILT/indexed.

    The bug this exists to fix: the CLI miner
    (`scripts/build_probability_book.py`, also used by the daily
    `scripts/refresh_probability_books.py` refresh) writes books straight to
    disk WITHOUT updating the SQLite `probability_books` index — only the
    API's `POST /books/build` job does. A DB-index-only "most recently
    indexed" selector then lets a short, older, but API-built demo book
    SHADOW a much fresher full-history book that exists on disk but was
    never indexed — the live Scenario Board degrades to STALE even though a
    current book is sitting right there. The caller (`research_routes.
    _freshest_data_book_for_study`) is responsible for handing this function
    the UNION of DB-indexed and filesystem-scanned books, so an unindexed
    on-disk book is always a candidate.

    Selection rule: among books that carry a resolvable `live_prior_day_vp`
    (a book without one can never anchor the live board regardless — see
    `classify_live_context`), prefer the one whose `live_prior_day_vp.
    source_date` equals today's true D-1 (`_expected_prior_day_str`); if
    none match exactly, fall back to the one with the maximum `source_date`
    (`source_date` is always the book's `data_range` end date —
    `runner.build_book()` resolves `live_prior_day_vp` FOR `date_to` itself
    — so "maximum source_date" and "maximum data_range end date" are the
    same criterion). Deterministic tie-break by `book_id` (ascending) when
    two books share the same `source_date`.

    Returns `None` when `books` is empty or none carry a `live_prior_day_vp`
    — the caller degrades honestly via `classify_live_context`'s existing
    "no Probability Book with a finalized live_prior_day_vp" path, exactly
    as it already does today. This is a pure/deterministic selection over
    already-loaded `ProbabilityBook` objects — no I/O, no nautilus import
    (design.md §3)."""
    resolved_now_ms = int(_time.time() * 1000) if now_ms is None else now_ms
    expected_prior_date = _expected_prior_day_str(resolved_now_ms)

    candidates = [b for b in books if b.live_prior_day_vp is not None]
    if not candidates:
        return None

    def _sort_key(b: ProbabilityBook) -> tuple[bool, str, str]:
        source_date = b.live_prior_day_vp.source_date  # type: ignore[union-attr]
        return (source_date == expected_prior_date, source_date, b.book_id)

    return max(candidates, key=_sort_key)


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
    `live_prior_day_vp` exists, or when that book's prior-day VA is TOO
    stale (more than `LIVE_BOOK_MAX_STALE_DAYS` behind today's true D-1 —
    spec.md "Live Scenario Classification and Freshness", "Stale registry
    degrades honestly").

    spe-ui-explainers (freshness-tolerance fix): a book whose `source_date`
    is MILDLY behind D-1 (0 < stale_days <= `LIVE_BOOK_MAX_STALE_DAYS`) is
    NOT hard-degraded anymore — a 1-2-day-old prior-day Value Area is still a
    perfectly useful anchor, and hard-degrading here used to blank the whole
    live board every day from 00:00 UTC until the daily refresh finished
    (and any time the refresh failed outright). Instead the classification
    proceeds normally and the returned `LiveContext` carries `book_stale`/
    `book_stale_days`/`book_source_date`/`book_stale_note` so the frontend
    can render an honest WARNING banner alongside the (still-rendered)
    scenarios. This is entirely separate from the `is_stale` (registry
    snapshot / WS-reconnecting) hard-degrade above, which is a live-DATA
    problem, not a book-vintage one, and is unaffected by this tolerance."""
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

    book_stale = False
    book_stale_days: int | None = None
    book_source_date: str | None = None
    book_stale_note: str | None = None

    if live_vp.source_date != expected_prior_date:
        stale_days = _days_between(expected_prior_date, live_vp.source_date)
        # `stale_days is None` -> unparseable date; `<= 0` -> the book's
        # source_date is somehow AT/AFTER today's D-1 despite the inequality
        # above (can't happen with valid inputs, but a malformed/future date
        # is not something to guess about) — both hard-degrade, same as
        # exceeding the tolerance.
        if stale_days is None or stale_days <= 0 or stale_days > LIVE_BOOK_MAX_STALE_DAYS:
            return _degraded(
                symbol,
                f"latest Probability Book's prior-day Value Area is too stale "
                f"(book_id={prior_day_book.book_id!r} dated {live_vp.source_date!r}, "
                f"expected D-1={expected_prior_date!r} for today, "
                f"tolerance={LIVE_BOOK_MAX_STALE_DAYS}d) — refresh the book "
                "(scripts/refresh_probability_books.py) before trusting the "
                "live Scenario Board",
            )
        book_stale = True
        book_stale_days = stale_days
        book_source_date = live_vp.source_date
        book_stale_note = (
            f"Ancla de hace {stale_days} día(s): Value Area del {live_vp.source_date}, "
            f"no del D-1 de hoy ({expected_prior_date}). El refresco diario la "
            "actualiza (~02:00 UTC). Los niveles pueden estar algo viejos."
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

    # ── spe-dynamic-conditional-probabilities: TODAY's realized precondition
    # for the ON/VA "dynamic/sequential" conditional cells (Study A/B),
    # derived from the ALREADY-PUBLISHED running daily high/low
    # (`price_high_daily`/`price_low_daily` — the same live proxy documented
    # in the module docstring's "Batch 5 extension"). XOR-only: order is
    # only unambiguous when exactly one extreme has been touched so far
    # (see `_resolve_precondition`).
    today_high = _safe_float(general_values.get("price_high_daily"))
    today_low = _safe_float(general_values.get("price_low_daily"))

    va_precondition = _resolve_precondition(
        extreme_a_touched=today_high is not None and today_high >= prior_vah,
        extreme_b_touched=today_low is not None and today_low <= prior_val,
        label_a=specs_phase1.PRECONDITION_VAH_FIRST,
        label_b=specs_phase1.PRECONDITION_VAL_FIRST,
    )
    on_precondition: str | None = None
    if onh is not None and onl is not None:
        on_precondition = _resolve_precondition(
            extreme_a_touched=today_high is not None and today_high >= onh,
            extreme_b_touched=today_low is not None and today_low <= onl,
            label_a=specs_phase1.PRECONDITION_ONH_FIRST,
            label_b=specs_phase1.PRECONDITION_ONL_FIRST,
        )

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
        on_precondition=on_precondition,
        va_precondition=va_precondition,
        book_stale=book_stale,
        book_stale_days=book_stale_days,
        book_source_date=book_source_date,
        book_stale_note=book_stale_note,
    )


@dataclass(frozen=True)
class MatchedScenario:
    """A book cell matched against the live opening context, tagged
    `confirmed`/`confirmation-pending` (spec.md "Study B — Prior-Day Value
    Area", "Confirmation stratum narrows the cell").

    `conditional` (spe-dynamic-conditional-probabilities) — the SAME book's
    dynamic/sequential cell(s) matching TODAY's ALREADY-REALIZED precondition
    for this book's study family (see `match_conditional_scenarios`),
    exposing the base P̂ (this scenario's own `p_hat`) and the conditional
    (updated) P̂ side by side. Always `[]` (never fabricated) when no
    precondition has fired yet, the book has no matching conditional cell,
    or the matching cell is itself `INSUFFICIENT_DATA` (still surfaced, just
    honestly labeled via its own `status`)."""

    cell_key: str
    filters: dict[str, Any]
    n: int
    p_hat: float | None
    ci_low: float | None
    ci_high: float | None
    method: str | None
    status: str
    confirmation: str
    conditional: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cell_key": self.cell_key,
            "filters": self.filters,
            "n": self.n,
            "p_hat": self.p_hat,
            "ci": {"low": self.ci_low, "high": self.ci_high, "method": self.method},
            "status": self.status,
            "confirmation": self.confirmation,
            "conditional": self.conditional,
        }


# spe-dynamic-conditional-probabilities — which conditional "family" each
# study's book carries, keyed by `book.study_id` (mirrors `runner.py`'s
# `specs_phase1.CONDITIONAL_CONTEXT_*` constants). Study D/E/F books never
# carry conditional cells (this change's scope is A/B/C) — absent from this
# map, `_match_conditional_cells` degrades to `[]` for them.
_STUDY_ID_TO_CONDITIONAL_FAMILY: dict[str, str] = {
    "A": specs_phase1.CONDITIONAL_CONTEXT_ON,
    "B": specs_phase1.CONDITIONAL_CONTEXT_VA,
    "C": specs_phase1.CONDITIONAL_CONTEXT_IB,
}


# JD C2 WARNING (spe-dynamic-conditional-probabilities) — the live "on"
# precondition is detected against the PRIOR FULL UTC DAY high/low
# (`on_basis` = `ON_BASIS_PRIOR_FULL_UTC_DAY`, see module docstring "Batch 5
# extension"), a strict SUPERSET of the mined `on|<precondition>::...`
# cells' configurable overnight window (default last 8h of D-1, Phase 1 has
# no live registry key isolating that exact window — see `_resolve_vol_
# regime_bucket`-style honest-unavailability notes elsewhere in this
# package). Alignment (recomputing the live precondition against the SAME
# window) is preferred but not available in Phase 1, so this discloses the
# basis divergence on every "on"-family conditional entry instead of
# silently pairing a full-day-derived badge with an 8h-window-mined P̂ —
# spec.md "The system MUST NEVER invent numbers" extends to never implying
# two mismatched windows are the same one.
ON_PRECONDITION_BASIS_DIVERGES_FROM_MINED_WINDOW = ON_BASIS_PRIOR_FULL_UTC_DAY


def _cell_summary(cell: Cell, *, precondition_basis: str | None = None) -> dict[str, Any]:
    return {
        "cell_key": cell.cell_key,
        "precondition": cell.filters.get("precondition"),
        "outcome_key": cell.filters.get("outcome_key"),
        "n": cell.n,
        "p_hat": cell.outcomes.p_hat,
        "ci": {
            "low": cell.outcomes.ci_low,
            "high": cell.outcomes.ci_high,
            "method": cell.outcomes.method,
        },
        "status": cell.status,
        "unconditional": cell.filters.get("unconditional"),
        "precondition_basis": precondition_basis,
    }


def _match_conditional_cells(context: LiveContext, book: ProbabilityBook) -> list[dict[str, Any]]:
    """The book's conditional cells matching TODAY's realized precondition
    for `book`'s own study family. `[]` (never a guess) when: the context is
    degraded, the book's `study_id` has no conditional family (D/E/F, or
    Study C's `ib` family — Phase 1 has no live IB tracker, see module
    docstring "Batch 5 extension"), no precondition has fired yet for that
    family, or the book simply has no cell for the fired precondition."""
    if context.degraded:
        return []
    family = _STUDY_ID_TO_CONDITIONAL_FAMILY.get(book.study_id)
    if family is None:
        return []
    precondition = {
        specs_phase1.CONDITIONAL_CONTEXT_ON: context.on_precondition,
        specs_phase1.CONDITIONAL_CONTEXT_VA: context.va_precondition,
        # Phase 1: no live IB tracker publishes a first-N-minutes-only
        # high/low, so `context` has no `ib_precondition` field — this
        # family always degrades to `[]` today (forward-compatible: it
        # slots in unchanged once a live IB tracker exists).
        specs_phase1.CONDITIONAL_CONTEXT_IB: None,
    }.get(family)
    if precondition is None:
        return []

    # JD C2 — only the "on" family's live detection diverges from the
    # miner's window (see the constant docstring above); "va" is detected
    # against the book's OWN `live_prior_day_vp` (the exact VA the miner
    # used, JD Round 1 FIX 1) and "ib" never reaches here (Phase 1 has no
    # live IB tracker at all).
    precondition_basis = (
        ON_PRECONDITION_BASIS_DIVERGES_FROM_MINED_WINDOW
        if family == specs_phase1.CONDITIONAL_CONTEXT_ON
        else None
    )

    matches = [
        _cell_summary(cell, precondition_basis=precondition_basis)
        for cell in book.cells
        if cell.filters.get("conditional") is True
        and cell.filters.get("context") == family
        and cell.filters.get("precondition") == precondition
    ]
    return sorted(matches, key=lambda d: d["cell_key"])


def match_conditional_scenarios(
    context: LiveContext, book: ProbabilityBook
) -> list[dict[str, Any]]:
    """Public entry point (spe-dynamic-conditional-probabilities) — the
    live-consumption hook for a book's dynamic/sequential cells, usable
    standalone for books whose base `match_scenarios` never matches anything
    (e.g. Study A/C books, whose base cell filter key isn't
    `opening_context` — see `match_scenarios`'s own docstring). Thin wrapper
    around `_match_conditional_cells`, kept as a distinct public name so a
    caller (e.g. `research_routes.py`) can request "just the conditional
    layer" for ANY book without re-deriving family/precondition resolution
    itself."""
    return _match_conditional_cells(context, book)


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
    degrades honestly").

    Every returned scenario also carries `conditional` (spe-dynamic-
    conditional-probabilities) — this SAME book's dynamic/sequential cell(s)
    for TODAY's already-realized precondition (see
    `match_conditional_scenarios`), resolved ONCE per call and attached to
    every scenario this book produces."""
    if context.degraded or context.opening_context is None:
        return []

    conditional_cells = _match_conditional_cells(context, book)

    out: list[MatchedScenario] = []
    for cell in book.cells:
        if cell.filters.get("conditional") is True:
            continue  # conditional cells are surfaced via `conditional`, never as a base match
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
                conditional=conditional_cells,
            )
        )
    return out
