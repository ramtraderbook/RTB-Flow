"""Binance USDT-M cross-margin liquidation-price accessor (BTCUSDT).

Reads the versioned maintenance-margin-rate (MMR) tier table
(`data/binance_btcusdt_usdtm_mmr.json`) and exposes:

- ``maintenance_tier(notional)``          — resolve (mmr, ma) for a notional.
- ``liquidation_price(...)``              — closed-form LONG/SHORT liq price
  for a GIVEN tier.
- ``solve_liquidation_price(...)``        — bounded iterative tier-consistent
  search (the tier at entry notional is not necessarily the tier at the
  SOLVED liquidation notional on large excursions — see design.md D-006).

Used by the bar-close liquidation-halt seam in
``backend_nautilus/signals/yaml_signal_strategy.py`` (native lane only, v1).
See ``openspec/changes/2026-07-12-nautilus-liquidation-halt/design.md`` for
the full derivation and the tier-consistency iterative-search rationale.

**MMR-monotonicity precondition.** The iterative search in
``solve_liquidation_price`` assumes the tier table's ``mmr`` is
non-decreasing in notional (Binance's published schedule is monotone by
construction). If a future/edited table violates this, the search still
terminates deterministically within ``MAX_TIER_ITERS`` and returns the most
conservative (highest-mmr) candidate seen, rather than looping or returning
an optimistic price — see the exhaustion branch below.

**Last-price proxy.** The backtester has no mark-price series, so callers
pass ``bar.low``/``bar.high`` as a documented proxy for mark price. This is a
revisable v1 default, not a claim of exact venue mark-price fidelity.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

MAX_TIER_ITERS = 8

_DATA_PATH = os.path.join(
    os.path.dirname(__file__), "data", "binance_btcusdt_usdtm_mmr.json"
)


@dataclass(frozen=True)
class MarginTier:
    """One maintenance-margin bracket: notional range → (mmr, ma)."""

    max_notional: float
    mmr: float
    ma: float


class MarginTierTable:
    """Loaded, sorted view of the versioned MMR tier table."""

    def __init__(self, brackets: List[MarginTier], version: str, source_url: str,
                 retrieved_date: str, symbol: str):
        # Sorted ascending by max_notional — required for deterministic
        # first-match tier resolution and for the monotonicity precondition
        # to be checkable/assumed.
        self.brackets = sorted(brackets, key=lambda b: b.max_notional)
        self.version = version
        self.source_url = source_url
        self.retrieved_date = retrieved_date
        self.symbol = symbol

    def maintenance_tier(self, notional: float) -> MarginTier:
        """Return the first bracket whose ``max_notional >= notional``.

        Deterministic boundary handling: a notional exactly equal to a
        bracket boundary resolves to THAT bracket (inclusive upper bound),
        never the next one — no ambiguous double-match.
        """
        for bracket in self.brackets:
            if notional <= bracket.max_notional:
                return bracket
        # Notional exceeds every bracket in the table — fall back to the
        # last (highest-notional, highest-mmr) bracket rather than raising,
        # so a pathological/huge position still resolves deterministically
        # to the most conservative tier available.
        return self.brackets[-1]


_TABLE: Optional[MarginTierTable] = None


def _load_table(path: str = _DATA_PATH) -> MarginTierTable:
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    brackets = [
        MarginTier(
            max_notional=float(b["max_notional"]),
            mmr=float(b["mmr"]),
            ma=float(b["ma"]),
        )
        for b in raw["brackets"]
    ]
    return MarginTierTable(
        brackets=brackets,
        version=str(raw.get("version", "")),
        source_url=str(raw.get("source_url", "")),
        retrieved_date=str(raw.get("retrieved_date", "")),
        symbol=str(raw.get("symbol", "")),
    )


def get_table() -> MarginTierTable:
    """Return the module-level singleton table, loading it on first use."""
    global _TABLE
    if _TABLE is None:
        _TABLE = _load_table()
    return _TABLE


def maintenance_tier(notional: float) -> Tuple[float, float]:
    """Resolve ``(mmr, ma)`` for a given notional. See ``MarginTierTable``."""
    tier = get_table().maintenance_tier(notional)
    return tier.mmr, tier.ma


def liquidation_price(
    wallet_balance: float,
    entry_price: float,
    qty: float,
    side: str,
    mmr: float,
    ma: float,
) -> float:
    """Closed-form cross-margin liquidation price for a GIVEN tier.

    ``side`` is ``"LONG"`` or ``"SHORT"``. Formula (design.md "Liquidation
    Formula", both judges independently verified against Binance's cross
    formula):

        side_sign = +1 (LONG) / -1 (SHORT)
        liq = (WB + ma - side_sign * qty * entry) / (qty * (mmr - side_sign))

    Returns 0.0 (degenerate — caller must guard ``liq > 0``) if ``qty`` is
    non-positive.
    """
    if qty <= 0.0:
        return 0.0
    side_sign = 1.0 if side == "LONG" else -1.0
    denom = qty * (mmr - side_sign)
    if denom == 0.0:
        return 0.0
    numer = wallet_balance + ma - side_sign * qty * entry_price
    return numer / denom


def solve_liquidation_price(
    wallet_balance: float,
    entry_price: float,
    qty: float,
    side: str,
) -> float:
    """Bounded iterative tier-consistent liquidation-price search (D-006).

    Seeds the tier from entry notional, solves ``liq``, then re-resolves the
    tier at the SOLVED liq notional; repeats until a fixed point (tier
    unchanged) or ``MAX_TIER_ITERS`` is exhausted. On exhaustion, returns the
    most conservative (highest-mmr) candidate seen across all iterations —
    never loops indefinitely, never returns an optimistic price on a
    non-convergent/pathological table (R2-003).
    """
    if qty <= 0.0:
        return 0.0
    table = get_table()
    tier = table.maintenance_tier(qty * entry_price)
    best: Optional[Tuple[MarginTier, float]] = None
    for _ in range(MAX_TIER_ITERS):
        liq = liquidation_price(wallet_balance, entry_price, qty, side, tier.mmr, tier.ma)
        if liq <= 0.0:
            return liq
        if best is None or tier.mmr > best[0].mmr:
            best = (tier, liq)
        tier2 = table.maintenance_tier(qty * liq)
        if tier2 == tier:
            return liq
        tier = tier2
    # Exhausted MAX_TIER_ITERS without a fixed point — only possible on a
    # pathological/non-monotonic table (the monotonicity precondition
    # documented above is violated). Return the conservative candidate
    # (highest mmr = liq price closest to entry = earliest/most-pessimistic
    # liquidation) and log so the run stays auditable.
    assert best is not None  # first iteration always populates `best` when liq > 0
    logger.debug(
        "solve_liquidation_price: MAX_TIER_ITERS exhausted; returning conservative "
        "higher-mmr candidate mmr=%s liq=%s (entry=%s qty=%s side=%s wb=%s)",
        best[0].mmr, best[1], entry_price, qty, side, wallet_balance,
    )
    return best[1]
