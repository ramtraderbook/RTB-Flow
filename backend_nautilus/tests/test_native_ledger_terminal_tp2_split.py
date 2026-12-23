"""Item 1 (radioactive ledger split — TP2 extension): a TERMINAL TP2 (which
ALWAYS closes 100% of the remainder; there is no ``tp2_close_pct`` field) that
only PARTIALLY fills before a sibling SL closes the remainder must book its TP2
portion as its own ``take_profit_2`` leg and the SL remainder as its own
``stop_loss`` leg — not a single merged ``stop_loss`` row.

Context: this widens the ALREADY-VERIFIED terminal-TP1 split (see
``test_native_ledger_terminal_tp1_split.py``, mem #2493) to cover TP2. The gap:
a deferred TP2 partial closed by a sibling SL reproduced the SAME merged-row /
attribution-loss the TP1 split fixed — ONE ``stop_loss`` row instead of
``take_profit_2`` partial + ``stop_loss`` remainder. Money is always correct
(qty/PnL conserve via the phantom-row / delta-baseline fixes, mem #2483/#2471);
only the per-reason attribution (win-rate / exit-reason) merged.

Fix (minimal widen of the proven predicate): the split predicate in
``_finalize_deferred_partial_leg_before_full_close`` now fires for BOTH terminal
reasons — ``partial_reason in ("take_profit_1", "take_profit_2")`` — guarded by
``closing_reason`` so a deferred TP2 is NEVER split by its OWN later slice (only
when a genuine SIBLING leg with a different reason closes the position). The
condition-exit path (``_submit_native_exit``) keeps the default
(``allow_terminal_full_qty_leg=False``) so its single-row contract is byte-unchanged.

This drives the REAL ``YAMLSignalStrategy`` (real config, real ``NativeEventLedger``,
real ``on_order_filled`` / ``on_position_changed`` / ``on_position_closed`` bracket
path) — NOT a ``__new__``/mirror harness.

MANDATORY GATE — this test proves ALL FIVE invariants with actual numbers:
    (a) quantity conserves: TP2-partial qty + SL-remainder qty == the remainder
        after TP1; the FULL chain conserves to the 0.010 entry.
    (b) NO phantom row (LONG legs all BUY-side; the SHORT mirror all SELL-side).
    (c) NO orphan OPEN row after the position is flat.
    (d) per-leg PnL is each leg's OWN delta (from its own baseline, not a
        post-mutation Position re-read) and the legs SUM to the true
        Position.realized_pnl (a sign-flipped case: legs +5.0 / +6.0 / -14.0
        summing to -3.0 — no re-inflation, no double-count).
    (e) exit_reason correct per leg: take_profit_1 (partial) + take_profit_2
        (partial) + stop_loss (remainder).

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_ledger_terminal_tp2_split.py -v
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
                client_order_id="CID-ENTRY", price=50_000.0):
    return SimpleNamespace(
        ts_event=1_773_148_200_000_000_000,
        client_order_id=client_order_id,
        order_id="OID-1",
        position_id=position_id,
        order_side=order_side,
        last_px=price,
        last_qty=quantity,
        commission=commission,
    )


def _run_tp1_then_tp2_partial_then_sl(direction: str):
    """Drive the REAL strategy through:
    entry 0.010 → TP1 standard partial (tp1_close_pct=50 → 0.005 closed) →
    TP2 (100% of the 0.005 remainder) partial-fills 0.003 across 2 deferred slices
    → SL closes the 0.002 remainder.

    Returns (trades, true_final_cumulative_pnl).
    """
    entry_side = "BUY" if direction == "LONG" else "SELL"
    exit_side = "SELL" if direction == "LONG" else "BUY"

    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update(
        {"CID-ENTRY", "CID-EXIT-TP1", "CID-EXIT-TP2", "CID-EXIT-SL"}
    )
    # Entry with bracket OFF so _submit_protective_orders (kernel-only) is skipped.
    strategy.on_order_filled(_fill_event(
        quantity=0.010, commission=0.002, order_side=entry_side,
    ))

    # Arm the production bracket path as a live kernel would post-entry, with a
    # STANDARD partial TP1 (tp1_close_pct=50) followed by a terminal TP2.
    strategy._native_bracket_exits = True
    strategy._sim = None
    strategy._bracket_tp1_id = "CID-EXIT-TP1"
    strategy._bracket_tp2_id = "CID-EXIT-TP2"
    strategy._bracket_sl_id = "CID-EXIT-SL"
    strategy._current_position = SimpleNamespace(
        direction=direction,
        remaining_pct=100.0,
        tp1_hit=False,
        current_sl=49_000.0,
        tp1_price=51_000.0,
        tp2_price=51_500.0,
        exit_config=SimpleNamespace(tp1_close_pct=50.0),
    )
    strategy.cancel_order = lambda *a, **k: None  # type: ignore[assignment]

    # TP1 order is fully filled (is_closed) → its standard partial finalizes
    # immediately. TP2 order stays mid-fill (never is_closed) → its partial keeps
    # deferring until the sibling SL closes the remainder.
    fake_tp2_order = open_order("CID-EXIT-TP2")

    def _fake_order(cid):
        # Cython-strict mirror of the real Cache.order (raises on a plain str),
        # so _resize_bracket_sl_to_remaining / _cancel_bracket_orders (which pass
        # a raw str id) safely no-op in this kernel-less harness.
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Argument 'client_order_id' has incorrect type "
                f"(expected ClientOrderId, got {type(cid).__name__})"
            )
        if cid.value == "CID-EXIT-TP2":
            return fake_tp2_order
        return SimpleNamespace(is_closed=True)

    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as cache_prop:
        cache_prop.return_value = SimpleNamespace(order=_fake_order)

        # ── TP1 standard partial: closes 50% (0.005) in one fully-filled slice ──
        strategy.on_order_filled(_fill_event(
            quantity=0.005, commission=0.001, order_side=exit_side,
            client_order_id="CID-EXIT-TP1", price=51_000.0,
        ))
        strategy.on_position_changed(SimpleNamespace(
            ts_event=1_773_148_300_000_000_000,
            position_id="POS-1",
            signed_qty=0.005,           # true remaining after TP1
            avg_px_close=51_000.0,
            realized_pnl=5.0,           # cumulative → TP1 leg delta 5.0 (baseline 0)
        ))
        # After TP1: two rows (closed take_profit_1 leg + open 0.005 remainder).
        assert len(strategy.native_trade_history) == 2
        assert strategy.native_trade_history[0]["exit_reason"] == "take_profit_1"
        assert strategy.native_trade_history[1]["status"] == "OPEN"
        assert strategy._native_last_realized_pnl == 5.0

        # ── TP2 terminal (100% of the 0.005 remainder) partial-fills 0.003 across
        #    2 deferred slices (its order never reaches is_closed) ──────────────
        tp2_cumulative_slices = [(0.0015, 0.0035, 8.0), (0.0015, 0.002, 11.0)]
        for slice_qty, remaining, cum_pnl in tp2_cumulative_slices:
            strategy.on_order_filled(_fill_event(
                quantity=slice_qty, commission=0.0003, order_side=exit_side,
                client_order_id="CID-EXIT-TP2", price=51_500.0,
            ))
            strategy.on_position_changed(SimpleNamespace(
                ts_event=1_773_148_400_000_000_000,
                position_id="POS-1",
                signed_qty=remaining,
                avg_px_close=51_500.0,
                realized_pnl=cum_pnl,
            ))

        # Still exactly two rows + a deferred TP2 partial (no premature split of
        # TP2 against its OWN slices — the closing_reason guard).
        assert len(strategy.native_trade_history) == 2, strategy.native_trade_history
        assert strategy.native_trade_history[1]["status"] == "OPEN"
        assert strategy._native_last_realized_pnl == 11.0

        # ── SL closes the 0.002 remainder → deferred TP2 partial splits out ────
        strategy.on_order_filled(_fill_event(
            quantity=0.002, commission=0.0004, order_side=exit_side,
            client_order_id="CID-EXIT-SL", price=49_000.0,
        ))
        true_final_cumulative_pnl = -3.0
        strategy.on_position_closed(SimpleNamespace(
            ts_event=1_773_148_500_000_000_000,
            position_id="POS-1",
            avg_px_close=49_000.0,
            realized_pnl=true_final_cumulative_pnl,
        ))

    return strategy.native_trade_history, true_final_cumulative_pnl


def test_terminal_tp2_partial_then_sl_splits_into_attributed_legs() -> None:
    """LONG. entry 0.010 → TP1 50% (0.005) → TP2 partial 0.003 (deferred) →
    SL 0.002.

    FAIL-before: the SL merges the deferred TP2 partial into a single stop_loss
    row → only 2 total rows [take_profit_1(0.005), stop_loss(0.005)] and the TP2
    portion loses its take_profit_2 attribution. POST-fix: 3 attributed legs.
    """
    trades, true_final = _run_tp1_then_tp2_partial_then_sl("LONG")

    # ── Three attributed legs, not a merged TP2-into-SL row ──────────────────
    assert len(trades) == 3, (
        f"FAIL-before merges the terminal TP2 partial into the stop_loss row "
        f"(2 rows); expected 3 attributed legs, got {len(trades)}: {trades}"
    )
    tp1_leg, tp2_leg, sl_leg = trades[0], trades[1], trades[2]

    # (a) quantity conserves: TP1 0.005 + TP2 0.003 + SL 0.002 == 0.010 entry;
    #     and TP2 0.003 + SL 0.002 == 0.005 (the remainder after TP1).
    assert abs(tp1_leg["entry_quantity"] - 0.005) < 1e-9, tp1_leg["entry_quantity"]
    assert abs(tp2_leg["entry_quantity"] - 0.003) < 1e-9, tp2_leg["entry_quantity"]
    assert abs(sl_leg["entry_quantity"] - 0.002) < 1e-9, sl_leg["entry_quantity"]
    assert abs((tp2_leg["entry_quantity"] + sl_leg["entry_quantity"]) - 0.005) < 1e-9, (
        f"(a) TP2+SL remainder not conserved: {tp2_leg['entry_quantity']} + "
        f"{sl_leg['entry_quantity']} != 0.005"
    )
    total_qty = (
        tp1_leg["entry_quantity"] + tp2_leg["entry_quantity"] + sl_leg["entry_quantity"]
    )
    assert abs(total_qty - 0.010) < 1e-9, (
        f"(a) full chain not conserved to entry 0.010: got {total_qty}"
    )

    # (b) NO phantom row: all legs keep the LONG entry side (BUY); none inverted.
    assert all(t["entry_side"] == "BUY" for t in trades), (
        f"(b) phantom inverted-direction row on a LONG: "
        f"{[t['entry_side'] for t in trades]}"
    )

    # (c) NO orphan OPEN row after the position is flat.
    assert all(t["status"] == "CLOSED" for t in trades), (
        f"(c) orphan OPEN row after flat: {[t['status'] for t in trades]}"
    )

    # (d) per-leg PnL is each leg's OWN delta and the three SUM to the true
    #     Position.realized_pnl (sign-flipped: +5.0 +6.0 -14.0 == -3.0).
    #       TP1 leg: 5.0 - baseline(0.0)  == 5.0
    #       TP2 leg: last_realized(11.0) - baseline(5.0) == 6.0
    #       SL  leg: final(-3.0) - baseline(11.0) == -14.0
    assert tp1_leg["realized_pnl"] == 5.0, tp1_leg["realized_pnl"]
    assert abs(tp2_leg["realized_pnl"] - 6.0) < 1e-9, (
        f"(d) TP2 leg must book its OWN delta 6.0, got {tp2_leg['realized_pnl']}"
    )
    assert abs(sl_leg["realized_pnl"] - (-14.0)) < 1e-9, (
        f"(d) SL leg must book its OWN delta -14.0, got {sl_leg['realized_pnl']}"
    )
    total_booked = (
        tp1_leg["realized_pnl"] + tp2_leg["realized_pnl"] + sl_leg["realized_pnl"]
    )
    assert abs(total_booked - true_final) < 1e-9, (
        f"(d) per-leg PnL must sum to the true Position.realized_pnl ({true_final}); "
        f"got {total_booked} (re-inflation / double-count)"
    )

    # (e) exit_reason correct per leg.
    assert tp1_leg["exit_reason"] == "take_profit_1", tp1_leg["exit_reason"]
    assert tp1_leg["is_partial"] is True
    assert tp2_leg["exit_reason"] == "take_profit_2", tp2_leg["exit_reason"]
    assert tp2_leg["is_partial"] is True
    assert sl_leg["exit_reason"] == "stop_loss", sl_leg["exit_reason"]
    assert sl_leg["is_partial"] is not True


def test_terminal_tp2_partial_then_sl_short_mirror_no_phantom() -> None:
    """SHORT mirror: (b) every leg keeps the SHORT entry side (SELL), no phantom
    inverted row; (a) quantity conserves; (e) exit reasons attributed."""
    trades, true_final = _run_tp1_then_tp2_partial_then_sl("SHORT")

    assert len(trades) == 3, trades
    tp1_leg, tp2_leg, sl_leg = trades

    # (b) SHORT mirror: all legs SELL-side, none inverted to BUY.
    assert all(t["entry_side"] == "SELL" for t in trades), (
        f"(b) phantom inverted-direction row on a SHORT: "
        f"{[t['entry_side'] for t in trades]}"
    )
    # (a) conservation holds identically for the mirror.
    total_qty = sum(t["entry_quantity"] for t in trades)
    assert abs(total_qty - 0.010) < 1e-9, total_qty
    assert abs((tp2_leg["entry_quantity"] + sl_leg["entry_quantity"]) - 0.005) < 1e-9
    # (c) no orphan open row.
    assert all(t["status"] == "CLOSED" for t in trades)
    # (d) same delta bookkeeping (own-delta sums to the true final).
    assert abs(sum(t["realized_pnl"] for t in trades) - true_final) < 1e-9
    # (e) attribution.
    assert tp1_leg["exit_reason"] == "take_profit_1"
    assert tp2_leg["exit_reason"] == "take_profit_2"
    assert sl_leg["exit_reason"] == "stop_loss"


def test_deferred_tp2_not_split_by_its_own_slice() -> None:
    """Guard: the closing_reason gate must NOT split a deferred TP2 against its
    OWN later slice. Exercises the shared helper directly with the deferred-TP2
    state and closing_reason == the SAME leg → the row must stay single/open.
    """
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT-TP2"})
    strategy.on_order_filled(_fill_event(quantity=0.010, commission=0.002))
    # Simulate a deferred terminal TP2 partial (close_pct==100) with recorded
    # exit-fill quantity, exactly as the deferred path leaves it.
    strategy._native_open_trade.update({
        "exit_fill_quantity": 0.003,
        "exit_side": "SELL",
        "exit_fill_price": 51_500.0,
        "exit_fill_time": 1_773_148_400_000_000_000,
    })
    strategy._pending_native_exit_reason = "take_profit_2"
    strategy._pending_native_exit = {"reason": "take_profit_2", "close_pct": 100.0}
    strategy._native_last_realized_pnl = 8.0

    # Same-leg close (TP2's own next slice): allow_terminal_full_qty_leg=True but
    # closing_reason equals the deferred reason → NO split.
    strategy._finalize_deferred_partial_leg_before_full_close(
        {}, allow_terminal_full_qty_leg=True, closing_reason="take_profit_2",
    )

    assert len(strategy.native_trade_history) == 1, (
        "a deferred TP2 must NOT split against its own slice; got "
        f"{strategy.native_trade_history}"
    )
    assert strategy.native_trade_history[0]["status"] == "OPEN"

    # Sanity: a genuine SIBLING close (stop_loss) DOES split the same state.
    strategy._pending_native_exit_reason = "take_profit_2"
    strategy._pending_native_exit = {"reason": "take_profit_2", "close_pct": 100.0}
    strategy._finalize_deferred_partial_leg_before_full_close(
        {}, allow_terminal_full_qty_leg=True, closing_reason="stop_loss",
    )
    assert len(strategy.native_trade_history) == 2, (
        "a sibling SL close MUST split the deferred TP2 partial; got "
        f"{strategy.native_trade_history}"
    )
    assert strategy.native_trade_history[0]["exit_reason"] == "take_profit_2"
    assert strategy.native_trade_history[0]["is_partial"] is True
