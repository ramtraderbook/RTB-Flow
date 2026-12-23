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
from unittest.mock import PropertyMock, patch

from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.exit_manager import ExitManager, ExitSignal, OpenPosition
from backend_nautilus.signals.models import ExitConfig
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)
from backend_nautilus.tests._native_stub import open_order


def _build_strategy() -> YAMLSignalStrategy:
    # ADR-0008 default flip: BacktestConfig.native_bracket_exits now defaults to
    # True. This helper backs the "DEFAULT flag-OFF path" scenarios in this file
    # (non-bracket / bar-close-heuristic regression coverage), which pre-date the
    # flip and were written against the OLD implicit default. Pass it explicitly
    # to preserve that original intent; tests that need bracket-ON still override
    # `strategy._native_bracket_exits = True` after construction.
    cfg = BacktestConfig(
        strategy_file="", initial_capital=1_000.0, leverage=5, native_bracket_exits=False
    )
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


# ── Condition-exit suspension bug (mem nautilus/native-bracket-exits/ ──────────
# ── condition-exit-suspension; links mem #2483 / #2493) ───────────────────────


def test_bracket_fill_pending_does_not_suppress_condition_check() -> None:
    """Guard-level regression for the 23.8h stuck-open fidelity bug.

    The old ``_check_exit_at_price`` guard suppressed the ENTIRE condition-exit
    check whenever ANY ``_pending_native_exit`` was set. A ``bracket_fill`` pending
    is a reduce_only SL/TP leg that only PARTIALLY filled at the exchange — it may
    never terminally close, so it must NOT suspend max_hold / context_invalidation.
    This is exactly the diagnostic-day shape: a full-qty TP1 LIMIT (tp1_close_pct
    100 → close_pct 100 on the pending) filled ONE slice then price retreated,
    leaving the pending set for 23.8h = 47x max_hold_seconds while the position sat
    open. Only a genuinely DISPATCHED terminal market close (no ``bracket_fill``
    source) may suppress a further condition decision.
    """
    strategy = _build_strategy()

    strategy._pending_native_exit = None
    assert strategy._pending_native_exit_blocks_conditions() is False

    # bracket_fill, FULL close_pct (the diagnostic shape) → must NOT block.
    strategy._pending_native_exit = {
        "reason": "take_profit_1", "close_pct": 100.0, "source": "bracket_fill",
    }
    assert strategy._pending_native_exit_blocks_conditions() is False

    # bracket_fill, partial → must NOT block.
    strategy._pending_native_exit = {
        "reason": "take_profit_1", "close_pct": 50.0, "source": "bracket_fill",
    }
    assert strategy._pending_native_exit_blocks_conditions() is False

    # Dispatched terminal MARKET close (no bracket_fill source) → BLOCKS
    # (re-dispatching close_all_positions would double-close).
    strategy._pending_native_exit = {"reason": "max_hold_time", "close_pct": 100.0}
    assert strategy._pending_native_exit_blocks_conditions() is True

    # Partial market close (no source, <100) → does NOT block.
    strategy._pending_native_exit = {"reason": "take_profit_1", "close_pct": 50.0}
    assert strategy._pending_native_exit_blocks_conditions() is False

    # Missing close_pct on a non-bracket pending → defaults to terminal (blocks),
    # preserving the prior suppression for any dispatched close intent.
    strategy._pending_native_exit = {"reason": "end_of_data_force_close"}
    assert strategy._pending_native_exit_blocks_conditions() is True


