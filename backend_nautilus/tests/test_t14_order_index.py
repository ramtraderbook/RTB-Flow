"""T14 (S21) — live non-closed order index equivalence with the full scan."""
from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from backend_nautilus.signals.intrabar_protection import IntrabarProtection


@dataclass
class _Order:
    cid: str
    instrument: str
    strategy: str = "S-001"
    status_name: str = "ACCEPTED"
    leaves: float = 0.1
    reduce_only: bool = False
    order_type: str = "LIMIT"
    tags: list[str] = field(default_factory=list)

    @property
    def client_order_id(self):
        return self.cid

    @property
    def instrument_id(self):
        return self.instrument

    @property
    def strategy_id(self):
        return self.strategy

    @property
    def is_closed(self):
        return self.status_name in {"CANCELED", "FILLED", "REJECTED", "EXPIRED", "DENIED"}

    @property
    def status(self):
        return SimpleNamespace(name=self.status_name)

    @property
    def leaves_qty(self):
        return self.leaves

    @property
    def is_reduce_only(self):
        return self.reduce_only


class _Cache:
    def __init__(self):
        self._orders = {}
        self._closed_ids_override = None
        self.orders_calls = 0
        self.order_calls = 0
        self.raise_on_ids = False

    def add(self, order):
        self._orders[order.cid] = order
        return order

    def order(self, cid):
        self.order_calls += 1
        key = getattr(cid, "value", str(cid))
        return self._orders.get(key)

    def client_order_ids(self):
        if self.raise_on_ids:
            raise RuntimeError("no ids")
        return {o.cid for o in self._orders.values()}

    def client_order_ids_closed(self):
        if self.raise_on_ids:
            raise RuntimeError("no ids")
        if self._closed_ids_override is not None:
            return set(self._closed_ids_override)
        return {o.cid for o in self._orders.values() if o.is_closed}

    def orders(self, instrument_id=None, **kwargs):
        self.orders_calls += 1
        vals = list(self._orders.values())
        if instrument_id is not None:
            vals = [o for o in vals if o.instrument == instrument_id]
        return sorted(vals, key=lambda o: o.cid)

    def full_scan_non_closed(self, iid):
        return sorted(
            (o for o in self._orders.values()
             if o.instrument == iid and not o.is_closed),
            key=lambda o: o.cid,
        )


def _owner(cache, iid="BTCUSDT-PERP.BINANCE", sid="S-001"):
    strategy = SimpleNamespace(
        _instrument_id=iid,
        cache=cache,
        id=sid,
        _cached_order=lambda cid: cache.order(cid),
    )
    return strategy, IntrabarProtection(strategy)


def _ids(orders):
    return [o.cid for o in orders]


def test_index_matches_full_scan_including_other_instruments_and_strategies():
    cache = _Cache()
    cache.add(_Order("a", "BTCUSDT-PERP.BINANCE", tags=["RTB-LEG:entry"]))
    cache.add(_Order("b", "BTCUSDT-PERP.BINANCE", reduce_only=True, order_type="STOP_MARKET"))
    cache.add(_Order("other-strat", "BTCUSDT-PERP.BINANCE", strategy="S-002", tags=["RTB-LEG:entry"]))
    cache.add(_Order("other-inst", "ETHUSDT-PERP.BINANCE", tags=["RTB-LEG:entry"]))
    closed = cache.add(_Order("closed", "BTCUSDT-PERP.BINANCE", status_name="CANCELED"))
    strategy, owner = _owner(cache)
    got = owner._all_cache_orders()
    assert _ids(got) == _ids(cache.full_scan_non_closed("BTCUSDT-PERP.BINANCE"))
    assert "other-inst" not in _ids(got)
    assert "closed" not in _ids(got)
    # Second call uses the index (no full scan).
    calls = cache.orders_calls
    assert _ids(owner._all_cache_orders()) == _ids(got)
    assert cache.orders_calls == calls
    # Callers filter by session strategy and closed state.
    assert owner._has_live_market_close() is False
    assert "a" in _ids(owner._working_entry_orders())
    assert "other-strat" not in _ids(owner._working_entry_orders())


