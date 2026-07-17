"""FIX 2 — a trailing_stop bracket fill must stamp intended_price = current_sl.

REGRESSION from PR #225 FIX G. FIX G relabels a trailing-RAISED bracket SL fill to
"trailing_stop". But BOTH intended_price population blocks in ``on_order_filled``
only branch on ``_bracket_reason == "stop_loss"`` — so a trailing_stop fill got
intended_price / exit_price = None (audit/display fields), where before FIX G it was
the SL level. Two paths are affected: the first-stamp path (``_pending_native_exit``
is None → build the pending dict) and the refresh path (a stale sibling pending is
refreshed to the actually-closing leg's level).

Fix: treat trailing_stop like stop_loss in BOTH blocks → intended = current_sl.
Audit/display-only; must NOT feed realized_pnl.

Mutation-proof: without the trailing_stop branch, intended_price stays None → RED.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_trailing_stop_intended_price_fix2.py -v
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

_SL_LEVEL = 49_500.0  # the trailing-raised SL level (== position.current_sl)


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


def _base_strategy():
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._native_bracket_exits = True
    strat._sim = None
    strat._instrument_id = None  # guard short-circuits
    strat._native_submitted_client_ids = {"SL-CID"}
    strat.native_orphan_fills = []
    strat._native_ledger = SimpleNamespace(
        record_order_event=Mock(), record_commission=Mock(), record_trade=Mock(),
    )
    strat._native_last_realized_pnl = 0.0
    strat._native_trade_counter = 1
    strat._native_exit_rejection_count = 0
    strat._native_partial_close_no_cache_warned_positions = set()
    strat._native_overfill_flatten_in_flight = False
    strat._bracket_sl_id = "SL-CID"
    strat._bracket_tp1_id = "TP1-CID"
    strat._bracket_tp2_id = None
    strat._bracket_sl_trailing_raised = True  # → labels trailing_stop
    strat._current_position = SimpleNamespace(
        direction="LONG", current_sl=_SL_LEVEL, tp1_price=51_000.0, tp2_price=None,
        remaining_pct=100.0, tp1_hit=False,
        exit_config=SimpleNamespace(tp1_close_pct=100.0),
    )
    strat._cancel_bracket_orders = Mock()
    strat.cancel_order = Mock()
    strat._fake_cache = _FakeCache({"SL-CID": _FakeOrder("SL-CID", is_closed=True)})
    return strat


def _sl_fill_event(*, qty: float, price: float, ts: int):
    return SimpleNamespace(
        ts_event=ts, client_order_id="SL-CID", order_id="O-SL",
        position_id="P-1", order_side="SELL", last_px=price, price=price,
        last_qty=qty, commission=0.05, realized_pnl=None,
        instrument_id="BTCUSDT-PERP.BINANCE",
    )


def _run(strat, event):
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = strat._fake_cache
        YAMLSignalStrategy.on_order_filled(strat, event)


def test_trailing_stop_first_stamp_intended_price_is_current_sl():
    """First-stamp path (_pending_native_exit is None): a trailing_stop SL fill must
    record intended_price / exit_price == current_sl, not None."""
    strat = _base_strategy()
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._native_open_trade = {
        "id": 1, "entry_side": "BUY", "position_id": "P-1",
        "entry_position_id": "P-1", "entry_quantity": 0.010, "status": "OPEN",
    }

    _run(strat, _sl_fill_event(qty=0.010, price=_SL_LEVEL, ts=1_000))

    assert strat._pending_native_exit is not None
    assert strat._pending_native_exit["reason"] == "trailing_stop"
    assert strat._pending_native_exit["intended_price"] == _SL_LEVEL, (
        "first-stamp trailing_stop intended_price must equal current_sl, got "
        f"{strat._pending_native_exit['intended_price']}"
    )
    assert strat._pending_native_exit["exit_price"] == _SL_LEVEL
    # And it flows to the audit fields on the open trade.
    assert strat._native_open_trade["exit_intended_price"] == _SL_LEVEL
    assert strat._native_open_trade["exit_signal_price"] == _SL_LEVEL


def test_trailing_stop_refresh_path_intended_price_is_current_sl():
    """Refresh path (a stale sibling bracket_fill pending is present): a trailing_stop
    SL fill must refresh intended_price / exit_price to current_sl, not None. The
    stale pending is a non-finalizable TP1 (exit_fill_quantity=0 → finalize no-ops),
    so control reaches the refresh elif."""
    strat = _base_strategy()
    strat._pending_native_exit = {
        "reason": "take_profit_1", "close_pct": 50.0, "source": "bracket_fill",
        "intended_price": 51_000.0, "exit_price": 51_000.0, "intended_time": 500,
    }
    strat._pending_native_exit_reason = "take_profit_1"
    strat._native_open_trade = {
        "id": 1, "entry_side": "BUY", "position_id": "P-1",
        "entry_position_id": "P-1", "entry_quantity": 0.010,
        "exit_fill_quantity": 0.0,  # finalize no-ops (no real deferred fill)
        "status": "OPEN",
    }

    _run(strat, _sl_fill_event(qty=0.010, price=_SL_LEVEL, ts=1_000))

    # Refresh path fired: reason unchanged on the dict, intended refreshed to the SL.
    assert strat._pending_native_exit["intended_price"] == _SL_LEVEL, (
        "refresh-path trailing_stop intended_price must equal current_sl, got "
        f"{strat._pending_native_exit['intended_price']}"
    )
    assert strat._pending_native_exit["exit_price"] == _SL_LEVEL
    assert strat._pending_native_exit_reason == "trailing_stop"
