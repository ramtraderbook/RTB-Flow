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

from backend_nautilus.backtest import margin_tiers
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

from backend_nautilus.tests.test_liquidation_halt_golden import (
    _bare_liquidation_strategy,
    _mock_order_factory,
)


def _bare_liquidation_strategy_for_on_bar(**kwargs) -> YAMLSignalStrategy:
    """Extends `_bare_liquidation_strategy` with the extra state `on_bar`'s
    5m branch reads (E1/C1): bar types, registry, exit-loop bookkeeping, and
    MTM-drawdown state — so the REAL `on_bar` method (not a manual
    `_check_liquidation` call) can be driven end-to-end."""
    strat = _bare_liquidation_strategy(**kwargs)
    strat._bar_type_5m = "5m"
    strat._bar_type_4h = "4h"
    strat._config.registry = SimpleNamespace(get=lambda key: {"ohlcv_close": 50_000.0}.get(key))
    strat._exit_check_bars = 0
    strat._same_bar_sl_tp_bars = 0
    strat._native_max_mtm_drawdown_abs = 0.0
    strat._native_max_mtm_drawdown_pct = 0.0
    strat._pending_native_entry = None
    strat._last_bar_close_price = None
    strat._current_position = SimpleNamespace(current_sl=None, tp1_price=None)
    strat._evaluate = Mock()
    return strat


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

    # H2 fix (R3-006/JA-005): this was a bare `assert` (stripped under
    # `python -O`, silently disabling the invariant check) — now an explicit
    # `raise RuntimeError`.
    with pytest.raises(RuntimeError):
        with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
            of.return_value = _mock_order_factory()
            strat._fire_liquidation_halt(snapshot)


# ── E1: real on_bar ordering (R3-001 CRITICAL) ──────────────────────────────


def test_on_bar_halt_fires_after_exit_loop_and_suppresses_evaluate():
    """Drives the REAL `on_bar` (not a manual `_check_liquidation` call) with
    an open native position that survives the exit loop and a bar that
    breaches liq: asserts the halt fires AFTER the exit loop and
    `_evaluate` (new-entry evaluation) is SUPPRESSED for that bar."""
    strat = _bare_liquidation_strategy_for_on_bar(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]
    # Exit loop never closes the position (mirrors "no SL/TP/condition due").
    strat._check_exit_at_price = Mock(return_value=False)

    # ts_event chosen (like the golden harness's default entry_time=1e9) so
    # this bar's OPEN (bar_close_ms - 300_000ms) sits well AFTER the
    # position's entry_time (1_000_000_000 ns = 1s) -- a realistic epoch gap,
    # not the entry-bar-guard's mid-bar case (see G1/test_mid_bar_entry_*).
    bar = SimpleNamespace(
        bar_type="5m", ts_event=1_500_000_000_000,  # ts_event(ns) -> bar close 1_500_000ms
        low=liq - 1.0, high=50_100.0, close=50_050.0,
    )

    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = _mock_order_factory()
        YAMLSignalStrategy.on_bar(strat, bar)

    # (1) sampled BEFORE the exit loop: the bar-start snapshot exists and
    # reflects the position that was open at bar-start.
    assert strat._pos_open_at_bar_start is True
    # (2)/(3): the halt fired (post-exit-loop) and suppressed _evaluate.
    assert strat._liq_halt_fired_this_bar is True
    strat._evaluate.assert_not_called()
    strat._check_exit_at_price.assert_called()  # exit loop DID run first


