"""Unit tests for backend_nautilus.backtest.margin_tiers.

Covers: tier resolution (boundary determinism), the closed-form liquidation
formula (LONG/SHORT, vs a hand-verified Binance-cross reference example),
the iterative tier-consistent search (same-bracket fast path + cross-bracket
convergence), and the non-convergent/pathological-table exhaustion fallback
(R2-003).
"""

from __future__ import annotations

import json
import logging

import pytest

from backend_nautilus.backtest import margin_tiers
from backend_nautilus.backtest.margin_tiers import (
    MarginTableError,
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


def test_solve_liquidation_price_raises_when_best_never_populated(monkeypatch):
    """JD-B-002: the `best is None` exhaustion guard must FAIL LOUD with an
    explicit `RuntimeError`, not a bare `assert` (stripped under `python
    -O`). Force the otherwise-unreachable `best is None` branch by
    monkeypatching `MAX_TIER_ITERS` to 0 so the search loop body never runs."""
    fake_table = _NonMonotonicTable()
    monkeypatch.setattr(margin_tiers, "get_table", lambda: fake_table)
    monkeypatch.setattr(margin_tiers, "MAX_TIER_ITERS", 0)

    with pytest.raises(RuntimeError, match="MAX_TIER_ITERS exhausted"):
        solve_liquidation_price(
            wallet_balance=440.0, entry_price=500.0, qty=1.0, side="LONG",
        )


# ── Live-verified Binance schedule regression pin ──────────────────────────


def test_live_verified_btcusdt_schedule_and_continuity():
    table = margin_tiers.get_table()
    assert table.version == "3"
    assert table.source_url == (
        "https://www.binance.com/en/futures/trading-parameters/perpetual/leverage-margin"
    )
    assert table.retrieved_date == "2026-09-02"
    assert table.verify_against_live_binance is False
    assert [(b.max_notional, b.mmr, b.ma) for b in table.brackets] == [
        (300_000.0, 0.004, 0.0),
        (800_000.0, 0.005, 300.0),
        (3_000_000.0, 0.0065, 1_500.0),
        (12_000_000.0, 0.01, 12_000.0),
        (70_000_000.0, 0.02, 132_000.0),
        (100_000_000.0, 0.025, 482_000.0),
        (230_000_000.0, 0.05, 2_982_000.0),
        (480_000_000.0, 0.1, 14_482_000.0),
        (600_000_000.0, 0.125, 26_482_000.0),
        (800_000_000.0, 0.15, 41_482_000.0),
        (1_200_000_000.0, 0.25, 121_482_000.0),
        (1_800_000_000.0, 0.5, 421_482_000.0),
    ]
    for previous, current in zip(table.brackets, table.brackets[1:]):
        expected_ma = previous.ma + (current.mmr - previous.mmr) * previous.max_notional
        assert current.ma == pytest.approx(expected_ma)


# ── A2: schema + sanity validation raises MarginTableError ─────────────────


def _write_table(tmp_path, brackets, **overrides):
    payload = {
        "version": "test",
        "source_url": "https://example.invalid",
        "retrieved_date": "2026-01-01",
        "symbol": "BTCUSDT",
        "brackets": brackets,
    }
    payload.update(overrides)
    path = tmp_path / "table.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def test_load_table_missing_file_raises_margin_table_error(tmp_path):
    with pytest.raises(MarginTableError):
        margin_tiers._load_table(str(tmp_path / "does_not_exist.json"))


def test_load_table_malformed_json_raises_margin_table_error(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(MarginTableError):
        margin_tiers._load_table(str(path))


def test_load_table_missing_key_raises_margin_table_error(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"brackets": [{"max_notional": 1000, "mmr": 0.01}]}),
                     encoding="utf-8")  # missing "ma"
    with pytest.raises(MarginTableError):
        margin_tiers._load_table(str(path))


def test_load_table_empty_brackets_raises():
    with pytest.raises(MarginTableError):
        margin_tiers._validate_table(
            MarginTierTable([], version="x", source_url="", retrieved_date="", symbol="X"),
            "test.json",
        )


def test_load_table_non_increasing_notional_raises(tmp_path):
    path = _write_table(tmp_path, [
        {"max_notional": 1000, "mmr": 0.01, "ma": 0},
        {"max_notional": 1000, "mmr": 0.02, "ma": 10},  # not strictly increasing
    ])
    with pytest.raises(MarginTableError, match="strictly increasing"):
        margin_tiers._load_table(path)


def test_load_table_mmr_out_of_range_raises(tmp_path):
    path = _write_table(tmp_path, [
        {"max_notional": 1000, "mmr": 0.0, "ma": 0},  # not in (0, 1]
    ])
    with pytest.raises(MarginTableError, match=r"mmr"):
        margin_tiers._load_table(path)


def test_load_table_mmr_decreasing_raises(tmp_path):
    path = _write_table(tmp_path, [
        {"max_notional": 1000, "mmr": 0.05, "ma": 0},
        {"max_notional": 2000, "mmr": 0.01, "ma": 0},  # decreasing
    ])
    with pytest.raises(MarginTableError, match="non-decreasing"):
        margin_tiers._load_table(path)


def test_load_table_ma_continuity_violation_raises(tmp_path):
    # tier1 -> tier2: expected ma2 = 0 + (0.010 - 0.004) * 1000 = 6.0, not 999.
    path = _write_table(tmp_path, [
        {"max_notional": 1000, "mmr": 0.004, "ma": 0},
        {"max_notional": 2000, "mmr": 0.010, "ma": 999},
    ])
    with pytest.raises(MarginTableError, match="continuity"):
        margin_tiers._load_table(path)


def test_load_table_ma_continuity_within_tolerance_passes(tmp_path):
    # Same as above but with the CORRECT continuity-consistent value.
    path = _write_table(tmp_path, [
        {"max_notional": 1000, "mmr": 0.004, "ma": 0},
        {"max_notional": 2000, "mmr": 0.010, "ma": 6.0},
    ])
    table = margin_tiers._load_table(path)
    assert len(table.brackets) == 2


def test_load_table_reads_verify_against_live_binance_flag(tmp_path):
    path = _write_table(
        tmp_path,
        [{"max_notional": 1000, "mmr": 0.004, "ma": 0}],
        _verify_against_live_binance=False,
    )
    table = margin_tiers._load_table(path)
    assert table.verify_against_live_binance is False
