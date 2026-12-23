"""Item 2 (radioactive ledger split): a full-qty TERMINAL TP1 (tp1_close_pct=100)
that only PARTIALLY fills before a sibling SL closes the remainder must book its
TP portion as its own ``take_profit_1`` leg and the SL remainder as its own
``stop_loss`` leg — not a single merged ``stop_loss`` row.

Context: ``_record_native_partial_close`` already splits a STANDARD partial TP1
(tp1_close_pct < 100) into its own leg + remainder. But a TERMINAL TP1
(tp1_close_pct == 100 → ``_bracket_close_pct == 100``) that only partially fills
took the merge path: the sibling SL fill's
``_finalize_deferred_partial_leg_before_full_close`` returned early on the
``close_pct >= 100`` guard, so the genuine TP1 partial identity was lost into the
SL row (``exit_reason=stop_loss``, ``entry_quantity`` never reduced,
``is_partial`` unset). Money was always correct (aggregate PnL held via the
phantom-row / delta-baseline fixes, mem #2483/#2471); only the PER-REASON
attribution merged.

Fix: ``_finalize_deferred_partial_leg_before_full_close(..., allow_terminal_tp1=True)``
is invoked from the SL/TP2 full-close path so a terminal TP1 partial splits into
its own leg. The condition-exit path (``_submit_native_exit``) keeps its default
(``False``) so its documented single-row contract is unchanged.

This drives the REAL ``YAMLSignalStrategy`` (real config, real ``NativeEventLedger``,
real ``on_order_filled`` bracket path) — NOT a ``__new__``/mirror harness. The
prior attempt broke precisely because a ``__new__`` harness left
``_native_last_realized_pnl`` uninitialised; the real-config ``_build_strategy``
below has it (0.0) and every ledger dependency wired.

MANDATORY GATE — this test proves ALL FIVE invariants with actual numbers:
    (a) quantity conserves: TP1-partial qty + SL-remainder qty == entry qty.
    (b) NO phantom row (no inverted-direction row on a LONG).
    (c) NO orphan OPEN row after the position is flat.
    (d) per-leg PnL is each leg's OWN delta (from its own baseline, not a
        post-mutation Position re-read) and the two legs SUM to the true
        Position.realized_pnl.
    (e) exit_reason correct per leg: take_profit_1 (partial) + stop_loss (remainder).

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_ledger_terminal_tp1_split.py -v
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)
from backend_nautilus.tests._native_stub import open_order


def _build_strategy() -> YAMLSignalStrategy:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


def _fill_event(*, quantity, commission, position_id="POS-1", order_side="BUY",
                client_order_id="CID-ENTRY"):
    return SimpleNamespace(
        ts_event=1_773_148_200_000_000_000,
        client_order_id=client_order_id,
        order_id="OID-1",
        position_id=position_id,
        order_side=order_side,
        last_px=50_000.0,
        last_qty=quantity,
        commission=commission,
    )


def test_terminal_tp1_partial_then_sl_splits_into_two_attributed_legs() -> None:
    """LONG, entry 0.010. TERMINAL TP1 (tp1_close_pct=100) partial-fills 0.006
    across 2 slices (its order never reaches is_closed → deferred). Price hits
    the SL, which closes the 0.004 remainder.

    FAIL-before: a single merged row (entry_quantity=0.010, exit_reason=stop_loss,
    is_partial unset). POST-fix: two attributed legs.
    """
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update(
        {"CID-ENTRY", "CID-EXIT-TP1", "CID-EXIT-SL"}
    )
    # Entry with bracket OFF so _submit_protective_orders (kernel-only) is skipped.
    strategy.on_order_filled(_fill_event(quantity=0.010, commission=0.002))

    # Arm the production bracket path as a live kernel would post-entry, with a
    # TERMINAL TP1 (tp1_close_pct=100 → full-qty TP1, no TP2).
    strategy._native_bracket_exits = True
    strategy._sim = None
    strategy._bracket_tp1_id = "CID-EXIT-TP1"
    strategy._bracket_sl_id = "CID-EXIT-SL"
    strategy._current_position = SimpleNamespace(
        direction="LONG",
        remaining_pct=100.0,
        tp1_hit=False,
        current_sl=49_000.0,
        tp1_price=51_000.0,
        tp2_price=None,
        exit_config=SimpleNamespace(tp1_close_pct=100.0),
    )
    strategy.cancel_order = lambda *a, **k: None  # type: ignore[assignment]

    # TP1 order stays mid-fill (never is_closed) so partial-close keeps deferring.
    fake_tp1_order = open_order("CID-EXIT-TP1")

    def _fake_order(cid):
        # Cython-strict mirror of the real Cache.order (raises on a plain str).
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Argument 'client_order_id' has incorrect type "
                f"(expected ClientOrderId, got {type(cid).__name__})"
            )
        return fake_tp1_order if cid.value == "CID-EXIT-TP1" else SimpleNamespace(is_closed=True)

    # Cumulative Position.realized_pnl at each TP1 partial slice (first leg → the
    # last value IS the TP1 leg's own delta, baseline 0.0).
    tp1_cumulative_slices = [2.0, 4.0]
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as cache_prop:
        cache_prop.return_value = SimpleNamespace(order=_fake_order)

        for cum_pnl in tp1_cumulative_slices:
            strategy.on_order_filled(_fill_event(
                quantity=0.003, commission=0.0006, order_side="SELL",
                client_order_id="CID-EXIT-TP1",
            ))
            strategy.on_position_changed(SimpleNamespace(
                ts_event=1_773_148_300_000_000_000,
                position_id="POS-1",
                signed_qty=0.004,          # true remaining after 0.006 closed
                avg_px_close=51_000.0,
                realized_pnl=cum_pnl,
            ))

        # Still ONE open row + deferred TP1 (no premature split yet).
        assert len(strategy.native_trade_history) == 1
        assert strategy.native_trade_history[0]["status"] == "OPEN"
        assert strategy._native_last_realized_pnl == 4.0

        pos_ref = strategy._current_position  # on_position_closed nulls the attr

        # SL fully closes the remaining 0.004 BTC.
        strategy.on_order_filled(_fill_event(
            quantity=0.004, commission=0.0008, order_side="SELL",
            client_order_id="CID-EXIT-SL",
        ))
        true_final_cumulative_pnl = -3.0
        strategy.on_position_closed(SimpleNamespace(
            ts_event=1_773_148_500_000_000_000,
            position_id="POS-1",
            avg_px_close=49_000.0,
            realized_pnl=true_final_cumulative_pnl,
        ))

    trades = strategy.native_trade_history

    # ── Two attributed legs, not one merged stop_loss row ────────────────────
    assert len(trades) == 2, (
        f"FAIL-before merges terminal TP1 partial into 1 stop_loss row; expected "
        f"2 attributed legs, got {len(trades)}: {trades}"
    )
    tp1_leg, sl_leg = trades[0], trades[1]

    # (a) quantity conserves: 0.006 (TP1 partial) + 0.004 (SL remainder) == 0.010.
    assert abs(tp1_leg["entry_quantity"] - 0.006) < 1e-9, tp1_leg["entry_quantity"]
    assert abs(sl_leg["entry_quantity"] - 0.004) < 1e-9, sl_leg["entry_quantity"]
    assert abs((tp1_leg["entry_quantity"] + sl_leg["entry_quantity"]) - 0.010) < 1e-9, (
        f"(a) quantity not conserved: {tp1_leg['entry_quantity']} + "
        f"{sl_leg['entry_quantity']} != 0.010"
    )

    # (b) NO phantom row: both legs keep the LONG entry side (BUY); none inverted.
    assert all(t["entry_side"] == "BUY" for t in trades), (
        f"(b) phantom inverted-direction row on a LONG: "
        f"{[t['entry_side'] for t in trades]}"
    )

    # (c) NO orphan OPEN row after the position is flat.
    assert all(t["status"] == "CLOSED" for t in trades), (
        f"(c) orphan OPEN row after flat: {[t['status'] for t in trades]}"
    )

    # (d) per-leg PnL is each leg's OWN delta and the two SUM to the true
    #     Position.realized_pnl (no re-inflation, no post-mutation re-read).
    #     TP1 leg: _native_last_realized_pnl(4.0) - baseline(0.0) == 4.0.
    #     SL leg:  final cumulative(-3.0) - TP1 baseline(4.0) == -7.0.
    assert tp1_leg["realized_pnl"] == 4.0, (
        f"(d) TP1 leg must book its OWN delta 4.0, got {tp1_leg['realized_pnl']}"
    )
    assert abs(sl_leg["realized_pnl"] - (-7.0)) < 1e-9, (
        f"(d) SL leg must book its OWN delta -7.0, got {sl_leg['realized_pnl']}"
    )
    total_booked = tp1_leg["realized_pnl"] + sl_leg["realized_pnl"]
    assert abs(total_booked - true_final_cumulative_pnl) < 1e-9, (
        f"(d) per-leg PnL must sum to the true Position.realized_pnl "
        f"({true_final_cumulative_pnl}); got {total_booked}"
    )

    # (e) exit_reason correct per leg.
    assert tp1_leg["exit_reason"] == "take_profit_1", tp1_leg["exit_reason"]
    assert tp1_leg["is_partial"] is True
    assert sl_leg["exit_reason"] == "stop_loss", sl_leg["exit_reason"]
    assert sl_leg["is_partial"] is not True

    # tp1_hit was applied to the logical position when the TP1 leg finalized —
    # but a full-qty terminal TP1 carries close_pct==100, so
    # _apply_confirmed_native_partial_exit_to_position is a documented no-op
    # (it only mutates for close_pct < 100). tp1_hit therefore stays False; the
    # position closes via the SL immediately after, so nothing downstream reads it.
    assert pos_ref.tp1_hit is False


def test_condition_exit_terminal_tp1_partial_stays_single_row() -> None:
    """Guard: the SCOPED fix must NOT change the condition-exit path. A full-qty
    terminal TP1 that partially fills and is then closed by a max_hold / context
    condition exit keeps its documented SINGLE-row behavior (the split is opt-in
    via allow_terminal_tp1, which _submit_native_exit does NOT pass).

    Directly exercises the shared helper with the DEFAULT flag (allow_terminal_tp1
    omitted) to lock that the terminal-TP1 split is gated strictly to the SL/TP2
    caller.
    """
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT-TP1"})
    strategy.on_order_filled(_fill_event(quantity=0.010, commission=0.002))
    # Simulate a deferred terminal TP1 partial (close_pct==100) with recorded
    # exit-fill quantity, exactly as the deferred path leaves it.
    strategy._native_open_trade.update({
        "exit_fill_quantity": 0.006,
        "exit_side": "SELL",
        "exit_fill_price": 51_000.0,
        "exit_fill_time": 1_773_148_300_000_000_000,
    })
    strategy._pending_native_exit_reason = "take_profit_1"
    strategy._pending_native_exit = {"reason": "take_profit_1", "close_pct": 100.0}
    strategy._native_last_realized_pnl = 4.0

    # DEFAULT flag (condition-exit path) → NO split; the row stays single/open.
    strategy._finalize_deferred_partial_leg_before_full_close({})

    assert len(strategy.native_trade_history) == 1, (
        "condition-exit path (default allow_terminal_tp1=False) must NOT split a "
        f"terminal TP1 partial; got {strategy.native_trade_history}"
    )
    assert strategy.native_trade_history[0]["status"] == "OPEN"
