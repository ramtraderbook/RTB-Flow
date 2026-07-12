"""Guard/gate tests for the bar-close liquidation halt (native lane v1).

See openspec/changes/2026-07-12-nautilus-liquidation-halt/design.md +
specs/backtest-liquidation-halt/spec.md.

NOTE on scope (R3-002 disclosure): the design's suggested harness for the
in-flight-exit race (R2-001a) is a REAL `BacktestEngine` interleaving that
reproduces the ADR-0008 async-dispatch race, not a manual
`_pending_native_exit` pre-set. Given the scope of this apply pass, the test
below (`test_in_flight_exit_stands_down_the_seam`) verifies the GATE
CONDITION itself (`_pending_native_exit is not None` stands the check down)
with a manual pre-set, which is a necessary but not sufficient regression
guard — it does NOT reproduce the actual async message-bus interleaving.
Extending backend_nautilus/tests/test_native_bracket_*_real_engine.py (which
already drive a real BacktestEngine for adjacent races) with a liquidation
variant is flagged as recommended follow-up, consistent with the design's own
R3-002 escalation note.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

from backend_nautilus.tests.test_liquidation_halt_golden import (
    _bare_liquidation_strategy,
    _mock_order_factory,
)


# ── Native/Backtest-Only Gate (D-002) ───────────────────────────────────────


def test_live_mode_blocks_the_seam():
    strat = _bare_liquidation_strategy(side="LONG", equity=2_000.0)
    strat._config.live_mode = True

    snapshot = strat._compute_liq_snapshot()
    assert snapshot is None

    strat._check_liquidation(bar_low=1.0, bar_high=100_000.0)
    assert strat._liq_halt_fired_this_bar is False
    strat.submit_order.assert_not_called()


def test_compat_lane_blocks_the_seam():
    strat = _bare_liquidation_strategy(side="LONG", equity=2_000.0)
    strat._sim = SimpleNamespace()  # non-None -> compat lane

    snapshot = strat._compute_liq_snapshot()
    assert snapshot is None


def test_execution_mode_other_than_native_blocks_the_seam():
    strat = _bare_liquidation_strategy(side="LONG", equity=2_000.0)
    strat._config.execution_mode = "compat_fixed_slippage"

    snapshot = strat._compute_liq_snapshot()
    assert snapshot is None


# ── In-flight exit stands the seam down (R2-001a) ───────────────────────────


def test_in_flight_exit_stands_down_the_seam():
    """See module docstring: this pins the GATE CONDITION, not the full
    async race — R3-002 flags a real-BacktestEngine harness as follow-up."""
    strat = _bare_liquidation_strategy(side="LONG", entry_price=50_000.0,
                                        entry_quantity=1.0, entry_fee=20.0,
                                        equity=2_000.0)
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]
    # Simulate the ADR-0008 race: a same-tick SL/TP fill already set
    # _pending_native_exit before on_bar's liquidation check runs, while
    # _native_open_trade still reads OPEN (its clearing follow-up hasn't
    # drained from the message bus yet).
    strat._pending_native_exit = {"reason": "stop_loss"}

    strat._check_liquidation(bar_low=liq - 1.0, bar_high=50_100.0)

    assert strat._liq_halt_fired_this_bar is False
    strat.submit_order.assert_not_called()
    # No phantom double-book: the open trade row is untouched.
    assert strat._native_open_trade is not None
    assert strat._native_open_trade["status"] == "OPEN"


# ── Degenerate-Position Guard (R2-004) — never book a liquidation profit ──


def test_wrong_side_liq_is_skipped_long():
    strat = _bare_liquidation_strategy(side="LONG", entry_price=50_000.0,
                                        entry_quantity=1.0, entry_fee=20.0,
                                        equity=2_000.0)
    # Monkeypatch the tier solver to return a non-physical, wrong-side liq
    # (>= entry) for a LONG.
    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.margin_tiers.solve_liquidation_price",
        return_value=60_000.0,
    ):
        snapshot = strat._compute_liq_snapshot()
    assert snapshot is None


def test_wrong_side_liq_is_skipped_short():
    strat = _bare_liquidation_strategy(side="SHORT", entry_price=50_000.0,
                                        entry_quantity=1.0, entry_fee=20.0,
                                        equity=2_000.0)
    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.margin_tiers.solve_liquidation_price",
        return_value=40_000.0,
    ):
        snapshot = strat._compute_liq_snapshot()
    assert snapshot is None


def test_depleted_wallet_is_skipped():
    strat = _bare_liquidation_strategy(side="LONG", entry_price=50_000.0,
                                        entry_quantity=1.0, entry_fee=20.0,
                                        equity=5.0)  # wb - fee <= 0
    snapshot = strat._compute_liq_snapshot()
    assert snapshot is None


# ── breach_but_escaped disclosure (R2-001b / R3-001) ───────────────────────


def test_breach_but_escaped_counts_tp_escape_using_bar_start_snapshot():
    strat = _bare_liquidation_strategy(side="LONG", entry_price=50_000.0,
                                        entry_quantity=1.0, entry_fee=20.0,
                                        equity=2_000.0)
    bar_start_snapshot = strat._compute_liq_snapshot()
    liq = bar_start_snapshot["liq"]
    strat._liq_snapshot_bar_start = bar_start_snapshot

    # TP escape: the exit loop already closed the position this bar (TP fired
    # before the check runs), so _native_open_trade is now None — the halt
    # cannot fire — but the bar's worst price DID breach the bar-start liq.
    strat._native_open_trade = None

    strat._check_liquidation(bar_low=liq - 1.0, bar_high=50_100.0)

    assert strat._liq_halt_fired_this_bar is False
    assert strat.breach_but_escaped == 1
    strat.submit_order.assert_not_called()


def test_breach_but_escaped_not_incremented_when_bar_does_not_breach():
    strat = _bare_liquidation_strategy(side="LONG", entry_price=50_000.0,
                                        entry_quantity=1.0, entry_fee=20.0,
                                        equity=2_000.0)
    bar_start_snapshot = strat._compute_liq_snapshot()
    liq = bar_start_snapshot["liq"]
    strat._liq_snapshot_bar_start = bar_start_snapshot
    strat._native_open_trade = None

    strat._check_liquidation(bar_low=liq + 500.0, bar_high=50_100.0)

    assert strat.breach_but_escaped == 0


def test_breach_but_escaped_not_incremented_when_halt_fires():
    strat = _bare_liquidation_strategy(side="LONG", entry_price=50_000.0,
                                        entry_quantity=1.0, entry_fee=20.0,
                                        equity=2_000.0)
    bar_start_snapshot = strat._compute_liq_snapshot()
    liq = bar_start_snapshot["liq"]
    strat._liq_snapshot_bar_start = bar_start_snapshot

    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = _mock_order_factory()
        strat._check_liquidation(bar_low=liq - 1.0, bar_high=50_100.0)

    assert strat._liq_halt_fired_this_bar is True
    assert strat.breach_but_escaped == 0


def test_entry_bar_restriction_declines_liquidation():
    strat = _bare_liquidation_strategy(side="LONG", entry_price=50_000.0,
                                        entry_quantity=1.0, entry_fee=20.0,
                                        equity=2_000.0)
    strat._pos_open_at_bar_start = False  # position entered THIS bar
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]

    strat._check_liquidation(bar_low=liq - 1.0, bar_high=50_100.0)

    assert strat._liq_halt_fired_this_bar is False
    strat.submit_order.assert_not_called()
    # Position stays open — no halt on the entry bar (v1 conservative scope).
    assert strat._native_open_trade is not None


# ── Flatten swallow: no phantom entry row from the flatten's own fill ─────


def test_flatten_fill_is_swallowed_via_compensating_close_ids():
    strat = _bare_liquidation_strategy(side="LONG", entry_price=50_000.0,
                                        entry_quantity=1.0, entry_fee=20.0,
                                        equity=2_000.0)
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]

    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = _mock_order_factory()
        strat._check_liquidation(bar_low=liq - 1.0, bar_high=50_100.0)

    cid = "CID-LIQ-FLATTEN"
    assert cid in strat._native_compensating_close_ids

    strat._native_ledger = SimpleNamespace(
        record_order_event=Mock(), record_commission=Mock(),
    )
    strat._native_submitted_client_ids = {cid}
    strat.native_orphan_fills = []
    fill_event = SimpleNamespace(
        client_order_id=cid, commission=1.5, ts_event=1_600_000_000_000_000,
        last_px=liq, last_qty=1.0, position_id="POS-1",
        side=SimpleNamespace(value="SELL"),
        venue_order_id="OID-FLATTEN", instrument_id=SimpleNamespace(value="BTCUSDT-PERP.BINANCE"),
    )
    strat._native_overfill_flatten_in_flight = False

    YAMLSignalStrategy.on_order_filled(strat, fill_event)

    # No phantom entry row fabricated from the flatten's own fill.
    assert strat._native_open_trade is None


def test_on_position_closed_echo_no_ops_via_scoped_guard():
    strat = _bare_liquidation_strategy(side="LONG")
    strat._native_liquidated_position_id = "POS-1"
    strat._native_ledger = SimpleNamespace(record_position_event=Mock())
    strat._native_open_trade = None  # already finalized by the synthetic close
    strat._native_ledger_trade_pending_close = None
    strat._native_bracket_exits = False
    strat._native_exit_rejection_count = 0

    event = SimpleNamespace(
        position_id=SimpleNamespace(value="POS-1"),
        avg_px_close=49_000.0, realized_pnl=0.0,
        ts_event=1_600_000_000_000_000,
    )
    YAMLSignalStrategy.on_position_closed(strat, event)

    assert strat._native_liquidated_position_id is None
    assert strat._current_position is None
    assert strat._pending_native_exit is None


def test_on_position_closed_non_matching_pid_is_normal_close():
    strat = _bare_liquidation_strategy(side="LONG")
    # Trade's own position_id matches the event -> this exercises the NORMAL
    # close path (distinct from the liquidated-guard's position id, which
    # deliberately does NOT match here).
    strat._native_liquidated_position_id = "POS-LIQUIDATED"
    strat._native_ledger = SimpleNamespace(
        record_position_event=Mock(), record_equity=Mock(),
    )
    strat._native_ledger_trade_pending_close = None
    strat._native_bracket_exits = False
    strat._native_exit_rejection_count = 0
    strat._open_native_position_id = "POS-1"
    strat._pending_native_exit_reason = "take_profit"

    event = SimpleNamespace(
        position_id=SimpleNamespace(value="POS-1"),
        avg_px_close=50_500.0, realized_pnl=5.0,
        ts_event=1_600_000_000_000_000,
    )
    YAMLSignalStrategy.on_position_closed(strat, event)

    # Guard did NOT intercept (position ids differ) — normal close path
    # handled it (row updated/closed), liquidated-guard left untouched.
    assert strat._native_liquidated_position_id == "POS-LIQUIDATED"
    assert strat._native_open_trade is None  # closed normally


# ── JD-B-R3-001: no concurrent compensating closes for the same swallow ───


def test_no_concurrent_compensating_close_invariant():
    strat = _bare_liquidation_strategy(side="LONG", entry_price=50_000.0,
                                        entry_quantity=1.0, entry_fee=20.0,
                                        equity=2_000.0)
    snapshot = strat._compute_liq_snapshot()
    # Pre-populate the swallow set with the SAME client_order_id the mock
    # order_factory will produce, simulating a stale/duplicate in-flight
    # compensating close for this position.
    strat._native_compensating_close_ids.add("CID-LIQ-FLATTEN")

    with pytest.raises(AssertionError):
        with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
            of.return_value = _mock_order_factory()
            strat._fire_liquidation_halt(snapshot)
