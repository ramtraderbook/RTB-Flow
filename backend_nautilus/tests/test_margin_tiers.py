"""Unit tests for backend_nautilus.backtest.margin_tiers.

Covers: tier resolution (boundary determinism), the closed-form liquidation
formula (LONG/SHORT, vs a hand-verified Binance-cross reference example),
the iterative tier-consistent search (same-bracket fast path + cross-bracket
convergence), and the non-convergent/pathological-table exhaustion fallback
(R2-003).
"""

from __future__ import annotations

import logging

import pytest

from backend_nautilus.backtest import margin_tiers
from backend_nautilus.backtest.margin_tiers import (
    MarginTier,
    MarginTierTable,
    liquidation_price,
    maintenance_tier,
    solve_liquidation_price,
)


# ── Table load / provenance ─────────────────────────────────────────────────


def test_table_loads_with_version_and_provenance():
    table = margin_tiers.get_table()
    assert table.version
    assert table.source_url
    assert table.retrieved_date
    assert table.symbol == "BTCUSDT"
    assert len(table.brackets) >= 2
    # Sorted ascending, mmr non-decreasing (the documented monotonicity
    # precondition for solve_liquidation_price's iterative search).
    notionals = [b.max_notional for b in table.brackets]
    assert notionals == sorted(notionals)
    mmrs = [b.mmr for b in table.brackets]
    assert mmrs == sorted(mmrs)


# ── Tier resolution boundaries ──────────────────────────────────────────────


def test_maintenance_tier_within_first_bracket():
    mmr, ma = maintenance_tier(1_000.0)
    table = margin_tiers.get_table()
    first = table.brackets[0]
    assert mmr == first.mmr
    assert ma == first.ma


def test_maintenance_tier_at_exact_boundary_is_inclusive_upper():
    table = margin_tiers.get_table()
    first = table.brackets[0]
    second = table.brackets[1]
    mmr, ma = maintenance_tier(first.max_notional)
    # Inclusive upper bound: exactly at the boundary resolves to the FIRST
    # bracket, not the next one — no ambiguous double-match.
    assert mmr == first.mmr
    assert ma == first.ma
    mmr2, ma2 = maintenance_tier(first.max_notional + 1.0)
    assert (mmr2, ma2) == (second.mmr, second.ma)


def test_maintenance_tier_beyond_last_bracket_falls_back_to_last():
    table = margin_tiers.get_table()
    last = table.brackets[-1]
    mmr, ma = maintenance_tier(last.max_notional * 100)
    assert (mmr, ma) == (last.mmr, last.ma)


# ── Closed-form liquidation formula ─────────────────────────────────────────


def test_long_liquidation_price_below_entry():
    # 10x LONG, entry 50_000, qty 0.02 (notional 1_000, tier1 mmr=0.4%, ma=0),
    # wallet balance = margin ~100 + a bit of buffer.
    liq = liquidation_price(
        wallet_balance=105.0, entry_price=50_000.0, qty=0.02, side="LONG",
        mmr=0.004, ma=0.0,
    )
    assert 0.0 < liq < 50_000.0


def test_short_liquidation_price_above_entry():
    liq = liquidation_price(
        wallet_balance=105.0, entry_price=50_000.0, qty=0.02, side="SHORT",
        mmr=0.004, ma=0.0,
    )
    assert liq > 50_000.0


def test_higher_leverage_moves_liquidation_closer_to_entry():
    # Lower wallet balance (higher effective leverage for the same position)
    # must produce a liq price CLOSER to entry for a LONG.
    liq_low_lev = liquidation_price(
        wallet_balance=500.0, entry_price=50_000.0, qty=0.02, side="LONG",
        mmr=0.004, ma=0.0,
    )
    liq_high_lev = liquidation_price(
        wallet_balance=105.0, entry_price=50_000.0, qty=0.02, side="LONG",
        mmr=0.004, ma=0.0,
    )
    assert liq_high_lev > liq_low_lev  # closer to the 50_000 entry


def test_liquidation_formula_matches_reference_example():
    # Reference (Binance-style cross liq derivation, hand-verified):
    # LONG entry=50_000, qty=1.0 (notional 50_000, tier1 mmr=0.4%, ma=0),
    # WB=2_000 (4% margin ~ 25x). Cross formula:
    #   liq = (WB + ma - qty*entry) / (qty*(mmr-1))
    #       = (2000 + 0 - 50000) / (1.0*(0.004-1))
    #       = -48000 / -0.996 = 48192.77108...
    liq = liquidation_price(
        wallet_balance=2_000.0, entry_price=50_000.0, qty=1.0, side="LONG",
        mmr=0.004, ma=0.0,
    )
    assert liq == pytest.approx(48192.771084337346, rel=1e-9)

    # SHORT mirror: liq = (WB + ma + qty*entry) / (qty*(mmr+1))
    #             = (2000 + 0 + 50000) / (1.0*1.004) = 51792.828685...
    liq_short = liquidation_price(
        wallet_balance=2_000.0, entry_price=50_000.0, qty=1.0, side="SHORT",
        mmr=0.004, ma=0.0,
    )
    assert liq_short == pytest.approx(51792.82868525897, rel=1e-9)


