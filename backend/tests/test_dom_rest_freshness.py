"""Synthetic dashboard-free REST DOM regressions."""
import asyncio
import time
from types import SimpleNamespace

from backend.api import routes
from backend.engine.dom import DOMProcessor
from backend.api import dom_snapshot
from fastapi import HTTPException
import pytest
import threading


def book():
    dom = DOMProcessor()
    dom.update_price(100)
    dom.initialize_book([[99, 1.5]], [[101, 2]])
    dom.apply_depth_update({"bids": [], "asks": [], "timestamp": time.time() * 1000,
                            "final_update_id": 1})
    return dom


def test_rest_without_dashboard(monkeypatch):
    dom = book()
    monkeypatch.setattr(routes, "_app_state", SimpleNamespace(dom_processor=dom))
    result = asyncio.run(routes.get_dom())
    assert result["bids"] == [[90, 1.5]]
    assert result["timestamp"] == dom._last_depth_timestamp
    assert dom.last_snapshot == {}


@pytest.mark.parametrize("state", ["missing", "invalid", "stale", "timestamp", "future", "price", "empty", "resync"])
def test_unavailable(monkeypatch, state):
    dom = book()
    if state == "missing":
        dom = DOMProcessor()
    elif state == "invalid":
        dom.invalidate_book("synthetic gap")
    elif state == "stale":
        dom._last_depth_timestamp -= 16000
    elif state == "timestamp":
        dom._last_depth_timestamp = float("nan")
    elif state == "future":
        dom._last_depth_timestamp += 60000
    elif state == "price":
        dom.update_price(0)
    elif state == "empty":
        dom.apply_diff([[99, 0]], [[101, 0]])
    elif state == "resync":
        dom.swap_book({99: 5}, {101: 6})
    monkeypatch.setattr(routes, "_app_state", SimpleNamespace(dom_processor=dom))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(routes.get_dom())
    assert exc.value.status_code == 503


def test_fixed_grouping_oracle(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 1000.0)
    dom = DOMProcessor()
    dom.update_price(20005)
    dom.initialize_book(
        [[20004, 1.123456], [20001, 2], [10005, 3], [10004, 99], [20006, 99]],
        [[20006, 2.234567], [20009, 1], [30005, 4], [30006, 99], [20004, 99]],
    )
    dom.apply_depth_update({"bids": [], "asks": [], "timestamp": 1000000,
                            "final_update_id": 1})
    for price, quantity, maker in [(20004, 0.123456, False), (20006, 0.234567, True),
                                   (20015, 0.5, False), (9999, 99, False),
                                   (30010, 99, True)]:
        dom.process_trade({"price": price, "quantity": quantity, "is_buyer_maker": maker})
    monkeypatch.setattr(routes, "_app_state", SimpleNamespace(dom_processor=dom))
    # Literal oracle: no grouping/build_snapshot helper computes these values.
    assert asyncio.run(routes.get_dom()) == {
        "bids": [[20000, 3.1235], [10000, 3]],
        "asks": [[20000, 3.2346], [30000, 4]],
        "footprint": {20000: [0.1235, 0.2346], 20010: [0.5, 0.0]},
        "bid_total": 6.1235, "ask_total": 7.2346, "ratio": 0.8464,
        "group_base": 10, "footprint_start": 1000.0, "timestamp": 1000000,
    }


def test_synthetic_http_status_and_json(monkeypatch):
    import httpx
    from fastapi import FastAPI

    app = FastAPI()
    app.get("/api/dom")(routes.get_dom)
    dom = book()
    monkeypatch.setattr(routes, "_app_state", SimpleNamespace(dom_processor=dom))

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://synthetic") as client:
            response = await client.get("/api/dom")
            assert response.status_code == 200
            assert response.json()["bids"] == [[90, 1.5]]
            assert response.json()["timestamp"] == dom._last_depth_timestamp
            dom.invalidate_book("synthetic")
            response = await client.get("/api/dom")
            assert response.status_code == 503
            assert response.json() == {"detail": "DOM unavailable, unsynchronized or stale"}

    asyncio.run(run())


def test_grouping_parity(monkeypatch):
    dom = book()
    dom.apply_diff([[98.5, 0.123456], [89, 3], [-20000, 10]], [[102, 0.333333], [20000, 10]])
    dom.process_trade({"price": 99, "quantity": 0.123456, "is_buyer_maker": False})
    dom.process_trade({"price": 101, "quantity": 0.234567, "is_buyer_maker": True})
    expected = dom.build_snapshot()
    monkeypatch.setattr(routes, "_app_state", SimpleNamespace(dom_processor=dom))
    assert asyncio.run(routes.get_dom()) == expected


def test_single_flight_ttl_and_instance_isolation(monkeypatch):
    calls = []
    original = DOMProcessor.group_levels
    def counted(raw):
        calls.append(raw)
        return original(raw)
    monkeypatch.setattr(DOMProcessor, "group_levels", staticmethod(counted))
    async def run():
        dom = book()
        results = await asyncio.gather(*(dom_snapshot.get_rest_dom(dom) for _ in range(30)))
        assert len(calls) == 1
        assert all(result == results[0] for result in results)
        dom.apply_depth_update({"timestamp": time.time() * 1000, "bids": [[99, 7]],
                                "prev_final_update_id": dom._last_update_id, "final_update_id": 2})
        assert await dom_snapshot.get_rest_dom(dom) == results[0]
        dom._rest_dom_snapshot.captured_at -= 1
        assert (await dom_snapshot.get_rest_dom(dom))["bid_total"] == 7
        assert len(calls) == 2
        await dom_snapshot.get_rest_dom(book())
        assert len(calls) == 3
        dom.invalidate_book("synthetic")
        with pytest.raises(HTTPException):
            await dom_snapshot.get_rest_dom(dom)
    asyncio.run(run())