def test_on_bar_snapshot_sampled_before_exit_loop_closes_it():
    """If the exit loop closes the position intrabar (TP fires), the
    bar-start snapshot must ALREADY have been captured before that close —
    proving ordering point (1). The subsequent halt cannot fire (position
    flat), but the disclosure (breach_but_escaped) still fires using the
    pre-captured bar-start snapshot, and `_evaluate` runs normally."""
    strat = _bare_liquidation_strategy_for_on_bar(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]

    def _exit_closes_position(price, ts, skip_condition_exits=False):
        strat._native_open_trade = None  # simulates a TP exit closing intrabar
        return True

    strat._check_exit_at_price = Mock(side_effect=_exit_closes_position)

    bar = SimpleNamespace(
        bar_type="5m", ts_event=5_000_000_000,
        low=liq - 1.0, high=50_100.0, close=50_050.0,
    )

    YAMLSignalStrategy.on_bar(strat, bar)

    # The bar-start snapshot was captured BEFORE the exit loop ran — it
    # must be non-None even though the position is flat by the time
    # `_check_liquidation` runs.
    assert strat._liq_snapshot_bar_start is not None
    assert strat._liq_snapshot_bar_start["liq"] == pytest.approx(liq)
    assert strat._liq_halt_fired_this_bar is False
    assert strat.breach_but_escaped == 1
    # Halt did not fire this bar -> _evaluate must still run.
    strat._evaluate.assert_called_once()


# ── C1: --no-liquidation-halt gates the BAR-START snapshot too (R4-002) ────


def test_on_bar_halt_disabled_never_computes_bar_start_snapshot():
    strat = _bare_liquidation_strategy_for_on_bar(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0, liquidation_halt_enabled=False,
    )
    strat._check_exit_at_price = Mock(return_value=False)
    strat._compute_liq_snapshot = Mock(wraps=strat._compute_liq_snapshot)

    bar = SimpleNamespace(
        bar_type="5m", ts_event=5_000_000_000,
        low=1.0, high=50_100.0, close=50_050.0,  # would breach ANY plausible liq
    )

    YAMLSignalStrategy.on_bar(strat, bar)

    # With the flag OFF, `_compute_liq_snapshot` (which internally calls
    # margin_tiers.get_table()/solve_liquidation_price()) must NEVER be
    # invoked — neither for the bar-start sample nor inside
    # `_check_liquidation` — so a bad/unloadable MMR table cannot crash a
    # run with the rollback flag set.
    strat._compute_liq_snapshot.assert_not_called()
    assert strat._liq_snapshot_bar_start is None
    assert strat._liq_halt_fired_this_bar is False
    strat._evaluate.assert_called_once()


# ── D1/JA2-001: liquidation-halt-scoped state survives on_stop, resets on ──
# ── on_start (R3-005 CRITICAL + report-read regression guard) ──────────────


def test_on_stop_preserves_liquidation_halt_state_for_the_report():
    """JA2-001: `on_stop` must NOT clear report-facing halt state — it runs
    during `engine.end()` BEFORE `run_backtest_nautilus.py::
    _annotate_native_execution_metrics` reads `breach_but_escaped` /
    `_liq_table_error` from the strategy instance to build the CLI report.
    Clearing them in `on_stop` silently zeroed those fields at report time,
    permanently disabling the [BREACH-BUT-ESCAPED] / [LIQUIDATION HALT
    DISABLED] disclosure banners. The new contract: on_stop leaves them
    untouched; on_start resets them for the next run."""
    strat = _bare_liquidation_strategy(side="LONG")
    strat._native_open_trade = None  # force the flat-and-idle on_stop branch
    strat._current_position = None  # no branch in on_stop should engage
    strat._pending_native_entry = None
    strat.native_trade_history = []
    strat.signals = []
    strat._native_ledger_trade_pending_close = None
    strat.breach_but_escaped = 3
    strat._liq_halt_fired_this_bar = True
    strat._pos_open_at_bar_start = True
    strat._liq_snapshot_bar_start = {"side": "LONG", "liq": 1.0}
    strat._liq_table_error = "some prior failure"
    strat.liquidation_flatten_failed = 2
    strat._native_liquidated_position_id = "P-1"
    strat._pending_native_entry = None

    YAMLSignalStrategy.on_stop(strat)

    # Report-facing fields STILL hold this run's values after on_stop —
    # including _native_liquidated_position_id, whose D-008 timeout reset
    # also moved from on_stop to on_start (JA2-001).
    assert strat.breach_but_escaped == 3
    assert strat._liq_table_error == "some prior failure"
    assert strat.liquidation_flatten_failed == 2
    assert strat._native_liquidated_position_id == "P-1"