def test_liquidation_price_degenerate_zero_qty_returns_zero():
    assert liquidation_price(100.0, 50_000.0, 0.0, "LONG", 0.004, 0.0) == 0.0


# ── Iterative tier-consistent search (D-006) ────────────────────────────────


def test_solve_same_bracket_converges_first_iteration():
    # Small position: entry and liq notional both comfortably inside tier 1.
    liq = solve_liquidation_price(
        wallet_balance=105.0, entry_price=50_000.0, qty=0.02, side="LONG",
    )
    table = margin_tiers.get_table()
    tier1 = table.brackets[0]
    # Cross-check against the closed-form tier-1 answer directly.
    expected = liquidation_price(105.0, 50_000.0, 0.02, "LONG", tier1.mmr, tier1.ma)
    assert liq == pytest.approx(expected)


def test_solve_cross_tier_resolves_to_liq_notional_bracket():
    table = margin_tiers.get_table()
    tier1 = table.brackets[0]
    tier2 = table.brackets[1]
    # Construct a position whose ENTRY notional sits in tier 1 but whose
    # LIQ notional (qty * liq) crosses into tier 2 — e.g. a large qty at a
    # modest entry price with just enough wallet balance that the liq price
    # multiplied by qty exceeds tier1.max_notional.
    qty = tier1.max_notional / 40_000.0  # entry notional == tier1's cap exactly
    liq = solve_liquidation_price(
        wallet_balance=50.0, entry_price=40_000.0, qty=qty, side="LONG",
    )
    assert liq > 0.0
    liq_notional = qty * liq
    # Genuinely cross-tier: the solved liq notional must land OUTSIDE tier1's
    # bracket (this fixture is only a meaningful D-006 regression test if it is).
    assert liq_notional > tier1.max_notional
    # The final answer must be self-consistent: the tier resolved AT the
    # solved liq notional must match the tier actually used to compute it.
    mmr_at_liq, ma_at_liq = maintenance_tier(liq_notional)
    assert (mmr_at_liq, ma_at_liq) == (tier2.mmr, tier2.ma)
    expected = liquidation_price(50.0, 40_000.0, qty, "LONG", mmr_at_liq, ma_at_liq)
    assert liq == pytest.approx(expected, rel=1e-6)


def test_solve_liquidation_price_degenerate_zero_qty():
    assert solve_liquidation_price(100.0, 50_000.0, 0.0, "LONG") == 0.0


# ── Non-convergent / pathological table exhaustion (R2-003) ────────────────


class _NonMonotonicTable:
    """A 2-bracket table whose mmr DECREASES with notional — violates the
    documented monotonicity precondition. With the wb/entry/qty chosen in the
    test below, tier1's solved liq notional lands in tier2's bracket and
    tier2's solved liq notional lands back in tier1's bracket — an infinite
    bounce that exhausts MAX_TIER_ITERS without ever reaching a fixed point."""

    def __init__(self):
        self.brackets = [
            MarginTier(max_notional=100.0, mmr=0.5, ma=0.0),
            MarginTier(max_notional=1_000_000.0, mmr=0.01, ma=0.0),
        ]

    def maintenance_tier(self, notional: float) -> MarginTier:
        for bracket in self.brackets:
            if notional <= bracket.max_notional:
                return bracket
        return self.brackets[-1]


def test_non_convergent_table_exhausts_and_returns_conservative_candidate(
    monkeypatch, caplog
):
    fake_table = _NonMonotonicTable()
    monkeypatch.setattr(margin_tiers, "get_table", lambda: fake_table)

    with caplog.at_level(logging.DEBUG, logger="backend_nautilus.backtest.margin_tiers"):
        liq = solve_liquidation_price(
            wallet_balance=440.0, entry_price=500.0, qty=1.0, side="LONG",
        )

    # Verified by hand: tier2(mmr=0.01) -> liq=60.606... (notional in tier1's
    # bracket) -> switch -> tier1(mmr=0.5) -> liq=120.0 (notional in tier2's
    # bracket) -> switch -> ... oscillates for all MAX_TIER_ITERS. The
    # conservative candidate is the HIGHER-mmr tier1 result (120.0), which
    # sits closer to entry (more pessimistic) than tier2's 60.606... would.
    assert liq == pytest.approx(120.0)
    assert any("MAX_TIER_ITERS exhausted" in rec.message for rec in caplog.records)
