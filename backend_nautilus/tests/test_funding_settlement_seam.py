"""Tests for the funding-settlement accrual seam (`_accrue_funding`) in
`yaml_signal_strategy.py` (Group 2, T2.5).

Uses the lightweight `YAMLSignalStrategy.__new__` harness pattern already
established in test_liquidation_halt_golden.py — no kernel-backed
BacktestEngine required. `funding_rates.get_rate` is monkeypatched with a
synthetic in-memory table so these tests never touch the real loader/file.

**Known coverage limitation (JD-B-003/JA-C-005, R2-001):** the async-dispatch
race this module's design.md describes (a bracket-fill event interleaved with
`on_bar`'s funding accrual inside a REAL `BacktestEngine`'s event queue) is
NOT reproducible here — that requires a live `BacktestEngine` replaying real
aggTrades data, which this unit-test module intentionally does not depend on.
`test_stamp_set_by_real_on_order_filled_bracket_fill` below drives the actual
`on_order_filled` bracket-fill branch (the real event PRODUCER of the
`_funding_intrabar_fill_entry_time_ns` stamp) end-to-end, which proves the
stamp is populated with the correct holder's `entry_time` when the real
producer fires. It does NOT exercise the async engine-dispatch ordering
itself — that is a CI-only follow-up requiring a kernel-backed integration
test with recorded aggTrades, tracked separately. Do not read this module as
covering the async-dispatch tripwire; it covers holder-identity resolution
only.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend_nautilus.backtest import funding_rates
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)

_GRID_MS = funding_rates.FUNDING_GRID_MS  # R2-002: single source of truth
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
    """Every 8h boundary maps to rate 0.0001 unless overridden per-test.

    Also fakes `table_meta()` as PRESENT (JA-C-002/R1-002 gate added to
    `_accrue_funding`: a genuinely absent table now short-circuits accrual
    entirely) — these tests exercise a present-but-synthetic table, never the
    real absent-on-fresh-clone case (see
    test_absent_table_short_circuits_without_spurious_missing_count below,
    which explicitly overrides this back to None)."""
    rates = {_GRID_MS: 0.0001, _GRID_MS * 2: 0.0001, _GRID_MS * 3: 0.0001}

    def _get_rate(b_ms):
        return rates.get(int(b_ms))

    monkeypatch.setattr(funding_rates, "get_rate", _get_rate)
    monkeypatch.setattr(
        funding_rates, "table_meta",
        lambda: {"retrieved_at_utc": "2026-07-12T00:00:00+00:00", "rows": len(rates)},
    )
    return rates


# ── Gate / first-bar seed ────────────────────────────────────────────────


def test_first_bar_seeds_cursor_charges_nothing():
    strat = _bare_funding_strategy()
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat._funding_prev_bar_close_ms == _GRID_MS
    assert strat.funding_windows_charged == 0


def test_broken_table_at_gate_fail_softs_not_crashes(monkeypatch):
    """JD3-A-001 regression guard: a BROKEN/corrupt table on disk makes the
    gate's `table_meta()` presence probe raise `FundingTableError` (the loader's
    first touch). `_accrue_funding` must catch it, disable accrual for the run
    (`_funding_table_error` set), and NEVER let the raise propagate out into
    `on_bar` and crash the backtest."""
    def _raises():
        raise funding_rates.FundingTableError("corrupt table: row off 8h grid")

    monkeypatch.setattr(funding_rates, "table_meta", _raises)
    strat = _bare_funding_strategy()
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed (returns pre-gate)
    # Second bar reaches the gate → table_meta() raises → must fail-soft, not raise.
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))  # settlement bar
    assert strat._funding_table_error is not None
    assert strat.funding_windows_missing == 0  # disabled, not spuriously counted


def test_flag_off_makes_zero_loader_calls_even_with_broken_table(monkeypatch):
    """JD3-A-002: a flag-OFF (or compat/live) run must make ZERO loader calls,
    so even a broken table on disk cannot crash it — the lane/flag gate is
    checked BEFORE the `table_meta()` probe."""
    calls = {"n": 0}

    def _counting_raises():
        calls["n"] += 1
        raise funding_rates.FundingTableError("should never be reached")

    monkeypatch.setattr(funding_rates, "table_meta", _counting_raises)
    strat = _bare_funding_strategy(funding_settlement_enabled=False)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))  # would cross a boundary
    assert calls["n"] == 0
    assert strat._funding_table_error is None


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


# ── Stamp cleared on gate-fail early return (JA-C-006) ───────────────────


def test_intrabar_stamp_cleared_on_gate_fail_early_return():
    """JA-C-006: the per-bar-scoped intrabar-fill stamp must be cleared even
    when `_accrue_funding` exits via the gate-fail early return (flag off /
    wrong lane / table broken) — not just at the two other clearing sites
    (no-boundaries return, normal end-of-call). A stale stamp leaking across
    a gate-fail return into a later bar's call would let a later,
    now-eligible call wrongly treat a LONG-STALE fill as "just drained"."""
    strat = _bare_funding_strategy(funding_settlement_enabled=False)  # gate fails
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed (first-bar path)
    strat._funding_intrabar_fill_entry_time_ns = 12_345
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))  # now reaches the gate check
    assert strat._funding_intrabar_fill_entry_time_ns is None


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


def test_zero_remaining_quantity_skips_never_charges_full_entry_size():
    """JA-C-007: `remaining_quantity == 0` (explicitly present, maybe-flat
    position) must SKIP the window (funding_windows_skipped_no_qty), not
    fall through to charging the FULL original `entry_quantity` — the old
    code's `else` branch only triggered when remaining_quantity was falsy,
    which incorrectly included 0.0 alongside None."""
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(
        entry_time_ms=0, entry_quantity=10.0, remaining_quantity=0.0,
    )
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_skipped_no_qty == 1
    assert strat.funding_windows_charged == 0
    assert strat._native_open_trade["accrued_funding"] == 0.0


def test_none_remaining_quantity_still_falls_back_to_entry_quantity():
    """Companion sanity: `remaining_quantity is None` (attribute genuinely
    absent/never tracked) is UNCHANGED — still falls back to entry_quantity,
    unlike the explicit `<= 0` case above."""
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(
        entry_time_ms=0, entry_quantity=10.0, remaining_quantity=None,
    )
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_charged == 1
    # cf = -1 * 10.0 * 60000 * 0.0001 = -60.0
    assert strat._native_open_trade["accrued_funding"] == pytest.approx(-60.0)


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
    """R3-004/JD-B-002-adjacent: this is the actual JA2-001-class regression
    guard — it must call the REAL `on_stop()`, not just comment that it was
    simulated. JA2-001's guarantee is that funding counters SURVIVE a real
    on_stop() (a report read AFTER stop must still see the run's totals);
    only a subsequent on_start()/`_reset_funding_run_state()` zeroes them."""
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_charged == 1

    # Real on_stop(): a kernel-less __new__ harness has no registered kernel,
    # so guard any kernel-only side effects it may attempt — the funding
    # counters must not be touched by it either way.
    try:
        strat.on_stop()
    except Exception:
        # Defensive: on_stop may reach for kernel-only state (self.cache,
        # self.clock, ...) absent in this lightweight harness. The
        # JA2-001 guarantee under test is specifically that funding
        # counters are untouched by on_stop, regardless of whether other
        # kernel-dependent cleanup inside it can run here.
        pass

    # JA2-001 guarantee: funding counters SURVIVE the real on_stop() call —
    # a post-stop report read must still see this run's totals.
    assert strat.funding_windows_charged == 1
    assert strat._funding_prev_bar_close_ms == _GRID_MS

    # Simulate a fresh on_start on the SAME instance.
    strat._reset_funding_run_state()
    assert strat.funding_windows_charged == 0
    assert strat.funding_total == 0.0
    assert strat._funding_prev_bar_close_ms is None
    assert strat._funding_intrabar_fill_entry_time_ns is None
    assert strat._funding_table_error is None


# ── Absent table short-circuit (JA-C-002/R1-002) ─────────────────────────


def test_absent_table_short_circuits_without_spurious_missing_count(monkeypatch):
    """JA-C-002/R1-002: a genuinely ABSENT table (`table_meta() is None` —
    fresh clone, owner never ran the downloader) must short-circuit the
    accrual entirely, NOT fall through and accumulate `funding_windows_missing`
    per crossed boundary as if this were a run with a real-but-gappy table.
    Without this, the runner's post-run `funding_modeled=False` would
    contradict a strategy-level counter dump that looks like a modeled run
    with gaps."""
    monkeypatch.setattr(funding_rates, "table_meta", lambda: None)
    calls = []
    monkeypatch.setattr(
        funding_rates, "get_rate", lambda b: calls.append(b) or 0.0001
    )
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))  # would cross boundary

    assert calls == []  # get_rate never called — short-circuited before the loop
    assert strat.funding_windows_missing == 0
    assert strat.funding_windows_charged == 0
    assert strat._native_open_trade["accrued_funding"] == 0.0


def test_table_present_but_gappy_still_counts_missing_normally(monkeypatch):
    """Sanity companion: when the table IS present (table_meta() is not
    None) but a specific boundary's rate is genuinely missing, the existing
    `funding_windows_missing` accounting is UNCHANGED — only the
    genuinely-ABSENT-table case is short-circuited."""
    monkeypatch.setattr(
        funding_rates, "table_meta",
        lambda: {"retrieved_at_utc": "x", "rows": 1},
    )
    monkeypatch.setattr(funding_rates, "get_rate", lambda b: None)
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))

    assert strat.funding_windows_missing == 1
    assert strat.funding_windows_charged == 0


# ── Position flip across a settlement boundary (R3-005c) ────────────────


def test_position_flip_same_bar_charges_only_the_new_open_holder():
    """(c) close+reopen on the SAME bar (a same-bar re-entry): while the OLD
    position is stashed pending its `on_position_closed` echo, a NEW position
    is already `_native_open_trade`. The holder discriminator must charge
    the single correct holder — the NEW open position — and must NOT
    double-charge or misattribute to the stashed old one."""
    strat = _bare_funding_strategy()
    old_stash = _open_trade(entry_time_ms=0, accrued_funding=0.0)
    old_stash["status"] = "OPEN"  # still OPEN — PositionClosed echo not yet processed
    new_open = _open_trade(entry_time_ms=0, accrued_funding=0.0)
    strat._native_ledger_trade_pending_close = old_stash
    strat._native_open_trade = new_open
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))  # seed
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))  # settlement bar

    assert strat.funding_windows_charged == 1
    # The NEW open holder is charged.
    assert new_open["accrued_funding"] != 0.0
    # The stashed OLD holder is untouched — no double-charge/misattribution.
    assert old_stash["accrued_funding"] == 0.0


# ── Real event-producer stamp (JD-B-003/JA-C-005) ────────────────────────


def _funding_bracket_strategy() -> YAMLSignalStrategy:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


def _bracket_fill_event(
    *,
    quantity: float,
    commission: float,
    ts_event: int,
    client_order_id: str,
    order_side: str,
    last_px: float = 50_000.0,
    position_id: str = "POS-1",
) -> SimpleNamespace:
    return SimpleNamespace(
        ts_event=ts_event,
        client_order_id=client_order_id,
        order_id="OID-" + client_order_id,
        position_id=position_id,
        order_side=order_side,
        last_px=last_px,
        last_qty=quantity,
        commission=commission,
    )


def test_stamp_set_by_real_on_order_filled_bracket_fill():
    """JD-B-003/JA-C-005: drive the REAL `on_order_filled` bracket-fill
    branch end-to-end (the actual event producer) instead of pre-setting
    `_funding_intrabar_fill_entry_time_ns` on a harness. Proves the stamp is
    populated with the CORRECT holder's `entry_time` when the real SL/TP
    bracket-leg fill fires — not merely that a manually-stashed value is read
    correctly downstream. See module docstring for the async-dispatch
    coverage limitation this test does NOT claim to close."""
    strat = _funding_bracket_strategy()
    strat._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT-SL"})

    ENTRY_TS = 1_773_148_200_000_000_000
    strat.on_order_filled(
        _bracket_fill_event(
            quantity=0.05, commission=0.01, ts_event=ENTRY_TS,
            client_order_id="CID-ENTRY", order_side="BUY",
        )
    )
    entry_time = strat._native_open_trade["entry_time"]
    assert entry_time == ENTRY_TS

    strat._native_bracket_exits = True
    strat._bracket_sl_id = "CID-EXIT-SL"
    assert strat._funding_intrabar_fill_entry_time_ns is None

    EXIT_TS = ENTRY_TS + 60_000_000_000  # 60s later
    strat.on_order_filled(
        _bracket_fill_event(
            quantity=0.05, commission=0.01, ts_event=EXIT_TS,
            client_order_id="CID-EXIT-SL", order_side="SELL",
            last_px=49_000.0,
        )
    )

    # Stamped from the REAL holder's entry_time, via the real fill dispatch —
    # not a value the test itself placed there.
    assert strat._funding_intrabar_fill_entry_time_ns == entry_time
