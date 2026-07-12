"""Determinism regression coverage for the bar-close liquidation halt.

Full end-to-end (BacktestEngine, two complete replay runs compared
byte-for-byte) determinism coverage lives in
backend_nautilus/tests/test_backtest_determinism.py's existing harness and is
NOT duplicated here (out of scope for this apply pass — flagged as a
recommended follow-up in the apply report, consistent with T4.5's original
scope). This file pins the two properties that make the seam determinism-safe
by construction:

1. A non-breaching bar is a PURE READ: `_check_liquidation` must not mutate
   ANY strategy/ledger state when no breach occurs (see also
   test_liquidation_halt_golden.py::test_no_breach_is_pure_noop for the single-
   call version) — repeated identically across N calls.
2. `margin_tiers.solve_liquidation_price` (pure arithmetic, bounded iteration,
   no wall-clock/random) returns bit-identical results across repeated calls
   with identical inputs.
"""

from __future__ import annotations

from backend_nautilus.backtest import margin_tiers
from backend_nautilus.tests.test_liquidation_halt_golden import (
    _bare_liquidation_strategy,
)


def test_repeated_non_breaching_checks_are_byte_identical_noops():
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]
    trade_snapshot_0 = dict(strat._native_open_trade)
    equity_0 = strat._native_current_equity

    for _ in range(5):
        strat._check_liquidation(bar_low=liq + 250.0, bar_high=50_100.0)
        assert strat._native_open_trade == trade_snapshot_0
        assert strat._native_current_equity == equity_0
        assert strat._liq_halt_fired_this_bar is False
        assert strat.breach_but_escaped == 0
    strat.submit_order.assert_not_called()


def test_solve_liquidation_price_is_deterministic_across_repeated_calls():
    args = (2_137.42, 51_234.5, 0.734, "SHORT")
    results = [margin_tiers.solve_liquidation_price(*args) for _ in range(10)]
    assert len(set(results)) == 1  # bit-identical every call


def test_solve_liquidation_price_deterministic_across_module_reload_of_table():
    # Force a fresh table load (simulates a fresh process) and confirm the
    # result is identical to the currently-cached singleton's result.
    args = (900.0, 48_000.0, 0.05, "LONG")
    first = margin_tiers.solve_liquidation_price(*args)
    reloaded_table = margin_tiers._load_table()
    orig = margin_tiers._TABLE
    try:
        margin_tiers._TABLE = reloaded_table
        second = margin_tiers.solve_liquidation_price(*args)
    finally:
        margin_tiers._TABLE = orig
    assert first == second
