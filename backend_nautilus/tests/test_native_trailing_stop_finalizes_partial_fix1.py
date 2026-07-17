"""FIX 1 — a trailing_stop bracket fill must run the deferred-partial finalize.

REGRESSION from PR #225 FIX G. FIX G relabels a trailing-RAISED bracket SL fill
from "stop_loss" to "trailing_stop" (``_bracket_sl_trailing_raised``). But the
gate that decides whether ``_finalize_deferred_partial_leg_before_full_close`` runs
before a terminal full-close still keyed ONLY on ``("stop_loss", "take_profit_2")``.
A trailing_stop is a terminal full-close exactly like a stop_loss, so in the combo
(a deferred partial TP1 + a trailing-raised terminal SL) the finalize was SKIPPED
and the two legs merged into ONE ledger row — wrong per-leg PnL/reason attribution.

Fix: add "trailing_stop" to that tuple so a trailing_stop finalizes the deferred
partial identically to a stop_loss.

Mutation-proof: reverting the tuple to ``("stop_loss", "take_profit_2")`` makes the
partial-leg split never happen → the original TP1 row is never finalized as its own
``is_partial`` leg → RED.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_trailing_stop_finalizes_partial_fix1.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nautilus_trader.model.identifiers import ClientOrderId  # noqa: E402

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy  # noqa: E402


class _FakeOrder:
    def __init__(self, cid: str, is_closed: bool) -> None:
        self.client_order_id = cid
        self.is_closed = is_closed
        self.quantity = 0.010


class _FakeCache:
    """Enforces the REAL Cache.order() contract (Cython-typed
    `cpdef Order order(self, ClientOrderId client_order_id)`, cache.pyx:4632) —
    a bare str MUST raise TypeError there, so this fake must never be more
    permissive than the real dependency (a str-coercing fake hid a production
    dead-code bug for two full JD rounds)."""

    def __init__(self, orders: dict[str, _FakeOrder]) -> None:
        self._orders = orders

    def order(self, cid):
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Cache.order() requires a ClientOrderId, got {type(cid).__name__} ({cid!r})"
            )
        return self._orders.get(str(cid))


def _build_deferred_partial_strategy():
    """REAL YAMLSignalStrategy at the exit-fill branch of on_order_filled with a
    DEFERRED partial TP1 already accumulated (exit_fill_quantity=0.005 of a 0.010
    LONG, _pending_native_exit still holding the TP1 dict) and the resting SL
    trailing-RAISED. Returns (strat, orig_trade, recorded)."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._native_bracket_exits = True
    strat._sim = None
    strat._instrument_id = None  # _guard_bracket_overfill_flip short-circuits
    strat._native_submitted_client_ids = {"SL-CID"}
    strat.native_orphan_fills = []

    recorded: list[dict] = []
    strat._native_ledger = SimpleNamespace(
        record_order_event=Mock(), record_commission=Mock(),
        record_trade=lambda row: recorded.append(row),
    )
    strat._native_last_realized_pnl = 5.0
    strat._native_trade_counter = 1
    strat._native_exit_rejection_count = 0
    strat._native_partial_close_no_cache_warned_positions = set()
    strat._native_overfill_flatten_in_flight = False

    strat._bracket_sl_id = "SL-CID"
    strat._bracket_tp1_id = "TP1-CID"
    strat._bracket_tp2_id = None
    strat._bracket_sl_trailing_raised = True  # trailing raised → labels trailing_stop

    # Deferred partial TP1 state: pending still holds the TP1 dict (close_pct 50).
    strat._pending_native_exit = {
        "reason": "take_profit_1",
        "close_pct": 50.0,
        "source": "bracket_fill",
        "intended_price": 51_000.0,
        "exit_price": 51_000.0,
        "intended_time": 500,
    }
    strat._pending_native_exit_reason = "take_profit_1"

    strat._current_position = SimpleNamespace(
        direction="LONG",
        current_sl=50_500.0, tp1_price=51_000.0, tp2_price=None,
        remaining_pct=100.0, tp1_hit=False,
        exit_config=SimpleNamespace(tp1_close_pct=50.0),
    )

    orig_trade = {
        "id": 1,
        "strategy_name": "fix1",
        "entry_side": "BUY",
        "position_id": "P-1",
        "entry_position_id": "P-1",
        "entry_time": 100,
        "entry_price": 50_000.0,
        "entry_quantity": 0.010,
        "entry_fee": 0.02,
        # DEFERRED partial TP1 already accumulated 0.005 (exit side SELL),
        # its OWN order not yet is_closed so it stayed deferred.
        "exit_fill_quantity": 0.005,
        "exit_side": "SELL",
        "exit_fill_time": 500,
        "exit_fill_price": 51_000.0,
        "status": "OPEN",
    }
    strat._native_open_trade = orig_trade

    orders = {"SL-CID": _FakeOrder("SL-CID", is_closed=True)}
    strat._fake_cache = _FakeCache(orders)
    # Isolate order plumbing — the split/label logic is what's under test.
    strat._cancel_bracket_orders = Mock()
    strat.cancel_order = Mock()
    return strat, orig_trade, recorded


def _sl_fill_event(*, qty: float, price: float, ts: int):
    return SimpleNamespace(
        ts_event=ts, client_order_id="SL-CID", order_id="O-SL",
        position_id="P-1", order_side="SELL", last_px=price, price=price,
        last_qty=qty, commission=0.05, realized_pnl=None,
        instrument_id="BTCUSDT-PERP.BINANCE",
    )


def _run_on_order_filled(strat, event):
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = strat._fake_cache
        YAMLSignalStrategy.on_order_filled(strat, event)


def test_trailing_stop_finalizes_deferred_partial_as_separate_leg():
    """A trailing-raised terminal SL that closes the remainder must FINALIZE the
    deferred TP1 partial as its OWN is_partial=take_profit_1 leg, leaving a fresh
    remainder leg — NOT merge the two into one trailing_stop row."""
    strat, orig_trade, recorded = _build_deferred_partial_strategy()

    _run_on_order_filled(strat, _sl_fill_event(qty=0.005, price=50_500.0, ts=1_000))

    # (1) The deferred TP1 leg was finalized in place as its own CLOSED partial row.
    assert orig_trade["is_partial"] is True, (
        "the deferred TP1 partial must be booked as its OWN is_partial leg — the "
        "trailing_stop finalize was skipped (tuple missing 'trailing_stop')"
    )
    assert orig_trade["exit_reason"] == "take_profit_1"
    assert orig_trade["status"] == "CLOSED"
    assert orig_trade["entry_quantity"] == 0.005  # only the closed portion

    # (2) A fresh OPEN remainder leg was booked via record_trade and is now current.
    assert len(recorded) == 1
    remainder = recorded[0]
    assert remainder["source"] == "nautilus_deferred_partial_before_full_close"
    assert remainder["is_partial"] is False
    assert strat._native_open_trade is remainder
    assert strat._native_open_trade is not orig_trade

    # (3) The terminal leg's own reason is preserved as trailing_stop.
    assert strat._pending_native_exit_reason == "trailing_stop"
