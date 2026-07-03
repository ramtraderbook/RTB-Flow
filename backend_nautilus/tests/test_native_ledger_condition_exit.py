"""Regression tests for the condition-exit phantom-row / orphan bug in the
native trade ledger (engram nautilus/native-ledger/condition-exit-phantom-row,
mem #2483).

BUG (pre-fix): when a condition exit (``max_hold_time`` / ``context_invalidation``)
closes a native position, ``_process_exit_inline`` stashes the still-open ledger
row into ``_native_ledger_trade_pending_close`` and nulls ``_native_open_trade``.
NautilusTrader dispatches ``OrderFilled`` to the strategy AFTER it has applied the
fill to the ``Position`` (engine.pyx), so the exit fill lands in ``on_order_filled``
with ``_native_open_trade is None`` and — pre-fix — FABRICATED a new "entry" row
FROM the exit fill:
  * entry_side = the exit's side → a LONG position exported as a SHORT row
  * duration 0 (entry_time == exit_time)
  * absorbed the FULL cumulative Position.realized_pnl in ``on_position_closed``
    (double-counting a preceding TP1 partial), while the REAL stashed remainder
    row was never matched and stayed OPEN forever.

This corrupts exactly the per-trade rows that drive win-rate / avg-trade /
exit-reason metrics used for strategy promotion, while aggregate/equity PnL still
sums right (so determinism/equity tests are blind to it).

These tests reproduce the REAL engine dispatch sequence in a kernel-less harness
(validated byte-for-structure against a real BacktestEngine probe: DEFAULT
flag-OFF produced 1 orphan OPEN LONG + 1 phantom CLOSED SHORT; bracket-ON produced
an extra orphan OPEN remainder + a phantom CLOSED SHORT with re-inflated PnL).

BLAST RADIUS: the phantom is produced by ``_process_exit_inline`` which is gated on
``self._sim is None`` (native mode) and ``not live_mode`` only — NOT on the bracket
flag. So BOTH the opt-in bracket path AND the DEFAULT ``nautilus_trade_fill`` path
are affected for any strategy that closes via ``max_hold_time`` /
``context_invalidation``.

Run via .venv-nautilus:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_ledger_condition_exit.py -v
"""
from __future__ import annotations

from types import SimpleNamespace

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.exit_manager import ExitSignal, OpenPosition
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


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


def _fill_event(
    *,
    quantity: float,
    commission: float,
    ts_event: int,
    position_id: str = "POS-1",
    order_side: str = "BUY",
    client_order_id: str = "CID-ENTRY",
    last_px: float = 50_000.0,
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


def _open_position() -> OpenPosition:
    """Minimal LONG position so ``_process_exit_inline`` proceeds (it early-returns
    when ``_current_position is None``)."""
    return OpenPosition(
        strategy_name="probe",
        direction="LONG",
        entry_price=50_000.0,
        entry_time_ms=1_000,
        initial_sl=49_000.0,
        current_sl=49_000.0,
        tp1_price=51_000.0,
    )


def _inline_condition_close(strategy: YAMLSignalStrategy, reason: str, ts: int) -> None:
    """Mirror the backtest path of ``_submit_native_exit`` for a full condition
    close: set the pending exit intent, then run ``_process_exit_inline`` (which is
    what fires synchronously after ``close_all_positions`` in backtest mode). This
    stashes the open row and nulls ``_native_open_trade`` — the exact precondition
    that made ``on_order_filled`` fabricate a phantom."""
    strategy._current_position = _open_position()
    strategy._pending_native_exit_reason = reason
    strategy._pending_native_exit = {
        "reason": reason,
        "intended_price": 50_400.0,
        "exit_price": 50_400.0,
        "intended_time": ts,
        "close_pct": 100.0,
    }
    strategy._process_exit_inline(
        ExitSignal(reason=reason, exit_price=50_400.0, close_pct=100.0)
    )


# ── Scenario (b): DEFAULT flag-OFF path — plain full close by max_hold ────────


def test_condition_exit_full_close_default_path_no_phantom_no_orphan() -> None:
    """DEFAULT ``nautilus_trade_fill`` (no bracket): a LONG closed by ``max_hold_time``
    must yield exactly ONE CLOSED LONG row — not a phantom CLOSED SHORT plus an
    orphaned OPEN LONG.

    Pre-fix (measured, real engine): 2 rows — id=1 OPEN LONG (orphaned) +
    id=2 CLOSED SHORT dur 0 realized_pnl=34.478 (phantom). This test asserts the
    corrected single-row shape and FAILS on the pre-fix code (len == 2).
    """
    strategy = _build_strategy()
    assert strategy._native_bracket_exits is False  # DEFAULT path
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT"})

    # 1. entry fill → open LONG ledger row
    strategy.on_order_filled(
        _fill_event(quantity=0.10, commission=0.02, ts_event=1_000)
    )
    # 2. position opened → bind position_id, reset PnL baseline
    strategy.on_position_opened(SimpleNamespace(ts_event=1_000, position_id="POS-1"))
    assert strategy._native_open_trade is not None
    assert strategy._native_open_trade["entry_side"] == "BUY"

    # 3. condition exit closes the position inline (stash + null open trade)
    _inline_condition_close(strategy, "max_hold_time", ts=5_000)
    assert strategy._native_open_trade is None
    assert strategy._native_ledger_trade_pending_close is not None

    # 4. exit fill lands AFTER the inline close (async dispatch reality)
    strategy.on_order_filled(
        _fill_event(
            quantity=0.10,
            commission=0.02,
            ts_event=5_000,
            order_side="SELL",
            client_order_id="CID-EXIT",
            last_px=50_400.0,
        )
    )
    # 5. position closed → finalize the stashed row
    true_pnl = 34.478
    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=5_000,
            position_id="POS-1",
            avg_px_close=50_400.0,
            realized_pnl=true_pnl,
        )
    )

    rows = strategy.native_trade_history
    # Correct row count — no phantom, no orphan.
    assert len(rows) == 1, (
        f"expected exactly 1 logical row, got {len(rows)}: {rows}"
    )
    row = rows[0]
    # Correct direction — a LONG must NOT be exported as a SHORT phantom.
    assert row["entry_side"] == "BUY"
    assert YAMLSignalStrategy._native_direction_from_side(row["entry_side"]) == "LONG"
    # Correct exit reason.
    assert row["exit_reason"] == "max_hold_time"
    # No row left OPEN after the position is flat.
    assert row["status"] == "CLOSED"
    assert not any(r.get("status") == "OPEN" for r in rows)
    # Non-zero duration (entry_time != exit_time) — the phantom had duration 0.
    assert float(row["exit_time"]) > float(row["entry_time"])
    # PnL: single row carries the full (delta == cumulative for a non-partial) PnL,
    # and the sum over rows equals the true Position.realized_pnl.
    assert abs(float(row["realized_pnl"]) - true_pnl) < 1e-9
    total = sum(float(r["realized_pnl"]) for r in rows if r.get("realized_pnl") is not None)
    assert abs(total - true_pnl) < 1e-9