def test_missing_close_pct_defaults_to_terminal_in_both_guards() -> None:
    """JD cleanup (latent WARNING): ``_pending_native_exit_blocks_conditions`` and
    ``_finalize_deferred_partial_leg_before_full_close`` must apply the SAME
    missing-``close_pct``-default convention (terminal / 100). Before this fix,
    the finalize helper used ``self._native_float(pending.get("close_pct"))``
    (missing → coerces to 0.0, i.e. treated as a PARTIAL leg), while the
    conditions-blocking guard used ``pending.get("close_pct") or 100.0``
    (missing → terminal). All current production pending dicts always set
    ``close_pct`` explicitly, so this was latent — but a future pending without
    it would have been finalized by the helper as a bogus partial leg instead
    of being treated as a terminal/full close, silently splitting a trade row
    that should stay a single CLOSED leg.
    """
    strategy = _build_strategy()

    # 1) _pending_native_exit_blocks_conditions: missing close_pct → terminal (blocks).
    strategy._pending_native_exit = {"reason": "end_of_data_force_close"}
    assert strategy._pending_native_exit_blocks_conditions() is True

    # 2) _finalize_deferred_partial_leg_before_full_close: missing close_pct on the
    # pending → terminal → treated as a full-close leg (NOT a deferred partial),
    # so the helper must no-op (no split of native_trade_history).
    strategy._native_open_trade = {
        "id": 1,
        "entry_side": "BUY",
        "entry_quantity": 0.10,
        "entry_fee": 0.02,
        "exit_fill_quantity": 0.10,
        "exit_side": "SELL",
        "is_partial": False,
    }
    strategy._pending_native_exit_reason = "max_hold_time"
    strategy._pending_native_exit = {"reason": "max_hold_time"}  # NO close_pct key
    strategy._native_ledger_trade_pending_close = None
    history_before = list(strategy.native_trade_history)

    strategy._finalize_deferred_partial_leg_before_full_close({})

    # No-op: the open trade is untouched, no split happened, no new CLOSED leg
    # was appended to the ledger history.
    assert strategy._native_open_trade is not None
    assert strategy._native_open_trade.get("exit_fill_quantity") == 0.10
    assert strategy.native_trade_history == history_before


