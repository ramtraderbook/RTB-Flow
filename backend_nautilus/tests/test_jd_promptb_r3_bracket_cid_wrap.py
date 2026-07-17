"""JD PROMPT B r3 (residual) — `_modify_bracket_sl` / `_resize_bracket_sl_to_remaining`
must wrap the tracked bracket-leg id in `ClientOrderId` before calling `cache.order()`.

Same bug class as the H1 sweep (mem-noted in `_cancel_bracket_orders`,
`_bracket_leg_order_is_closed`, `_record_native_partial_close`,
`_handle_exit_rejection`): the real Nautilus `Cache.order` is Cython-typed
``cpdef Order order(self, ClientOrderId client_order_id)`` (cache.pyx:4632) and
raises ``TypeError`` for a bare ``str``. Two sibling call sites —
`_modify_bracket_sl` (trailing-SL modify) and `_resize_bracket_sl_to_remaining`
(SL qty shrink after a TP1 partial) — were left UNWRAPPED by that sweep, still
passing `cid` (from `_bracket_sl_id`) directly to `self.cache.order(cid)`.

Verified NOT a live bug today: every assignment site of `_bracket_sl_id` stamps
either `None` or a real `order.client_order_id` (from an `Order` object created
via `self.order_factory.stop_market(...)` / `.limit(...)` and submitted via
`self.submit_order(...)`, see `_submit_protective_orders` ~2270-2348) — never a
bare str. This is uniformity/robustness hardening only: a future str-stamped id
must not silently break these two lookups the way it silently broke the
watchdog and retry lookup that motivated the original sweep.

The fake cache below enforces the REAL `Cache.order()` contract (a bare str
MUST raise TypeError) — it must never be MORE permissive than the real
dependency (mem #2679: a str-coercing fake hid a production dead-code bug for
two full JD rounds). Before this fix, calling either method with the tracked
id as a bare str would raise inside the method's own `try/except Exception`
and silently no-op (order=None) — the strict fake below proves the wrap makes
the ClientOrderId case (the ONLY case that occurs in production) actually
reach a real order and DO something, instead of merely "not crashing".

Run via .venv-nautilus ONLY:
    ./.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_jd_promptb_r3_bracket_cid_wrap.py -v

Collection isolation: pytest.ini sets testpaths = backend/tests, so this file
(under backend_nautilus/tests/) is NOT collected by a bare `pytest` run —
pass the path explicitly.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nautilus_trader.model.identifiers import ClientOrderId  # noqa: E402

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy  # noqa: E402


class _FakeInstrument:
    """Minimal stand-in exposing only what `_modify_bracket_sl` needs
    (`make_price`); the real Nautilus `Price` wraps a float that supports
    `float()`, so a bare float is a sufficient double here."""

    def make_price(self, value: float) -> float:
        return float(value)


class _FakeOrder:
    def __init__(self, cid, quantity: float = 0.010, is_closed: bool = False) -> None:
        self.client_order_id = cid
        self.quantity = quantity
        self.is_closed = is_closed


class _FakeCache:
    """Enforces the REAL Cache.order() contract (Cython-typed
    `cpdef Order order(self, ClientOrderId client_order_id)`, cache.pyx:4632) —
    a bare str MUST raise TypeError there, so this fake must never be more
    permissive than the real dependency (a str-coercing fake hid a production
    dead-code bug for two full JD rounds)."""

    def __init__(self, orders: dict, instrument=None) -> None:
        self._orders = orders
        self._instrument = instrument

    def order(self, cid):
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Cache.order() requires a ClientOrderId, got {type(cid).__name__} ({cid!r})"
            )
        return self._orders.get(str(cid))

    def instrument(self, inst_id):
        return self._instrument  # None by default -> legacy 3dp quantize fallback


def _bare_strategy() -> YAMLSignalStrategy:
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    return strat


@patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock)
def test_modify_bracket_sl_reaches_real_order_with_client_order_id(mock_cache) -> None:
    """`_modify_bracket_sl` wraps `_bracket_sl_id` in `ClientOrderId` before the
    lookup — against a cache that REJECTS a bare str, the modify must still
    reach the real order and call `modify_order`."""
    cid = ClientOrderId("SL-CID-WRAP-1")
    strat = _bare_strategy()
    strat._bracket_sl_id = cid
    order = _FakeOrder(cid, quantity=0.010, is_closed=False)
    mock_cache.return_value = _FakeCache({str(cid): order}, instrument=_FakeInstrument())
    strat.modify_order = Mock()

    strat._modify_bracket_sl(49_500.0)

    strat.modify_order.assert_called_once()
    called_order, kwargs = strat.modify_order.call_args.args[0], strat.modify_order.call_args.kwargs
    assert called_order is order
    assert float(kwargs["trigger_price"]) == 49_500.0


@patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock)
def test_modify_bracket_sl_noop_when_order_closed(mock_cache) -> None:
    """Control: a closed SL order is a clean no-op (order found, but is_closed)."""
    cid = ClientOrderId("SL-CID-WRAP-2")
    strat = _bare_strategy()
    strat._bracket_sl_id = cid
    order = _FakeOrder(cid, quantity=0.010, is_closed=True)
    mock_cache.return_value = _FakeCache({str(cid): order})
    strat.modify_order = Mock()

    strat._modify_bracket_sl(49_500.0)

    strat.modify_order.assert_not_called()


@patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock)
def test_resize_bracket_sl_to_remaining_reaches_real_order_with_client_order_id(
    mock_cache,
) -> None:
    """`_resize_bracket_sl_to_remaining` wraps `_bracket_sl_id` in `ClientOrderId`
    before the lookup — against a cache that REJECTS a bare str, the resize
    must still reach the real order and shrink its quantity."""
    cid = ClientOrderId("SL-CID-WRAP-3")
    strat = _bare_strategy()
    strat._bracket_sl_id = cid
    order = _FakeOrder(cid, quantity=0.010, is_closed=False)
    mock_cache.return_value = _FakeCache({str(cid): order})
    strat.modify_order = Mock()

    strat._resize_bracket_sl_to_remaining(0.006)

    strat.modify_order.assert_called_once()
    called_order = strat.modify_order.call_args.args[0]
    called_qty = strat.modify_order.call_args.kwargs["quantity"]
    assert called_order is order
    assert float(called_qty) == 0.006


@patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock)
def test_resize_bracket_sl_to_remaining_noop_when_not_shrinking(mock_cache) -> None:
    """Control: resize is a no-op when the new qty is not smaller than the
    order's current quantity (never enlarges, per the docstring guard)."""
    cid = ClientOrderId("SL-CID-WRAP-4")
    strat = _bare_strategy()
    strat._bracket_sl_id = cid
    order = _FakeOrder(cid, quantity=0.010, is_closed=False)
    mock_cache.return_value = _FakeCache({str(cid): order})
    strat.modify_order = Mock()

    strat._resize_bracket_sl_to_remaining(0.010)

    strat.modify_order.assert_not_called()


def test_both_methods_are_noop_when_bracket_sl_id_is_none() -> None:
    """Control: no working SL id -> both methods return immediately, no cache
    access at all (property left unpatched on purpose to prove it's untouched)."""
    strat = _bare_strategy()
    strat._bracket_sl_id = None
    strat.modify_order = Mock()

    strat._modify_bracket_sl(49_500.0)
    strat._resize_bracket_sl_to_remaining(0.006)

    strat.modify_order.assert_not_called()