# ── Scenario (a): bracket-ON — TP1 partial, then max_hold on the remainder ────


def test_condition_exit_after_tp1_partial_no_phantom_no_reinflation() -> None:
    """Bracket-ON: a TP1 partial (take_profit_1) closes 50%, then ``max_hold_time``
    closes the remainder. Must yield exactly TWO CLOSED LONG rows: the partial leg
    and the remainder leg — each carrying its OWN PnL delta — NOT a phantom SHORT
    that re-absorbs the full cumulative PnL while the remainder orphans OPEN.

    Pre-fix (measured, real engine): 3 rows — id=1 CLOSED partial LONG 45.8475,
    id=2 OPEN LONG remainder (orphaned), id=3 CLOSED SHORT 84.4505 (phantom,
    re-inflated by the TP1 delta). SUM 130.298 vs true 84.4505. This is the same
    re-inflation class as mem #2483's booked 65.149 vs true 42.225. This test
    asserts the corrected two-row shape and FAILS on the pre-fix code (len == 3).
    """
    strategy = _build_strategy()
    strategy._native_bracket_exits = True  # scenario (a)
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-TP1", "CID-MH"})

    # 1. entry fill → open LONG ledger row (0.10 BTC)
    strategy.on_order_filled(
        _fill_event(quantity=0.10, commission=0.02, ts_event=1_000)
    )
    strategy.on_position_opened(SimpleNamespace(ts_event=1_000, position_id="POS-1"))

    # 2. TP1 partial 50% (0.05) fills — exit fill then PositionChanged split.
    strategy._pending_native_exit_reason = "take_profit_1"
    strategy._pending_native_exit = {
        "reason": "take_profit_1",
        "intended_price": 51_000.0,
        "exit_price": 51_000.0,
        "intended_time": 2_000,
        "close_pct": 50.0,
    }
    strategy.on_order_filled(
        _fill_event(
            quantity=0.05,
            commission=0.01,
            ts_event=2_000,
            order_side="SELL",
            client_order_id="CID-TP1",
            last_px=51_000.0,
        )
    )
    tp1_cum_pnl = 45.8475
    strategy.on_position_changed(
        SimpleNamespace(
            ts_event=2_000,
            position_id="POS-1",
            signed_qty=0.05,
            avg_px_close=51_000.0,
            realized_pnl=tp1_cum_pnl,
        )
    )
    # After the partial: 1 CLOSED partial leg + 1 OPEN remainder leg.
    assert len(strategy.native_trade_history) == 2
    assert strategy.native_trade_history[0]["status"] == "CLOSED"
    assert strategy.native_trade_history[0]["is_partial"] is True
    assert strategy.native_trade_history[1]["status"] == "OPEN"

    # 3. max_hold closes the remainder inline (stash + null open trade).
    _inline_condition_close(strategy, "max_hold_time", ts=6_000)
    assert strategy._native_open_trade is None
    assert strategy._native_ledger_trade_pending_close is not None

    # 4. remainder exit fill lands after the inline close (async).
    strategy.on_order_filled(
        _fill_event(
            quantity=0.05,
            commission=0.01,
            ts_event=6_000,
            order_side="SELL",
            client_order_id="CID-MH",
            last_px=50_800.0,
        )
    )
    # 5. position closed → finalize the stashed remainder row.
    true_final_cum_pnl = 84.4505
    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=6_000,
            position_id="POS-1",
            avg_px_close=50_800.0,
            realized_pnl=true_final_cum_pnl,
        )
    )

    rows = strategy.native_trade_history
    # Exactly two logical rows — no phantom, no orphan.
    assert len(rows) == 2, f"expected 2 rows (TP1 + remainder), got {len(rows)}: {rows}"
    tp1_row, rem_row = rows[0], rows[1]

    # Both legs are LONG — no inverted SHORT phantom.
    for r in rows:
        assert YAMLSignalStrategy._native_direction_from_side(r["entry_side"]) == "LONG"

    # Correct exit reasons.
    assert tp1_row["exit_reason"] == "take_profit_1"
    assert tp1_row["is_partial"] is True
    assert rem_row["exit_reason"] == "max_hold_time"
    assert rem_row["is_partial"] is False

    # No OPEN row after flat.
    assert all(r["status"] == "CLOSED" for r in rows)

    # Each row carries its OWN PnL delta (remainder must NOT re-absorb the full
    # cumulative), and the sum equals the true Position.realized_pnl.
    assert abs(float(tp1_row["realized_pnl"]) - tp1_cum_pnl) < 1e-9
    assert abs(float(rem_row["realized_pnl"]) - (true_final_cum_pnl - tp1_cum_pnl)) < 1e-9
    assert float(rem_row["realized_pnl"]) != true_final_cum_pnl  # not re-inflated
    total = sum(float(r["realized_pnl"]) for r in rows)
    assert abs(total - true_final_cum_pnl) < 1e-9