def test_rebuilds_when_sizes_change_and_counter_moves_and_sees_reopened_order():
    cache = _Cache()
    a = cache.add(_Order("a", "BTCUSDT-PERP.BINANCE", tags=["RTB-LEG:entry"]))
    b = cache.add(_Order("b", "BTCUSDT-PERP.BINANCE", status_name="CANCELED"))
    strategy, owner = _owner(cache)
    assert _ids(owner._all_cache_orders()) == ["a"]

    # Size of client_order_ids() changes.
    c = cache.add(_Order("c", "BTCUSDT-PERP.BINANCE"))
    assert _ids(owner._all_cache_orders()) == ["a", "c"]

    # Closed order that fills later: CANCELED -> PARTIALLY_FILLED is reported
    # by an order event (counter moves) and must be seen again.
    b.status_name = "PARTIALLY_FILLED"
    owner.note_order_event()
    assert _ids(owner._all_cache_orders()) == ["a", "b", "c"]

    # Same sizes and even a stale closed-id set: an order-event counter move
    # forces a rebuild that uses the full scan and sees the reopened order.
    cache._closed_ids_override = {"b"}
    assert b.cid in cache.client_order_ids_closed()
    owner.note_order_event()
    assert _ids(owner._all_cache_orders()) == ["a", "b", "c"]

    # Closed set size changes (a closes).
    a.status_name = "FILLED"
    assert _ids(owner._all_cache_orders()) == ["b", "c"]


def test_counter_move_with_same_set_sizes_rebuilds_full_scan():
    cache = _Cache()
    first = cache.add(_Order("a", "BTCUSDT-PERP.BINANCE"))
    second = cache.add(_Order("b", "BTCUSDT-PERP.BINANCE", status_name="CANCELED"))
    strategy, owner = _owner(cache)
    assert _ids(owner._all_cache_orders()) == ["a"]
    # Swap open/closed with identical sizes of all ids and closed ids: the
    # indexed order becomes closed, so the next call must rebuild (doubt).
    first.status_name = "CANCELED"
    second.status_name = "ACCEPTED"
    assert _ids(owner._all_cache_orders()) == ["b"]


def test_full_scan_fallback_on_cache_doubt_and_restart_with_orders_in_cache():
    cache = _Cache()
    cache.add(_Order("a", "BTCUSDT-PERP.BINANCE"))
    cache.add(_Order("b", "BTCUSDT-PERP.BINANCE", status_name="CANCELED"))
    strategy, owner = _owner(cache)
    assert _ids(owner._all_cache_orders()) == ["a"]

    # client_order_ids fails -> full scan fallback.
    cache.raise_on_ids = True
    assert _ids(owner._all_cache_orders()) == ["a"]
    cache.raise_on_ids = False

    # A new owner after a restart (cache already has orders) builds from cache.
    strategy2, owner2 = _owner(cache)
    assert _ids(owner2._all_cache_orders()) == ["a"]
    cache.add(_Order("c", "BTCUSDT-PERP.BINANCE", tags=["RTB-LEG:entry"], leaves=0.05))
    assert _ids(owner2._all_cache_orders()) == ["a", "c"]


def test_live_cover_and_close_callers_still_use_live_orders_only():
    cache = _Cache()
    cache.add(_Order("entry", "BTCUSDT-PERP.BINANCE", tags=["RTB-LEG:entry"], order_type="MARKET", leaves=1.0))
    cache.add(_Order("stop", "BTCUSDT-PERP.BINANCE", reduce_only=True, order_type="STOP_MARKET", leaves=0.4))
    cache.add(_Order("stop-filled", "BTCUSDT-PERP.BINANCE", reduce_only=True, order_type="STOP_MARKET", status_name="FILLED", leaves=0.0))
    cache.add(_Order("close", "BTCUSDT-PERP.BINANCE", reduce_only=True, order_type="MARKET", leaves=0.2))
    strategy, owner = _owner(cache)
    assert owner._live_cover_qty() == pytest.approx(0.6)
    assert owner._has_live_market_close() is True
    assert _ids(owner._working_entry_orders()) == ["entry"]
    # Reopened closed stop is seen by cover caller.
    cache._orders["stop-filled"].status_name = "PARTIALLY_FILLED"
    cache._orders["stop-filled"].leaves = 0.1
    owner.note_order_event()
    assert owner._live_cover_qty() == pytest.approx(0.7)