@pytest.mark.parametrize("change", ["diff", "invalidate", "swap", "stale"])
def test_worker_reads_detached_coherent_capture(monkeypatch, change):
    started = threading.Event()
    release = threading.Event()
    original = DOMProcessor.group_levels
    def delayed(raw):
        started.set()
        assert release.wait(5)
        return original(raw)
    monkeypatch.setattr(DOMProcessor, "group_levels", staticmethod(delayed))
    async def run():
        dom = book()
        timestamp = dom._last_depth_timestamp
        pending = asyncio.create_task(dom_snapshot.get_rest_dom(dom))
        try:
            while not started.is_set():
                await asyncio.sleep(0.001)
            if change == "diff":
                dom.apply_diff([[99, 0], [98, 9]], [[101, 4]])
                dom._last_depth_timestamp += 1
            elif change == "invalidate":
                dom.invalidate_book("synthetic")
            elif change == "swap":
                dom.swap_book({99: 8}, {101: 8})
                dom.apply_depth_update({"timestamp": time.time() * 1000})
            else:
                dom._last_depth_timestamp -= 16000
        finally:
            release.set()
        if change == "diff":
            result = await pending
            assert result["bids"] == [[90, 1.5]]
            assert result["asks"] == [[100, 2]]
            assert result["timestamp"] == timestamp
        else:
            with pytest.raises(HTTPException):
                await pending
    asyncio.run(run())


def test_cancellation_does_not_duplicate_shared_work(monkeypatch):
    started = threading.Event()
    release = threading.Event()
    calls = []
    original = DOMProcessor.group_levels
    def delayed(raw):
        calls.append(raw)
        started.set()
        assert release.wait(5)
        return original(raw)
    monkeypatch.setattr(DOMProcessor, "group_levels", staticmethod(delayed))
    async def run():
        dom = book()
        first = asyncio.create_task(dom_snapshot.get_rest_dom(dom))
        try:
            while not started.is_set():
                await asyncio.sleep(0.001)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(dom_snapshot.get_rest_dom(dom))
            await asyncio.sleep(0)
        finally:
            release.set()
        assert (await second)["bid_total"] == 1.5
        assert len(calls) == 1
    asyncio.run(run())


def test_empty_grouping_failure_is_also_bounded(monkeypatch):
    calls = []
    original = DOMProcessor.group_levels
    def counted(raw):
        calls.append(raw)
        return original(raw)
    monkeypatch.setattr(DOMProcessor, "group_levels", staticmethod(counted))
    async def run():
        dom = book()
        dom.apply_diff([[99, 0]], [])
        for _ in range(10):
            with pytest.raises(HTTPException):
                await dom_snapshot.get_rest_dom(dom)
        assert len(calls) == 1
    asyncio.run(run())


@pytest.mark.parametrize("elapsed", [0.501, dom_snapshot.DEPTH_FRESHNESS_MAX_AGE + 1])
def test_slow_worker_capture_age_and_ttl(monkeypatch, elapsed):
    clock = {"now": 1000.0}
    monkeypatch.setattr(time, "time", lambda: clock["now"])
    monkeypatch.setattr(time, "monotonic", lambda: clock["now"])
    release = threading.Event()
    original = DOMProcessor.group_levels
    calls = []

    async def run():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()

        def delayed(raw):
            calls.append(raw)
            if len(calls) == 1:
                loop.call_soon_threadsafe(started.set)
                assert release.wait(5)
            return original(raw)

        monkeypatch.setattr(DOMProcessor, "group_levels", staticmethod(delayed))
        dom = book()
        first = asyncio.create_task(dom_snapshot.get_rest_dom(dom))
        try:
            await started.wait()
            second = asyncio.create_task(dom_snapshot.get_rest_dom(dom))
            # Event-loop callback ordering ensures the second waiter joins first.
            joined = asyncio.Event()
            loop.call_soon(joined.set)
            await joined.wait()
            assert len(calls) == 1
            clock["now"] += elapsed
            dom.apply_depth_update({"timestamp": clock["now"] * 1000,
                                    "bids": [[99, 7]], "asks": [],
                                    "prev_final_update_id": 1, "final_update_id": 2})
        finally:
            release.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        if elapsed > dom_snapshot.DEPTH_FRESHNESS_MAX_AGE:
            assert all(isinstance(result, HTTPException) and result.status_code == 503
                       for result in results)
            assert dom._rest_dom_snapshot.cached is None
        else:
            assert all(result["bid_total"] == 1.5 for result in results)
            assert all(result["timestamp"] == 1000000 for result in results)
        assert len(calls) == 1
        # A computation longer than TTL must not receive a new TTL on completion.
        refreshed = await dom_snapshot.get_rest_dom(dom)
        assert refreshed["bid_total"] == 7
        assert refreshed["timestamp"] == clock["now"] * 1000
        assert len(calls) == 2
        assert await dom_snapshot.get_rest_dom(dom) is refreshed
        assert len(calls) == 2

    asyncio.run(run())


def test_cached_measurement_is_not_relabelled_or_reused_when_stale(monkeypatch):
    async def run():
        dom = book()
        first = await dom_snapshot.get_rest_dom(dom)
        dom._rest_dom_snapshot.cached["timestamp"] -= 16000
        # Current input remains fresh, so rebuild rather than return expired data.
        refreshed = await dom_snapshot.get_rest_dom(dom)
        assert refreshed["timestamp"] == dom._last_depth_timestamp
        assert refreshed is not first
    asyncio.run(run())
