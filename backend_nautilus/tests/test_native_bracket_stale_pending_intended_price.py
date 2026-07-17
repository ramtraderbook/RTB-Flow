"""Regression (Fable JD-R2 finding #1): a stale bracket ``_pending_native_exit``
must NOT stamp execution_quality's exit-slippage inputs with a DIFFERENT leg's
intended price.

Root cause: BUG 1's fix (see
``test_native_bracket_terminal_leg_premature_cancel.py``) correctly keeps the SL
ACTIVE when a terminal leg (e.g. full-qty TP1) only partially fills its first
slice and price then retreats. That first partial slice DOES build
``_pending_native_exit`` (reason="take_profit_1", source="bracket_fill",
intended_price=tp1_price). If the SL later closes the remainder, ``on_order_filled``
correctly sets ``exit_reason`` to "stop_loss" (unconditional), but because
``_pending_native_exit`` is already non-None, the block that builds a FRESH
pending dict (gated on ``if self._pending_native_exit is None:``) never runs —
so ``intended_price``/``exit_price`` stay stamped from the stale TP1 leg instead
of the SL. Result: execution_quality's exit-slippage for that trade compares the
ACTUAL fill (at the SL level) against the WRONG (TP1) intended price — a phantom
slippage contamination. PnL, exit price, and counts are unaffected.

Fix: when a bracket fill's leg differs from the already-pending leg (and the
pending was itself a bracket fill), refresh ONLY the intended-price fields to
the NEW (actually-closing) leg's level.

CRITICAL (judgment-day R2 insight): drive the REAL
``YAMLSignalStrategy.on_order_filled`` — not a hand-rolled mirror probe.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_bracket_stale_pending_intended_price.py -v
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


def _build_strategy() -> YAMLSignalStrategy:
    """Build a REAL YAMLSignalStrategy positioned at the exit-fill branch of
    on_order_filled, with SL=49_000.0, TP1=51_000.0 (tp1_close_pct=100 → TP1 is
    a TERMINAL leg, matching the "TP1 full-qty" scenario in Fable's finding)."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._native_bracket_exits = True
    strat._sim = None
    strat._native_submitted_client_ids = {"TP1-CID", "SL-CID"}
    strat.native_orphan_fills = []
    # record_trade added: with the terminal-TP1 ledger split (item 2) the SL fill
    # now finalizes the deferred TP1 partial as its own leg, which records a
    # remainder trade. _native_last_realized_pnl / _native_trade_counter /
    # _native_exit_rejection_count are the split path's real dependencies (an
    # __new__ harness must supply what __init__ normally sets).
    strat._native_ledger = SimpleNamespace(
        record_order_event=Mock(), record_commission=Mock(), record_trade=Mock(),
    )
    strat._native_last_realized_pnl = 0.0
    strat._native_trade_counter = 1
    strat._native_exit_rejection_count = 0
    strat._native_partial_close_no_cache_warned_positions = set()
    strat._bracket_sl_id = "SL-CID"
    strat._bracket_tp1_id = "TP1-CID"
    strat._bracket_tp2_id = "TP2-CID"
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._current_position = SimpleNamespace(
        direction="LONG",
        current_sl=49_000.0, tp1_price=51_000.0, tp2_price=52_000.0,
        exit_config=SimpleNamespace(tp1_close_pct=100.0),
    )
    strat._native_open_trade = {
        "id": 1,
        "entry_side": "BUY",
        "position_id": "P-1",
        "entry_position_id": "P-1",
        "entry_quantity": 0.010,
        "status": "OPEN",
    }
    orders = {
        "SL-CID": _FakeOrder("SL-CID", is_closed=False),
        "TP1-CID": _FakeOrder("TP1-CID", is_closed=False),
        "TP2-CID": _FakeOrder("TP2-CID", is_closed=False),
    }
    strat._fake_cache = _FakeCache(orders)
    strat.cancel_order = Mock()
    return strat


def _fill_event(*, cid: str, qty: float, price: float, ts: int):
    return SimpleNamespace(
        ts_event=ts, client_order_id=cid, order_id=f"O-{cid}",
        position_id="P-1", order_side="SELL", last_px=price, price=price,
        last_qty=qty, commission=0.05, realized_pnl=None,
        instrument_id="BTCUSDT-PERP.BINANCE",
    )


def _run_on_order_filled(strat, event):
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = strat._fake_cache
        YAMLSignalStrategy.on_order_filled(strat, event)


def test_sl_fill_after_stale_tp1_partial_refreshes_intended_price() -> None:
    """TP1 (terminal, tp1_close_pct=100) partially fills its first slice (0.003
    of 0.010) at 51_000 → stale pending stamped with intended_price=51_000
    (TP1). Price retreats; SL closes the 0.007 remainder at 49_000. The pending
    exit's intended_price/exit_price (and thus execution_quality's
    exit-slippage input) must reflect the SL level (49_000), NOT the stale TP1
    price (51_000).
    """
    strat = _build_strategy()

    # Slice 1: TP1 partial fill (first slice, price retreats afterwards).
    strat._fake_cache._orders["TP1-CID"].is_closed = False
    _run_on_order_filled(
        strat, _fill_event(cid="TP1-CID", qty=0.003, price=51_000.0, ts=1_000)
    )
    assert strat._pending_native_exit is not None
    assert strat._pending_native_exit["reason"] == "take_profit_1"
    assert strat._pending_native_exit["intended_price"] == 51_000.0

    # The still-open row is the deferred TP1 partial; keep a reference — the SL
    # fill (item 2) finalizes it in place as the TP1 leg and moves _native_open_trade
    # to the SL remainder leg.
    tp1_leg = strat._native_open_trade

    # Slice 2: SL fully closes the remainder.
    strat._fake_cache._orders["SL-CID"].is_closed = True
    _run_on_order_filled(
        strat, _fill_event(cid="SL-CID", qty=0.007, price=49_000.0, ts=2_000)
    )

    assert strat._pending_native_exit_reason == "stop_loss", (
        "exit_reason must reflect the ACTUAL closing leg (already correct pre-fix)"
    )
    # Item 2 split: the terminal TP1 partial books its OWN take_profit_1 leg
    # carrying the TP intended price, and the SL remainder leg carries the SL
    # intended price. Intent preserved and strengthened (each leg its own price).
    assert tp1_leg is not strat._native_open_trade, (
        "terminal TP1 partial must be finalized into its own leg, separate from "
        "the SL remainder leg"
    )
    assert tp1_leg["exit_reason"] == "take_profit_1"
    assert tp1_leg["is_partial"] is True
    assert tp1_leg["exit_price"] == 51_000.0, (
        "TP1 leg must carry the TP price (51_000), not the SL level"
    )
    assert strat._pending_native_exit["intended_price"] == 49_000.0, (
        "FIX: intended_price must be refreshed to the SL level (49_000), not "
        f"stay stamped from the stale TP1 pending: got "
        f"{strat._pending_native_exit['intended_price']}"
    )
    assert strat._pending_native_exit["exit_price"] == 49_000.0
    assert strat._native_open_trade["exit_intended_price"] == 49_000.0, (
        "the exported exit_intended_price (feeds execution_quality) must also "
        "reflect the SL level (SL remainder leg)"
    )


def test_same_reason_pending_is_untouched() -> None:
    """Sanity: when the SAME leg fills across multiple slices (reason matches
    the pending's reason), the intended_price must NOT be perturbed by the new
    (unrelated) refresh branch."""
    strat = _build_strategy()

    strat._fake_cache._orders["TP1-CID"].is_closed = False
    _run_on_order_filled(
        strat, _fill_event(cid="TP1-CID", qty=0.003, price=51_000.0, ts=1_000)
    )
    assert strat._pending_native_exit["intended_price"] == 51_000.0

    # Slice 2: SAME leg (TP1) fills again — reason unchanged.
    strat._fake_cache._orders["TP1-CID"].is_closed = True
    _run_on_order_filled(
        strat, _fill_event(cid="TP1-CID", qty=0.007, price=51_050.0, ts=2_000)
    )

    assert strat._pending_native_exit["reason"] == "take_profit_1"
    assert strat._pending_native_exit["intended_price"] == 51_000.0, (
        "same-leg multi-slice fill must not perturb the original intended_price"
    )


def test_no_pending_before_is_unchanged() -> None:
    """Sanity: a single-slice SL fill with NO prior pending exit still builds the
    pending dict correctly (existing behavior, untouched by this fix)."""
    strat = _build_strategy()

    strat._fake_cache._orders["SL-CID"].is_closed = True
    _run_on_order_filled(
        strat, _fill_event(cid="SL-CID", qty=0.010, price=49_000.0, ts=1_000)
    )

    assert strat._pending_native_exit["reason"] == "stop_loss"
    assert strat._pending_native_exit["intended_price"] == 49_000.0
