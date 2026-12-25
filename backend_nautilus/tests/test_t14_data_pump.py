"""T14 (S21) — live data pump: yielding, FIFO, sentinel, errors, superseded quotes."""
from __future__ import annotations

import asyncio
import logging
import time

import pytest

from backend_nautilus.live import data_pump
from backend_nautilus.live.data_pump import (
    DataPumpInstallError,
    install_data_pump,
)


def _instrument():
    from backend_nautilus.data.catalog_helpers import make_instrument
    return make_instrument(taker_fee=0.00055, maker_fee=0.0002)


def _quote(iid, ts_ms, price=50000.0):
    from nautilus_trader.model.data import QuoteTick
    from nautilus_trader.model.objects import Price, Quantity
    ns = ts_ms * 1_000_000
    return QuoteTick(
        instrument_id=iid,
        bid_price=Price.from_str(f"{price:.1f}"),
        ask_price=Price.from_str(f"{price + 0.1:.1f}"),
        bid_size=Quantity.from_str("1.0"),
        ask_size=Quantity.from_str("1.0"),
        ts_event=ns,
        ts_init=ns,
    )


def _trade(iid, ts_ms, price=50000.0):
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Price, Quantity
    ns = ts_ms * 1_000_000
    return TradeTick(
        instrument_id=iid,
        price=Price.from_str(f"{price:.1f}"),
        size=Quantity.from_str("0.001"),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId(str(ts_ms)),
        ts_event=ns,
        ts_init=ns,
    )


class _Engine:
    def __init__(self, maxsize=0):
        self._data_queue = asyncio.Queue(maxsize=maxsize)
        self._sentinel = None
        self._log = logging.getLogger("test.data_pump")
        self.handled = []
        self.errors = []
        self.flags = []
        self._pre = None

    async def _run_data_queue(self):  # stock loop replaced by install
        raise AssertionError("stock loop must not run after install")

    def data_qsize(self):
        return self._data_queue.qsize()

    def _handle_data(self, data):
        if self._pre is not None:
            self._pre(data)
        self.flags.append(data_pump.current_quote_superseded())
        self.handled.append(data)

    def _handle_queue_exception(self, exc, queue_name):
        self.errors.append((type(exc).__name__, str(exc), queue_name))


def _run(coro):
    return asyncio.run(coro)


def test_install_replaces_loop_and_refuses_engine_missing_attributes():
    eng = _Engine()
    ctl = install_data_pump(eng, slice_s=0.002)
    assert ctl is not None
    assert eng._run_data_queue != _Engine._run_data_queue
    with pytest.raises(DataPumpInstallError) as ei:
        install_data_pump(object())
    assert "data engine" in str(ei.value).lower() or "attribute" in str(ei.value).lower()
    from types import SimpleNamespace
    bad = SimpleNamespace(
        _data_queue=asyncio.Queue(), _sentinel=None,
        _log=logging.getLogger("x"), data_qsize=lambda: 0,
        _run_data_queue=lambda: None,
    )
    with pytest.raises(DataPumpInstallError) as ei2:
        install_data_pump(bad)
    assert "_handle_data" in str(ei2.value)


def test_pump_preserves_trades_and_quotes_order_and_sets_superseded_only_for_newer_same_instrument():
    async def go():
        iid = _instrument().id
        other = type(iid).from_str("ETHUSDT-PERP.BINANCE")
        eng = _Engine()
        install_data_pump(eng)
        items = [
            _quote(iid, 1000, 50000.0),
            _trade(iid, 1001, 50001.0),
            _quote(iid, 1002, 50002.0),
            _quote(iid, 1003, 50003.0),  # newer same-instrument waiting for 1002
            _quote(other, 1004, 3000.0),
            _quote(iid, 1005, 50005.0),
        ]
        for item in items:
            await eng._data_queue.put(item)
        await eng._data_queue.put(None)
        task = asyncio.create_task(eng._run_data_queue())
        await asyncio.wait_for(task, 2.0)
        assert [id(x) for x in eng.handled] == [id(x) for x in items]
        # quote 1002 superseded by 1003; last quote of the burst processed;
        # trades are never marked superseded and other instrument does not
        # supersede our quote.
        assert eng.flags == [True, False, True, True, False, False]
        assert all(data_pump.current_quote_superseded() is False for _ in [0])

    _run(go())