def _condition_fill_event(
    *,
    quantity: float,
    commission: float,
    ts_event: int,
    order_side: str,
    client_order_id: str,
    last_px: float,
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


def test_condition_exit_fires_while_deferred_tp1_partial_in_flight() -> None:
    """CRITICAL fidelity regression (mem nautilus/native-bracket-exits/
    condition-exit-suspension). Drives the REAL ``_check_exit_at_price`` path that
    ``on_bar`` uses in bracket mode (``conditions_only=True``).

    Scenario (sibling of mem #2493 but triggered by a CONDITION exit, not a sibling
    SL): bracket-ON LONG, entry 0.050 BTC. TP1 (reduce_only LIMIT, tp1_close_pct=50)
    PARTIALLY fills across slices but its OWN order never reaches ``is_closed`` (so
    ``_record_native_partial_close`` keeps deferring and ``_pending_native_exit``
    stays a PARTIAL ``bracket_fill`` dict). Sim-time then advances past
    ``max_hold_seconds``.

    PRE-FIX: ``_check_exit_at_price`` short-circuits at the
    ``_pending_native_exit is not None`` guard and returns False — max_hold NEVER
    fires, the position stays open indefinitely (the empirically-measured 23.8h
    stuck position = 47x max_hold on the diagnostic day). In real/paper max_hold
    WOULD close it → backtest != real → fidelity violation.

    POST-FIX: the partial ``bracket_fill`` pending no longer suppresses the macro
    safety net. max_hold fires at ~the boundary: the deferred TP1 partial leg is
    finalized FIRST (is_partial, take_profit_1, its own filled qty + own delta PnL,
    tp1_hit applied — reusing the mem #2493 machinery) BEFORE the max_hold close
    overwrites the pending; brackets are cancelled; the remainder closes with
    exit_reason=max_hold_time. Two CLOSED LONG rows, quantities conserve, sum of
    per-leg PnL == the true Position PnL.
    """
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT-TP1", "CID-MH"})

    ENTRY_MS = 1_000_000
    MAX_HOLD = 1800

    # 1. entry fill (bracket OFF so kernel-only _submit_protective_orders is skipped).
    strategy.on_order_filled(
        _fill_event(quantity=0.050, commission=0.01, ts_event=ENTRY_MS, last_px=50_000.0)
    )
    strategy.on_position_opened(SimpleNamespace(ts_event=ENTRY_MS, position_id="POS-1"))

    # 2. arm the production bracket path + a REAL OpenPosition so the REAL
    #    ExitManager max_hold check runs (not a mocked exit signal).
    strategy._native_bracket_exits = True
    strategy._sim = None
    strategy._bracket_tp1_id = "CID-EXIT-TP1"
    strategy._bracket_sl_id = "CID-EXIT-SL"
    # on_start (which wires _exit_manager) is not run in this kernel-less harness;
    # wire a real ExitManager directly. The max_hold branch touches no registry
    # (only entry_time_ms + max_hold_seconds), so registry=None is sufficient and
    # keeps the check faithful (real ExitManager, not a mocked exit signal).
    strategy._exit_manager = ExitManager(registry=None, freshness_tracker=None)
    strategy._exit_manager._backtest_mode = True
    strategy._current_position = OpenPosition(
        strategy_name="probe",
        direction="LONG",
        entry_price=50_000.0,
        entry_time_ms=ENTRY_MS,
        initial_sl=49_000.0,
        current_sl=49_000.0,
        tp1_price=51_000.0,
        tp2_price=52_000.0,
        exit_config=ExitConfig(
            tp1_close_pct=50.0,
            max_hold_seconds=MAX_HOLD,
            exit_on_context_invalidation=False,
            trailing_enabled=False,
        ),
    )
    # kernel-less stubs (unregistered strategy has no order-management kernel).
    strategy.cancel_order = lambda *a, **k: None  # type: ignore[assignment]
    strategy.close_all_positions = lambda *a, **k: None  # type: ignore[assignment]

    # TP1 order stays mid-fill (never is_closed) so partial-close keeps deferring.
    fake_tp1_order = open_order("CID-EXIT-TP1")

    def _fake_order(cid) -> SimpleNamespace:
        # Cython-strict mirror of the real Cache.order (raises on a plain str).
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Argument 'client_order_id' has incorrect type "
                f"(expected ClientOrderId, got {type(cid).__name__})"
            )
        return fake_tp1_order if cid.value == "CID-EXIT-TP1" else SimpleNamespace(is_closed=True)

    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as cache_prop:
        cache_prop.return_value = SimpleNamespace(order=_fake_order)

        # 3. TP1 partial fills across 2 slices; order never is_closed → deferred.
        for cum in (3.0, 5.0):
            strategy.on_order_filled(
                _condition_fill_event(
                    quantity=0.005,
                    commission=0.001,
                    ts_event=2_000_000,
                    order_side="SELL",
                    client_order_id="CID-EXIT-TP1",
                    last_px=51_000.0,
                )
            )
            strategy.on_position_changed(
                SimpleNamespace(
                    ts_event=2_000_000,
                    position_id="POS-1",
                    signed_qty=0.040,
                    quantity=0.040,
                    avg_px_close=51_000.0,
                    realized_pnl=cum,
                )
            )

        # Deferred: still ONE OPEN row; pending is a PARTIAL bracket_fill (close_pct 50).
        assert len(strategy.native_trade_history) == 1
        assert strategy.native_trade_history[0]["status"] == "OPEN"
        assert strategy._pending_native_exit is not None
        assert strategy._pending_native_exit.get("close_pct") == 50.0
        assert strategy._pending_native_exit.get("source") == "bracket_fill"
        assert strategy._native_last_realized_pnl == 5.0

        pos_ref = strategy._current_position

        # 4. sim-time advances PAST max_hold. on_bar's conditions-only exit check
        #    MUST fire max_hold even though a partial TP1 is still in-flight.
        now_ms = ENTRY_MS + (MAX_HOLD + 1) * 1000  # 1801s after entry
        fired_full_close = strategy._check_exit_at_price(
            50_500.0, now_ms, conditions_only=True
        )

    # FAIL-BEFORE (buggy guard): _check_exit_at_price short-circuits → False and the
    # position stays open (stuck). PASS-AFTER: max_hold fires the full close now.
    assert fired_full_close is True, (
        "condition exit (max_hold) must fire while a partial TP1 bracket leg is "
        "in-flight; pre-fix the guard suppressed it and the position stayed open"
    )
    assert strategy._current_position is None  # closed at the max_hold boundary
    assert strategy._pending_native_exit_reason == "max_hold_time"
    assert strategy._native_ledger_trade_pending_close is not None

    # The finalize split the deferred TP1 leg BEFORE the max_hold close overwrote
    # the pending: TP1 partial leg CLOSED with its own qty + own delta PnL.
    assert len(strategy.native_trade_history) == 2
    tp1_leg = strategy.native_trade_history[0]
    assert tp1_leg["status"] == "CLOSED"
    assert tp1_leg["is_partial"] is True
    assert tp1_leg["exit_reason"] == "take_profit_1"
    assert tp1_leg["entry_quantity"] == 0.010  # two 0.005 slices accumulated
    assert tp1_leg["realized_pnl"] == 5.0  # _native_last_realized_pnl - 0.0 baseline
    assert pos_ref.tp1_hit is True

    # 5. remainder market-close fill + PositionClosed (as the SimulatedExchange would
    #    after close_all_positions) finalize the max_hold leg.
    strategy.on_order_filled(
        _condition_fill_event(
            quantity=0.040,
            commission=0.004,
            ts_event=now_ms,
            order_side="SELL",
            client_order_id="CID-MH",
            last_px=50_500.0,
        )
    )
    true_final_cum_pnl = -12.0
    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=now_ms,
            position_id="POS-1",
            avg_px_close=50_500.0,
            realized_pnl=true_final_cum_pnl,
        )
    )

    rows = strategy.native_trade_history
    # Exactly two logical rows — no stuck OPEN, no phantom.
    assert len(rows) == 2, f"expected 2 rows (TP1 + max_hold remainder), got {rows}"
    tp1_leg, mh_leg = rows[0], rows[1]
    assert all(r["status"] == "CLOSED" for r in rows)
    for r in rows:
        assert YAMLSignalStrategy._native_direction_from_side(r["entry_side"]) == "LONG"

    assert mh_leg["exit_reason"] == "max_hold_time"
    assert mh_leg["is_partial"] is not True
    assert mh_leg["entry_quantity"] == 0.040

    # Quantities conserve: no BTC vanishes from the ledger.
    assert tp1_leg["entry_quantity"] + mh_leg["entry_quantity"] == 0.050

    # Each leg carries its OWN delta PnL; the remainder must NOT re-absorb the full
    # cumulative; the sum equals the true Position PnL.
    assert abs(mh_leg["realized_pnl"] - (true_final_cum_pnl - 5.0)) < 1e-9
    total = sum(r["realized_pnl"] for r in rows)
    assert abs(total - true_final_cum_pnl) < 1e-9


