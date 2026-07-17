"""Regression: terminal bracket leg must NOT prematurely cancel the SL on its
FIRST partial slice (BUG 1), and the currently-filling leg must never be included
in the sibling cancel (BUG 2).

CRITICAL (judgment-day R2 insight): these tests drive the REAL
``YAMLSignalStrategy.on_order_filled`` / ``_cancel_bracket_orders`` /
``_bracket_leg_order_is_closed`` methods — NOT a hand-rolled mirror probe. The
mirror probe in ``test_native_bracket_production_path.py`` is exactly why BUG 1
stayed hidden: it re-implemented the fill handler instead of exercising it.

Root cause (BUG 1): when a terminal bracket leg (SL/TP2, or a full-qty TP1 with
tp1_close_pct=100) fills, ``on_order_filled`` set ``_bracket_close_pct >= 100.0``
and fired ``_cancel_bracket_orders()`` on the VERY FIRST fill event. If that first
slice was only a PARTIAL fill (a thin production-sized aggTrade quote grazes the
level) and price then RETREATS, the SL was cancelled while the position was still
open — the remainder rode with NO stop-loss to max_hold / EOD at an arbitrary
price the real system (SL intact) would never take. Fidelity violation.

Fix: defer the sibling-cancel until THIS terminal leg's order is actually
``is_closed`` (position being flattened); on a partial first slice keep the SL
ACTIVE. And never cancel the leg currently filling (BUG 2).

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_bracket_terminal_leg_premature_cancel.py -v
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


# ── Fake Nautilus cache holding orders with controllable is_closed state ─────────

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


def _build_bracket_strategy(
    *,
    entry_side: str,
    fill_cid: str,
    fill_qty: float,
    terminal_leg_is_closed: bool,
    tp1_close_pct: float = 100.0,
):
    """Build a REAL YAMLSignalStrategy positioned at the exit-fill branch of
    on_order_filled, with a fake cache reflecting each bracket order's is_closed
    state and a Mock cancel_order to observe cancellations."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._native_bracket_exits = True
    strat._sim = None
    strat._native_submitted_client_ids = {fill_cid}
    strat.native_orphan_fills = []
    strat._native_ledger = SimpleNamespace(
        record_order_event=Mock(), record_commission=Mock(),
    )
    strat._bracket_sl_id = "SL-CID"
    strat._bracket_tp1_id = "TP1-CID"
    strat._bracket_tp2_id = "TP2-CID"
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._current_position = SimpleNamespace(
        direction="LONG" if entry_side == "BUY" else "SHORT",
        current_sl=49_000.0, tp1_price=51_000.0, tp2_price=52_000.0,
        exit_config=SimpleNamespace(tp1_close_pct=tp1_close_pct),
    )
    strat._native_open_trade = {
        "id": 1,
        "entry_side": entry_side,
        "position_id": "P-1",
        "entry_position_id": "P-1",
        "entry_quantity": 0.010,
        "status": "OPEN",
    }
    # SL is a working (open) protective order; the terminal leg's own closed-state
    # is the variable under test.
    orders = {
        "SL-CID": _FakeOrder("SL-CID", is_closed=False),
        "TP1-CID": _FakeOrder("TP1-CID", is_closed=False),
        "TP2-CID": _FakeOrder("TP2-CID", is_closed=False),
    }
    orders[fill_cid].is_closed = terminal_leg_is_closed
    strat._fake_cache = _FakeCache(orders)
    strat.cancel_order = Mock()

    exit_side = "SELL" if entry_side == "BUY" else "BUY"
    event = SimpleNamespace(
        ts_event=1_000, client_order_id=fill_cid, order_id="O-EX-1",
        position_id="P-1", order_side=exit_side, last_px=52_000.0, price=52_000.0,
        last_qty=fill_qty, commission=0.05, realized_pnl=None,
        instrument_id="BTCUSDT-PERP.BINANCE",
    )
    return strat, event


def _run_on_order_filled(strat, event):
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = strat._fake_cache
        YAMLSignalStrategy.on_order_filled(strat, event)


# ── BUG 1: partial first slice of a terminal leg must NOT cancel the SL ──────────

def test_partial_tp2_first_slice_keeps_sl_active_long() -> None:
    """LONG, TP2 (close_pct=100) partially fills its first slice (0.002 of 0.010),
    price retreats. The SL MUST stay active (not cancelled) so the 0.008 remainder
    stays protected.

    FAIL-before: old on_order_filled fired _cancel_bracket_orders() on the first
    fill → SL cancelled (_bracket_sl_id=None), remainder unprotected.
    """
    strat, event = _build_bracket_strategy(
        entry_side="BUY", fill_cid="TP2-CID", fill_qty=0.002,
        terminal_leg_is_closed=False,
    )
    _run_on_order_filled(strat, event)

    assert strat._bracket_sl_id == "SL-CID", (
        "SL was cancelled on a PARTIAL terminal-leg slice — remainder left with "
        "no stop (BUG 1)"
    )
    # The SL order must never have been cancelled.
    cancelled = [call.args[0].client_order_id for call in strat.cancel_order.call_args_list]
    assert "SL-CID" not in cancelled, f"SL cancelled while remainder open: {cancelled}"