def test_pump_stop_sentinel_keeps_items_after_sentinel_and_restart_works():
    async def go():
        iid = _instrument().id
        eng = _Engine()
        install_data_pump(eng)
        a, b = _quote(iid, 1000), _quote(iid, 1001)
        await eng._data_queue.put(a)
        await eng._data_queue.put(None)
        await eng._data_queue.put(b)
        await asyncio.wait_for(eng._run_data_queue(), 2.0)
        assert eng.handled == [a]
        assert eng.data_qsize() == 1
        # restart with the same engine (same installed method)
        await asyncio.wait_for(eng._run_data_queue(), 2.0)
        assert eng.handled == [a, b]

    _run(go())


def test_pump_cancellation_and_handler_exception_match_stock_loop():
    async def cancel_go():
        eng = _Engine()
        install_data_pump(eng)
        task = asyncio.create_task(eng._run_data_queue())
        await asyncio.sleep(0)
        task.cancel()
        # Stock Nautilus catches CancelledError, logs a warning and returns.
        await task
        assert task.done() and not task.cancelled()

    _run(cancel_go())

    async def error_go():
        iid = _instrument().id
        eng = _Engine()
        bad, good = _quote(iid, 1000), _trade(iid, 1001)
        def pre(data):
            if data is bad:
                raise RuntimeError("boom")
        eng._pre = pre
        install_data_pump(eng)
        await eng._data_queue.put(bad)
        await eng._data_queue.put(good)
        await eng._data_queue.put(None)
        await asyncio.wait_for(eng._run_data_queue(), 2.0)
        assert eng.errors == [("RuntimeError", "boom", "Data")]
        # item whose handler raised is consumed; following item still runs
        assert eng.handled == [good]

    _run(error_go())


def test_pump_handles_full_queue_in_order():
    async def go():
        iid = _instrument().id
        eng = _Engine(maxsize=2)
        install_data_pump(eng)
        items = [_quote(iid, 1000 + i) for i in range(40)]

        async def producer():
            for item in items:
                await eng._data_queue.put(item)
            await eng._data_queue.put(None)

        task = asyncio.create_task(eng._run_data_queue())
        prod = asyncio.create_task(producer())
        await asyncio.wait_for(asyncio.gather(prod, task), 5.0)
        assert [id(x) for x in eng.handled] == [id(x) for x in items]

    _run(go())


def test_pump_yields_every_slice_during_continuous_queue():
    async def go():
        iid = _instrument().id
        eng = _Engine()
        ctl = install_data_pump(eng, slice_s=0.002)
        # Handler that takes a little time so the pump has to yield.
        def slow(data):
            time.sleep(0.001)
        eng._pre = slow
        for i in range(20):
            await eng._data_queue.put(_trade(iid, 1000 + i))
        await eng._data_queue.put(None)
        ticks = []
        stop = False

        async def other():
            while not stop:
                ticks.append(time.perf_counter())
                await asyncio.sleep(0)

        ot = asyncio.create_task(other())
        await asyncio.wait_for(eng._run_data_queue(), 5.0)
        stop = True
        await ot
        assert len(eng.handled) == 20
        assert ctl.stats()["yields"] >= 1
        # The other task made progress while the data queue was non-empty.
        assert len(ticks) >= 2

    _run(go())


def test_launcher_refuses_session_when_engine_lacks_pump_attributes(capsys):
    from types import SimpleNamespace
    from scripts.run_live_nautilus import _install_intrabar_data_pump

    log = SimpleNamespace(error=lambda *a, **k: None, info=lambda *a, **k: None)
    node = SimpleNamespace(kernel=SimpleNamespace(data_engine=SimpleNamespace()))
    with pytest.raises(SystemExit) as ei:
        _install_intrabar_data_pump(node, log)
    assert ei.value.code == 2
    err = capsys.readouterr().err
    assert "ERROR" in err and "data engine" in err
