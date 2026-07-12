"""Tests for the funding-settlement accrual seam (`_accrue_funding`) in
`yaml_signal_strategy.py` (Group 2, T2.5).

Uses the lightweight `YAMLSignalStrategy.__new__` harness pattern already
established in test_liquidation_halt_golden.py — no kernel-backed
BacktestEngine required. `funding_rates.get_rate` is monkeypatched with a
synthetic in-memory table so these tests never touch the real loader/file.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend_nautilus.backtest import funding_rates
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

_GRID_MS = 28_800_000
_NS_PER_MS = 1_000_000


def _bar(ts_event_ms: int, close: float) -> SimpleNamespace:
    return SimpleNamespace(ts_event=ts_event_ms * _NS_PER_MS, close=close)


def _bare_funding_strategy(
    *,
    funding_settlement_enabled: bool = True,
    execution_mode: str = "nautilus_trade_fill",
    live_mode: bool = False,
    sim=None,
) -> YAMLSignalStrategy:
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._sim = sim
    strat._config = SimpleNamespace(
        execution_mode=execution_mode,
        live_mode=live_mode,
        backtest_config=BacktestConfig(
            strategy_file="",
            funding_settlement_enabled=funding_settlement_enabled,
        ),
    )
    strat._native_open_trade = None
    strat._native_ledger_trade_pending_close = None
    strat._pending_native_exit = None
    strat._funding_prev_bar_close_ms = None
    strat._funding_intrabar_fill_entry_time_ns = None
    strat._funding_table_error = None
    strat.funding_windows_charged = 0
    strat.funding_windows_missing = 0
    strat.funding_windows_skipped_inflight = 0
    strat.funding_windows_skipped_no_qty = 0
    strat.funding_ambiguous_charged = 0
    strat.liq_guard_skips_funding_depleted = 0
    strat.funding_total = 0.0
    strat._funding_missing_warned = False
    strat._funding_no_qty_warned = False
    strat._funding_depleted_warned = False
    return strat


def _open_trade(
    *,
    entry_time_ms: int,
    entry_side: str = "BUY",
    entry_quantity: float = 1.0,
    remaining_quantity=None,
    accrued_funding: float = 0.0,
) -> dict:
    return {
        "entry_time": entry_time_ms * _NS_PER_MS,
        "entry_side": entry_side,
        "entry_quantity": entry_quantity,
        "remaining_quantity": remaining_quantity,
        "accrued_funding": accrued_funding,
        "status": "OPEN",
    }


@pytest.fixture(autouse=True)
def _fake_funding_table(monkeypatch):
    """Every 8h boundary maps to rate 0.0001 unless overridden per-test."""
    rates = {_GRID_MS: 0.0001, _GRID_MS * 2: 0.0001, _GRID_MS * 3: 0.0001}

    def _get_rate(b_ms):
        return rates.get(int(b_ms))

    monkeypatch.setattr(funding_rates, "get_rate", _get_rate)
    return rates


# ── Gate / first-bar seed ────────────────────────────────────────────────


def test_first_bar_seeds_cursor_charges_nothing():
    strat = _bare_funding_strategy()
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat._funding_prev_bar_close_ms == _GRID_MS
    assert strat.funding_windows_charged == 0


def test_flat_no_holder_no_charge_no_bucket():
    strat = _bare_funding_strategy()
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed
    strat._accrue_funding(_bar(_GRID_MS + 300_000, 60_000.0))  # crosses boundary, flat
    assert strat.funding_windows_charged == 0
    assert strat.funding_windows_missing == 0
    assert strat.funding_windows_skipped_inflight == 0
    assert strat.funding_windows_skipped_no_qty == 0


def test_flag_disabled_is_pure_noop_zero_loader_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(
        funding_rates, "get_rate", lambda b: calls.append(b) or 0.0001
    )
    strat = _bare_funding_strategy(funding_settlement_enabled=False)
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed
    strat._accrue_funding(_bar(_GRID_MS + 300_000, 60_000.0))  # would cross boundary
    assert calls == []  # R4-002: zero loader calls when flag off
    assert strat.funding_windows_charged == 0
    assert strat._native_open_trade["accrued_funding"] == 0.0


# ── Plain open-trade charge ──────────────────────────────────────────────


def test_open_trade_charged_at_settlement_long_positive_rate_debits():
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0, entry_side="BUY", entry_quantity=1.0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))  # settlement bar
    assert strat.funding_windows_charged == 1
    # LONG, rate>0 -> debit (negative cash flow).
    assert strat._native_open_trade["accrued_funding"] < 0.0
    assert strat.funding_total < 0.0


def test_short_mirrors_long_sign():
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0, entry_side="SELL", entry_quantity=1.0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    # SHORT, rate>0 -> credit.
    assert strat._native_open_trade["accrued_funding"] > 0.0


# ── Rejected-exit-rides-on: plain open case, no deferral machinery needed ──


def test_rejected_exit_rides_on_charges_normally_via_open_case():
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    # Simulate a rejected exit: _pending_native_exit stays set (kept alive by
    # _handle_exit_rejection, per design), source is NOT bracket_fill.
    strat._pending_native_exit = {"reason": "stop_loss", "source": None}
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_charged == 1
    assert strat.funding_ambiguous_charged == 0  # not a bracket_fill source


# ── ADR-0008 conservative ambiguity ──────────────────────────────────────


def test_adr0008_ambiguous_bracket_fill_charges_and_annotates():
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    strat._pending_native_exit = {"reason": "stop_loss", "source": "bracket_fill"}
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_charged == 1
    assert strat.funding_ambiguous_charged == 1


# ── Condition-exit-on-settlement-bar: stash CHARGE (R2-001) ─────────────


def test_condition_exit_settlement_bar_charges_the_stash():
    strat = _bare_funding_strategy()
    strat._native_open_trade = None
    strat._native_ledger_trade_pending_close = _open_trade(entry_time_ms=0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_charged == 1
    assert strat._native_ledger_trade_pending_close["accrued_funding"] != 0.0
    # Stash charge is never annotated ambiguous (only open-trade bracket case is).
    assert strat.funding_ambiguous_charged == 0


def test_stash_only_charges_while_status_open():
    strat = _bare_funding_strategy()
    strat._native_open_trade = None
    stash = _open_trade(entry_time_ms=0)
    stash["status"] = "CLOSED"
    strat._native_ledger_trade_pending_close = stash
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_charged == 0


# ── Bracket-fill-on-settlement-bar SKIP (intrabar drained fill) ─────────


def test_bracket_fill_drained_skips_via_inflight_stamp():
    strat = _bare_funding_strategy()
    strat._native_open_trade = None
    strat._native_ledger_trade_pending_close = None
    # Position held before this bar and filled a bracket exit intrabar —
    # stamped, both slots None now (fully drained pre on_bar).
    strat._funding_intrabar_fill_entry_time_ns = 0
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_skipped_inflight == 1
    assert strat.funding_windows_charged == 0
    # Stamp cleared at the end of the call.
    assert strat._funding_intrabar_fill_entry_time_ns is None


def test_stamp_stale_future_entry_time_does_not_skip():
    strat = _bare_funding_strategy()
    strat._native_open_trade = None
    strat._native_ledger_trade_pending_close = None
    # Stamp set AFTER the boundary (entry post-boundary) — should not skip.
    strat._funding_intrabar_fill_entry_time_ns = (_GRID_MS + 1) * _NS_PER_MS
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_skipped_inflight == 0
    assert strat.funding_windows_charged == 0


# ── Units regression (R2-003): ns entry_time vs ms boundary ─────────────


def test_units_regression_ns_entry_time_vs_ms_boundary():
    strat = _bare_funding_strategy()
    # entry_time stored as raw ns (large number); boundary is int-ms.
    # A naive raw ns-vs-ms comparison (entry_time > b_ms) would ALWAYS be
    # True (ns values are ~1e6x larger), wrongly treating every position as
    # "entered after the boundary" and skipping every charge. The correct
    # `entry_time // 1_000_000 <= b_ms` must charge normally.
    strat._native_open_trade = _open_trade(entry_time_ms=_GRID_MS - 1)
    entry_time_ns_raw = strat._native_open_trade["entry_time"]
    assert entry_time_ns_raw > _GRID_MS  # sanity: raw ns > ms boundary value
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_charged == 1  # correct ms-domain comparison charges


# ── Gap-entry no-retro-charge (JA-004) ───────────────────────────────────


def test_gap_entry_no_retro_charge():
    strat = _bare_funding_strategy()
    # Entry happens strictly AFTER the boundary crossed in this call.
    strat._native_open_trade = _open_trade(entry_time_ms=_GRID_MS + 1)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))  # boundary crossed here, but entry is AFTER
    assert strat.funding_windows_charged == 0


def test_mid_hold_gap_boundaries_are_charged():
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed
    # Simulate a data gap spanning TWO boundaries in one call — position
    # entered before both, mid-hold gap boundaries ARE charged.
    strat._accrue_funding(_bar(_GRID_MS * 2 + 300_000, 60_000.0))
    assert strat.funding_windows_charged == 2


# ── Missing rate ──────────────────────────────────────────────────────────


def test_missing_rate_increments_missing_bucket(monkeypatch):
    monkeypatch.setattr(funding_rates, "get_rate", lambda b: None)
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_missing == 1
    assert strat.funding_windows_charged == 0
    assert strat._native_open_trade["accrued_funding"] == 0.0


# ── No-qty skip (R2-007) ─────────────────────────────────────────────────


def test_no_qty_skip_never_fabricates():
    strat = _bare_funding_strategy()
    trade = _open_trade(entry_time_ms=0)
    trade["entry_quantity"] = None
    trade["remaining_quantity"] = None
    strat._native_open_trade = trade
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_skipped_no_qty == 1
    assert strat.funding_windows_charged == 0


def test_remaining_quantity_preferred_over_entry_quantity_deferred_partial():
    """JA-002: qty source is LIVE remaining_quantity, never entry_quantity,
    during a deferred-partial window."""
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(
        entry_time_ms=0, entry_quantity=10.0, remaining_quantity=3.0
    )
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    # cf = -1 * 3.0 * 60000 * 0.0001 = -18.0 (NOT -60.0, which would use entry_quantity=10)
    assert strat._native_open_trade["accrued_funding"] == pytest.approx(-18.0)


# ── Multi-settlement accumulation across >=3 boundaries ─────────────────


def test_multi_settlement_accumulation_three_boundaries():
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed
    strat._accrue_funding(_bar(_GRID_MS * 3 + 300_000, 60_000.0))  # crosses 3 boundaries
    assert strat.funding_windows_charged == 3
    assert strat._native_open_trade["accrued_funding"] == pytest.approx(3 * -0.0001 * 1.0 * 60_000.0)


# ── Counter exclusivity (R2-005/JD-B-202) ────────────────────────────────


def test_counter_exclusivity_sum_matches_in_scope_boundaries():
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed
    strat._accrue_funding(_bar(_GRID_MS * 3 + 300_000, 60_000.0))  # 3 in-scope boundaries
    total = (
        strat.funding_windows_charged
        + strat.funding_windows_missing
        + strat.funding_windows_skipped_inflight
        + strat.funding_windows_skipped_no_qty
    )
    assert total == 3


# ── Reused-instance reset (JD-B-203) ─────────────────────────────────────


def test_reused_instance_reset_gives_fresh_counters():
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_charged == 1

    # Simulate on_stop: nothing clears state here (design contract — reset
    # is on_start ONLY). Counters remain readable post-"stop".
    assert strat.funding_windows_charged == 1

    # Simulate a fresh on_start on the SAME instance.
    strat._reset_funding_run_state()
    assert strat.funding_windows_charged == 0
    assert strat.funding_total == 0.0
    assert strat._funding_prev_bar_close_ms is None
    assert strat._funding_intrabar_fill_entry_time_ns is None
    assert strat._funding_table_error is None