def test_partial_tp2_first_slice_keeps_sl_active_short() -> None:
    """SHORT mirror of the LONG case: exit fill is BUY-side; SL still must survive
    a partial terminal-leg first slice."""
    strat, event = _build_bracket_strategy(
        entry_side="SELL", fill_cid="TP2-CID", fill_qty=0.002,
        terminal_leg_is_closed=False,
    )
    _run_on_order_filled(strat, event)

    assert strat._bracket_sl_id == "SL-CID"
    cancelled = [call.args[0].client_order_id for call in strat.cancel_order.call_args_list]
    assert "SL-CID" not in cancelled


def test_partial_full_qty_tp1_first_slice_keeps_sl_active() -> None:
    """Full-qty TP1 (tp1_close_pct=100 → terminal, _bracket_close_pct=100) partially
    fills its first slice. Same protection contract: SL stays active."""
    strat, event = _build_bracket_strategy(
        entry_side="BUY", fill_cid="TP1-CID", fill_qty=0.003,
        terminal_leg_is_closed=False, tp1_close_pct=100.0,
    )
    _run_on_order_filled(strat, event)

    assert strat._bracket_sl_id == "SL-CID"
    cancelled = [call.args[0].client_order_id for call in strat.cancel_order.call_args_list]
    assert "SL-CID" not in cancelled


# ── BUG 1 + BUG 2: full single-slice terminal leg cancels siblings, EXCLUDES self ─

def test_full_single_slice_tp2_cancels_siblings_excluding_self() -> None:
    """When the terminal TP2 leg fully fills in ONE slice (is_closed=True → position
    flattened), siblings ARE cancelled early (preserving the original intent), but
    the currently-filling TP2 leg is NEVER cancelled (BUG 2)."""
    strat, event = _build_bracket_strategy(
        entry_side="BUY", fill_cid="TP2-CID", fill_qty=0.010,
        terminal_leg_is_closed=True,
    )
    _run_on_order_filled(strat, event)

    cancelled = [call.args[0].client_order_id for call in strat.cancel_order.call_args_list]
    assert "SL-CID" in cancelled, "fully-filled terminal leg should cancel the SL"
    assert "TP1-CID" in cancelled
    assert "TP2-CID" not in cancelled, (
        "BUG 2: the leg currently filling (TP2) must never be cancelled"
    )
    assert strat._bracket_sl_id is None  # ids cleared after cancel


# ── BUG 2 unit: _cancel_bracket_orders excludes the filling leg ──────────────────

def test_cancel_bracket_orders_excludes_filling_leg() -> None:
    """Direct unit on the REAL _cancel_bracket_orders: the excluded (currently
    filling) SL leg is not cancelled; the other two are."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._bracket_sl_id = "SL-CID"
    strat._bracket_tp1_id = "TP1-CID"
    strat._bracket_tp2_id = "TP2-CID"
    orders = {
        "SL-CID": _FakeOrder("SL-CID", is_closed=False),
        "TP1-CID": _FakeOrder("TP1-CID", is_closed=False),
        "TP2-CID": _FakeOrder("TP2-CID", is_closed=False),
    }
    strat._fake_cache = _FakeCache(orders)
    strat.cancel_order = Mock()

    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = strat._fake_cache
        strat._cancel_bracket_orders(exclude_cid="SL-CID")

    cancelled = [call.args[0].client_order_id for call in strat.cancel_order.call_args_list]
    assert "SL-CID" not in cancelled, "BUG 2: excluded filling leg must not be cancelled"
    assert set(cancelled) == {"TP1-CID", "TP2-CID"}


def test_bracket_leg_order_is_closed_reflects_cache_state() -> None:
    """_bracket_leg_order_is_closed returns True only when the cached order is
    is_closed; False for a still-working (partial) order and for a missing id."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    orders = {
        "OPEN-CID": _FakeOrder("OPEN-CID", is_closed=False),
        "DONE-CID": _FakeOrder("DONE-CID", is_closed=True),
    }
    strat._fake_cache = _FakeCache(orders)
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = strat._fake_cache
        assert strat._bracket_leg_order_is_closed(ClientOrderId("DONE-CID")) is True
        assert strat._bracket_leg_order_is_closed(ClientOrderId("OPEN-CID")) is False
        assert strat._bracket_leg_order_is_closed(None) is False
        assert strat._bracket_leg_order_is_closed(ClientOrderId("MISSING")) is False