def test_on_start_resets_liquidation_halt_state():
    """A reused strategy instance must still get a clean run — the reset
    moved from on_stop to on_start (JA2-001), but the determinism guarantee
    (R3-005) must hold."""
    strat = _bare_liquidation_strategy(side="LONG")
    strat.breach_but_escaped = 3
    strat._liq_halt_fired_this_bar = True
    strat._pos_open_at_bar_start = True
    strat._liq_snapshot_bar_start = {"side": "LONG", "liq": 1.0}
    strat._liq_table_error = "some prior failure"
    strat.liquidation_flatten_failed = 2
    strat._native_liquidated_position_id = "P-1"

    # Drive the ACTUAL production reset helper that on_start invokes (JA3-001 —
    # not a re-implementation of the reset lines). Deleting the resets from
    # `_reset_liquidation_halt_run_state` now fails this test.
    strat._reset_liquidation_halt_run_state()

    assert strat.breach_but_escaped == 0
    assert strat._liq_halt_fired_this_bar is False
    assert strat._pos_open_at_bar_start is False
    assert strat._liq_snapshot_bar_start is None
    assert strat._liq_table_error is None
    assert strat.liquidation_flatten_failed == 0
    assert strat._native_liquidated_position_id is None


def test_on_start_invokes_the_reset_helper():
    """Mutation guard (JA3-001): `on_start` must actually CALL
    `_reset_liquidation_halt_run_state` — otherwise a reused instance would
    keep stale per-run halt state. Source-level so it can't be faked."""
    import inspect

    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    src = inspect.getsource(YAMLSignalStrategy.on_start)
    assert "_reset_liquidation_halt_run_state()" in src


def test_metrics_annotation_sees_breach_but_escaped_after_on_stop():
    """JA2-001 regression guard: the values `on_stop` leaves in place must
    be exactly what a subsequent metrics-annotation read (mirroring
    `run_backtest_nautilus.py`'s `strategy.breach_but_escaped` /
    `strategy._liq_table_error` getattr reads) would observe — i.e. NOT
    wiped before the report reads them."""
    strat = _bare_liquidation_strategy(side="LONG")
    strat._native_open_trade = None
    strat._current_position = None
    strat._pending_native_entry = None
    strat.native_trade_history = []
    strat.signals = []
    strat._native_ledger_trade_pending_close = None
    strat.breach_but_escaped = 2
    strat._liq_table_error = "MarginTableError: bad table"

    YAMLSignalStrategy.on_stop(strat)

    # Mirrors run_backtest_nautilus.py::_annotate_native_execution_metrics'
    # reads of strategy state after on_stop/engine.end() has run.
    breach_but_escaped = int(getattr(strat, "breach_but_escaped", 0) or 0)
    liq_table_error = getattr(strat, "_liq_table_error", None)

    assert breach_but_escaped == 2
    assert liq_table_error == "MarginTableError: bad table"


# ── F: bracket-mode SL escape stands the halt down (JA-003) ────────────────


def test_bracket_sl_stands_down_liquidation_when_sl_breached_first():
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    strat._native_bracket_exits = True
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]
    strat._liq_snapshot_bar_start = snapshot
    # Protective SL sits above liq (correct risk setup) and the bar breaches
    # BOTH the SL and liq.
    sl = liq + 500.0
    strat._current_position = SimpleNamespace(current_sl=sl, tp1_price=None)
    # JA2-003 / JD-B-004: a WORKING venue-side bracket SL order must exist
    # for the stand-down to engage — `current_sl` bookkeeping alone is not
    # sufficient proof.
    strat._bracket_sl_id = "O-BRACKET-SL-1"

    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = _mock_order_factory()
        strat._check_liquidation(bar_low=liq - 1.0, bar_high=50_100.0)

    # The SL would have filled first at the real venue -- no halt fires, and
    # the case is disclosed metric-only.
    assert strat._liq_halt_fired_this_bar is False
    strat.submit_order.assert_not_called()
    assert strat.breach_but_escaped == 1
    assert strat._native_open_trade is not None