# ── DEFAULT-mode gap (Fix D completion): the finalize gate in ────────────────
# ── _submit_native_exit was left conditional on _native_bracket_exits, so a ──
# ── DEFAULT-mode deferred TP1 partial (submitted via _submit_native_exit's ──
# ── own close_pct<100 branch, no "source" tag — NOT the bracket protective- ──
# ── order path, which is gated on the bracket flag) lost its ledger identity ─
# ── the exact same way the bracket-mode gap did before mem #2493/#2512. ──────


def test_condition_exit_fires_while_deferred_tp1_partial_in_flight_default_mode() -> None:
    """DEFAULT (bracket-OFF) ``nautilus_trade_fill`` counterpart of
    ``test_condition_exit_fires_while_deferred_tp1_partial_in_flight``.

    In default mode, `_submit_protective_orders` (the bracket LIMIT TP1) is
    NEVER submitted (gated on `_native_bracket_exits`) — but `_submit_native_exit`
    itself has its OWN partial-close branch (close_pct < 100, no "source" tag)
    that is reached whenever `ExitManager.check_exit` returns a TP1 signal with
    `close_pct` < 100 (`tp1_close_pct` in the strategy's `exit_config`). That
    reduce_only MARKET order can ALSO defer across slices (the synthetic-quote
    per-tick-size mechanism from mem #2471 is agnostic to order type), leaving
    `_pending_native_exit` a genuine deferred partial with `close_pct` 50 and NO
    `source` key.

    `_pending_native_exit_blocks_conditions()` correctly does NOT suspend the
    condition check for this pending (close_pct < 100), so `max_hold_time` fires
    on schedule via `_check_exit_at_price` (conditions_only=False, the default
    on_bar branch) exactly as it should. But PRE-FIX, `_submit_native_exit`'s
    full-close branch gated the finalize call on
    ``getattr(self, "_native_bracket_exits", False)`` — False in this mode — so
    the deferred TP1 leg's identity (its own filled qty + own delta PnL,
    is_partial, tp1_hit) was silently discarded when `_pending_native_exit` was
    overwritten by the max_hold close: the exact mem #2493 attribution-corruption
    class, just reached through the default-mode code path instead of the
    bracket-mode ``on_order_filled`` sibling-close path.

    POST-FIX: the finalize gate no longer checks the bracket flag (only
    ``self._sim is None and self._pending_native_exit is not None``); the helper
    is self-guarded (no-op unless a genuine deferred partial exists), so it
    finalizes the TP1 leg correctly in BOTH modes.
    """
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT-TP1", "CID-MH"})
    assert strategy._native_bracket_exits is False  # DEFAULT path — no bracket flag

    ENTRY_MS = 1_000_000
    MAX_HOLD = 1800

    # 1. entry fill (default mode: no protective orders submitted at all).
    strategy.on_order_filled(
        _fill_event(quantity=0.050, commission=0.01, ts_event=ENTRY_MS, last_px=50_000.0)
    )
    strategy.on_position_opened(SimpleNamespace(ts_event=ENTRY_MS, position_id="POS-1"))

    # 2. wire a REAL ExitManager + OpenPosition so the actual production
    #    max_hold/TP1 decision logic runs (not a mocked exit signal).
    strategy._sim = None
    strategy._exit_manager = ExitManager(registry=None, freshness_tracker=None)
    strategy._exit_manager._backtest_mode = True
    strategy._current_position = OpenPosition(
        strategy_name="probe",
        direction="LONG",
        entry_price=50_000.0,
        entry_time_ms=ENTRY_MS,
        initial_sl=49_000.0,
        current_sl=49_000.0,
        tp1_price=51_000.0,
        tp2_price=52_000.0,
        exit_config=ExitConfig(
            tp1_close_pct=50.0,
            max_hold_seconds=MAX_HOLD,
            exit_on_context_invalidation=False,
            trailing_enabled=False,
        ),
    )
    # kernel-less stubs — default mode's full-close branch calls
    # close_all_positions (no order_factory needed: the TP1 partial pending is
    # set directly below, mirroring what _submit_native_exit's own close_pct<100
    # branch would have produced, exactly as the bracket-mode sibling test does
    # for the bracket_fill pending).
    strategy.close_all_positions = lambda *a, **k: None  # type: ignore[assignment]

    # 3. simulate the TP1 partial already having been submitted by
    #    _submit_native_exit's default-mode close_pct<100 branch: pending has
    #    close_pct 50, reason take_profit_1, and NO "source" key (unlike the
    #    bracket-mode "bracket_fill" tag).
    strategy._pending_native_exit_reason = "take_profit_1"
    strategy._pending_native_exit = {
        "reason": "take_profit_1",
        "intended_price": 51_000.0,
        "exit_price": 51_000.0,
        "intended_time": 2_000_000,
        "close_pct": 50.0,
    }
    assert "source" not in strategy._pending_native_exit

    # TP1 order stays mid-fill (never is_closed) so partial-close keeps deferring.
    fake_tp1_order = open_order("CID-EXIT-TP1")

    def _fake_order(cid) -> SimpleNamespace:
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Argument 'client_order_id' has incorrect type "
                f"(expected ClientOrderId, got {type(cid).__name__})"
            )
        return fake_tp1_order if cid.value == "CID-EXIT-TP1" else SimpleNamespace(is_closed=True)

    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as cache_prop:
        cache_prop.return_value = SimpleNamespace(order=_fake_order)

        # 4. TP1 partial fills across 2 slices; order never is_closed → deferred.
        for cum in (3.0, 5.0):
            strategy.on_order_filled(
                _condition_fill_event(
                    quantity=0.005,
                    commission=0.001,
                    ts_event=2_000_000,
                    order_side="SELL",
                    client_order_id="CID-EXIT-TP1",
                    last_px=51_000.0,
                )
            )
            strategy.on_position_changed(
                SimpleNamespace(
                    ts_event=2_000_000,
                    position_id="POS-1",
                    signed_qty=0.040,
                    quantity=0.040,
                    avg_px_close=51_000.0,
                    realized_pnl=cum,
                )
            )

        # Deferred: still ONE OPEN row; pending is a PARTIAL, no "source" tag
        # (the default-mode signature — distinct from bracket_fill).
        assert len(strategy.native_trade_history) == 1
        assert strategy.native_trade_history[0]["status"] == "OPEN"
        assert strategy._pending_native_exit is not None
        assert strategy._pending_native_exit.get("close_pct") == 50.0
        assert "source" not in strategy._pending_native_exit
        assert strategy._native_last_realized_pnl == 5.0

        # Sanity: this deferred (non-terminal) pending must NOT suppress the
        # condition check either (already correct pre-fix — Fix D covered this).
        assert strategy._pending_native_exit_blocks_conditions() is False

        pos_ref = strategy._current_position

        # 5. sim-time advances PAST max_hold. The DEFAULT on_bar branch calls
        #    _check_exit_at_price with conditions_only=False (full check —
        #    SL/TP/max_hold all decided here, since default mode has no native
        #    bracket orders owning price levels).
        now_ms = ENTRY_MS + (MAX_HOLD + 1) * 1000  # 1801s after entry
        fired_full_close = strategy._check_exit_at_price(50_500.0, now_ms)

    assert fired_full_close is True, (
        "max_hold must fire in default mode while a deferred TP1 partial is "
        "in-flight, exactly as it does in bracket mode"
    )
    assert strategy._current_position is None  # closed at the max_hold boundary
    assert strategy._pending_native_exit_reason == "max_hold_time"
    assert strategy._native_ledger_trade_pending_close is not None

    # FAIL-BEFORE (gate gated on _native_bracket_exits, False here): the finalize
    # call was SKIPPED, so _pending_native_exit was overwritten directly by the
    # max_hold close — the deferred TP1 leg's identity (is_partial, take_profit_1,
    # its own qty/PnL) is LOST; only ONE row exists here (the still-open trade,
    # about to be clobbered wholesale by the max_hold close in on_position_closed).
    # PASS-AFTER: the finalize runs unconditionally (self._sim is None check only)
    # and splits the deferred TP1 leg BEFORE the max_hold close overwrites the
    # pending, exactly mirroring the bracket-mode fix.
    assert len(strategy.native_trade_history) == 2, (
        f"expected 2 rows (TP1 leg + max_hold remainder), got "
        f"{len(strategy.native_trade_history)}: {strategy.native_trade_history}"
    )
    tp1_leg = strategy.native_trade_history[0]
    assert tp1_leg["status"] == "CLOSED"
    assert tp1_leg["is_partial"] is True
    assert tp1_leg["exit_reason"] == "take_profit_1"
    assert tp1_leg["entry_quantity"] == 0.010  # two 0.005 slices accumulated
    assert tp1_leg["realized_pnl"] == 5.0  # _native_last_realized_pnl - 0.0 baseline
    assert pos_ref.tp1_hit is True

    # 6. remainder market-close fill + PositionClosed (as the SimulatedExchange
    #    would after close_all_positions) finalize the max_hold leg.
    strategy.on_order_filled(
        _condition_fill_event(
            quantity=0.040,
            commission=0.004,
            ts_event=now_ms,
            order_side="SELL",
            client_order_id="CID-MH",
            last_px=50_500.0,
        )
    )
    true_final_cum_pnl = -12.0
    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=now_ms,
            position_id="POS-1",
            avg_px_close=50_500.0,
            realized_pnl=true_final_cum_pnl,
        )
    )

    rows = strategy.native_trade_history
    assert len(rows) == 2, f"expected 2 rows (TP1 + max_hold remainder), got {rows}"
    tp1_leg, mh_leg = rows[0], rows[1]
    assert all(r["status"] == "CLOSED" for r in rows)
    for r in rows:
        assert YAMLSignalStrategy._native_direction_from_side(r["entry_side"]) == "LONG"

    assert mh_leg["exit_reason"] == "max_hold_time"
    assert mh_leg["is_partial"] is not True
    assert mh_leg["entry_quantity"] == 0.040

    # Quantities conserve: no BTC vanishes from the ledger.
    assert tp1_leg["entry_quantity"] + mh_leg["entry_quantity"] == 0.050

    # Each leg carries its OWN delta PnL; the remainder must NOT re-absorb the
    # full cumulative; the sum equals the true Position PnL.
    assert abs(mh_leg["realized_pnl"] - (true_final_cum_pnl - 5.0)) < 1e-9
    total = sum(r["realized_pnl"] for r in rows)
    assert abs(total - true_final_cum_pnl) < 1e-9