# ── Opposite-side hardening: a same-side fill must NOT be absorbed into the ──
# ── pending-close stash (defense-in-depth against NETTING position-id reuse) ──


def test_same_side_fill_after_stash_is_not_absorbed_as_close() -> None:
    """A fill arriving with the SAME side as the stashed row's ``entry_side``
    (e.g. an entry-continuation slice, or a wrong-side fill under a NETTING OMS
    where the position id string is reused across close->reopen) must NEVER be
    treated as the close fill of the pending-close stash. Only an OPPOSITE-side
    fill is a genuine close.

    Without the opposite-side discriminator this fill would be misattached to
    the stash (updating its exit_* fields) purely on position-identity, even
    though a same-side fill can never be a real close. This test FAILS on a
    guard that omits the side check (the stash would absorb the BUY fill) and
    PASSES with the hardened guard (the stash is untouched and a fresh entry
    row is opened instead).
    """
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT", "CID-REENTRY"})

    # 1. entry fill → open LONG ledger row.
    strategy.on_order_filled(
        _fill_event(quantity=0.10, commission=0.02, ts_event=1_000)
    )
    strategy.on_position_opened(SimpleNamespace(ts_event=1_000, position_id="POS-1"))
    assert strategy._native_open_trade["entry_side"] == "BUY"

    # 2. condition exit closes the position inline (stash + null open trade).
    _inline_condition_close(strategy, "max_hold_time", ts=5_000)
    assert strategy._native_open_trade is None
    stash = strategy._native_ledger_trade_pending_close
    assert stash is not None
    assert stash.get("entry_side") == "BUY"
    assert stash.get("exit_fill_price") is None  # not yet attached

    # 3. a SAME-SIDE (BUY) fill arrives on the same position id — must NOT be
    # absorbed into the stash as if it were the close fill.
    strategy.on_order_filled(
        _fill_event(
            quantity=0.10,
            commission=0.02,
            ts_event=5_100,
            order_side="BUY",
            position_id="POS-1",
            client_order_id="CID-REENTRY",
            last_px=50_500.0,
        )
    )

    # The stash must remain untouched (no exit fields attached).
    assert strategy._native_ledger_trade_pending_close is stash
    assert stash.get("exit_fill_price") is None
    assert stash.get("exit_order_id") is None

    # The same-side fill must instead fall through and open a fresh entry row.
    assert strategy._native_open_trade is not None
    assert strategy._native_open_trade["entry_side"] == "BUY"
    assert strategy._native_open_trade["entry_price"] == 50_500.0