def test_bracket_sl_does_not_stand_down_without_a_working_sl_order():
    """JA2-003 / JD-B-004 regression guard: `current_sl` bookkeeping alone
    (no live `_bracket_sl_id`) must NOT stand the halt down — if the bracket
    SL was rejected/cancelled while `current_sl` stayed populated, deferring
    to it would mask a REAL liquidation."""
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    strat._native_bracket_exits = True
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]
    strat._liq_snapshot_bar_start = snapshot
    sl = liq + 500.0
    strat._current_position = SimpleNamespace(current_sl=sl, tp1_price=None)
    strat._bracket_sl_id = None  # no working venue-side SL order

    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = _mock_order_factory()
        strat._check_liquidation(bar_low=liq - 1.0, bar_high=50_100.0)

    # No working SL order to defer to -> the halt fires.
    assert strat._liq_halt_fired_this_bar is True
    strat.submit_order.assert_called_once()


def test_bracket_sl_does_not_stand_down_when_sl_not_breached():
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    strat._native_bracket_exits = True
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]
    # SL far below liq — the bar breaches liq but NOT the (much lower) SL.
    sl = liq - 10_000.0
    strat._current_position = SimpleNamespace(current_sl=sl, tp1_price=None)

    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = _mock_order_factory()
        strat._check_liquidation(bar_low=liq - 1.0, bar_high=50_100.0)

    assert strat._liq_halt_fired_this_bar is True
    strat.submit_order.assert_called_once()


def test_bracket_sl_standdown_does_not_apply_outside_bracket_mode():
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    strat._native_bracket_exits = False  # compat/legacy bar-close exits
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]
    sl = liq + 500.0
    strat._current_position = SimpleNamespace(current_sl=sl, tp1_price=None)

    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = _mock_order_factory()
        strat._check_liquidation(bar_low=liq - 1.0, bar_high=50_100.0)

    # Fallback to current (firing) behavior outside native bracket mode.
    assert strat._liq_halt_fired_this_bar is True


# ── G1: entry-bar robustness under the latency knob (JA-004) ───────────────


def test_mid_bar_entry_under_latency_is_not_halt_eligible():
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]
    strat._liq_snapshot_bar_start = snapshot
    # `_last_bar_close_ms` = 1_500_000 (from the harness) -> this bar's OPEN
    # is 1_500_000 - 300_000 = 1_200_000 ms = 1_200_000_000_000 ns. Simulate
    # a latency-delayed fill landing STRICTLY inside this bar's window.
    strat._native_open_trade["entry_time"] = 1_200_000_500_000  # > bar_open_ns

    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = _mock_order_factory()
        strat._check_liquidation(bar_low=liq - 1.0, bar_high=50_100.0)

    # Not halt-eligible -- the position has not genuinely survived a full
    # bar of exposure yet. Disclosed via breach_but_escaped (bar-start
    # snapshot was still captured).
    assert strat._liq_halt_fired_this_bar is False
    strat.submit_order.assert_not_called()
    assert strat.breach_but_escaped == 1
    assert strat._native_open_trade is not None


def test_boundary_entry_at_exact_bar_open_is_still_halt_eligible():
    """A normal ZERO-latency fill lands EXACTLY at the bar-open boundary
    (bars are contiguous) -- must NOT be caught by the entry-bar guard, or
    the halt would never fire on the bar immediately after a normal entry.
    """
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]
    strat._native_open_trade["entry_time"] = 1_200_000_000_000  # == bar_open_ns exactly

    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = _mock_order_factory()
        strat._check_liquidation(bar_low=liq - 1.0, bar_high=50_100.0)

    assert strat._liq_halt_fired_this_bar is True


def test_liq_entry_this_bar_fails_closed_on_missing_bar_clock():
    """JA2-005: a missing/zero `_last_bar_close_ms` must fail CLOSED — treat
    the position as entry-this-bar (NOT halt-eligible) — rather than the
    prior fail-open `not bar_close_ms -> return False` (halt-eligible).
    Unreachable in practice (on_bar always sets `_last_bar_close_ms` before
    this is called), but the safer default if it ever isn't."""
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    strat._last_bar_close_ms = None

    assert strat._liq_entry_this_bar({"side": "LONG"}) is True


# ── J3: exact-boundary breach test (R3-008) ─────────────────────────────────


def test_bar_low_exactly_at_liq_fires_inclusive():
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]

    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = _mock_order_factory()
        strat._check_liquidation(bar_low=liq, bar_high=50_100.0)

    assert strat._liq_halt_fired_this_bar is True


# ── A4: a bad/unloadable MMR table disables the halt gracefully (R4-001) ──


def test_margin_table_error_disables_halt_gracefully_never_crashes():
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.margin_tiers.solve_liquidation_price",
        side_effect=margin_tiers.MarginTableError("tier 8: ma-continuity invariant violated"),
    ):
        snapshot = strat._compute_liq_snapshot()  # must not raise

    assert snapshot is None
    assert strat._liq_table_error == "tier 8: ma-continuity invariant violated"

    # Second failure must not re-raise either, and must not clobber the
    # recorded reason.
    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.margin_tiers.solve_liquidation_price",
        side_effect=margin_tiers.MarginTableError("tier 8: ma-continuity invariant violated"),
    ):
        snapshot2 = strat._compute_liq_snapshot()
    assert snapshot2 is None


def test_generic_exception_from_solver_also_disables_halt_gracefully():
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.margin_tiers.solve_liquidation_price",
        side_effect=ValueError("unexpected"),
    ):
        snapshot = strat._compute_liq_snapshot()  # must not raise

    assert snapshot is None
    assert "unexpected" in strat._liq_table_error


def test_bar_low_epsilon_above_liq_does_not_fire():
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=1.0,
        entry_fee=20.0, equity=2_000.0,
    )
    snapshot = strat._compute_liq_snapshot()
    liq = snapshot["liq"]

    strat._check_liquidation(bar_low=liq + 1e-6, bar_high=50_100.0)

    assert strat._liq_halt_fired_this_bar is False
    strat.submit_order.assert_not_called()


# ── B: Degenerate-Position Guard — wb<=0, NOT wb-fee<=0 (JD-B-001/JA-002) ──


def test_degenerate_guard_uses_wb_not_wb_minus_fee_twice():
    """Boundary test that DISTINGUISHES the old (buggy) `wb-fee<=0` formula
    from the fixed `wb<=0` formula. Construct equity in the band
    `(entry_fee_open, 2*entry_fee_open]`: the OLD guard would skip (wb-fee
    <= 0 -> None); the FIXED guard must proceed to a valid snapshot because
    `wb` (already net of the fee) is > 0.
    """
    entry_fee = 20.0
    # equity chosen so wb = equity - entry_fee is strictly positive (new
    # guard passes) but wb - entry_fee (double-subtracted) would be <= 0
    # (old guard would have skipped): equity in (fee, 2*fee].
    equity = 35.0  # wb = 35 - 20 = 15 (>0); wb - fee = 15 - 20 = -5 (<=0, old bug)
    strat = _bare_liquidation_strategy(
        side="LONG", entry_price=50_000.0, entry_quantity=0.001,
        entry_fee=entry_fee, equity=equity,
    )
    snapshot = strat._compute_liq_snapshot()
    assert snapshot is not None
    assert snapshot["wb"] == pytest.approx(15.0)
