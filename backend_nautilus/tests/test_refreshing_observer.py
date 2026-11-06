"""Synthetic live producer/owner-loop contract; no network or trading node."""
import asyncio
from threading import Thread

import pytest
from nautilus_trader.model.data import TradeTick

from backend_nautilus.live.refreshing_observer import RefreshingObserver
from backend_nautilus.tests.test_refreshing_actor import (
    EMPTY, UNKNOWN, deliver, events, setup, values,
)
from backend_nautilus.tests.test_pulling_actor import ID, snapshot, tick


def submit(observer, event):
    return (observer.submit_trade if isinstance(event, TradeTick)
            else observer.submit_snapshot)(event)


async def flush():
    await asyncio.sleep(0)  # Yield to already queued callbacks, not a timed wait.


@pytest.mark.parametrize('sides', [('bid',), ('ask',), ('bid', 'ask')])
def test_observer_matches_actor_after_every_event_and_copies_views(sides):
    async def run():
        observer = RefreshingObserver(asyncio.get_running_loop(), ID)
        actor, registry = setup()
        for event in events(sides):
            assert submit(observer, event) is True
            deliver(actor, event)
            await flush()
            assert observer.get_indicators() == values(registry)
        assert observer.get_indicators()['refreshing_active'] is True
        view = observer.get_indicators()
        view['refreshing_levels'][0]['side'] = 'corrupt caller copy'
        assert observer.get_indicators() == values(registry)
        observer.close()
        assert observer.get_indicators() == UNKNOWN
    asyncio.run(run())


def test_background_producer_only_delivers_when_owner_loop_runs():
    async def run():
        observer = RefreshingObserver(asyncio.get_running_loop(), ID)
        results = []
        thread = Thread(target=lambda: results.extend(submit(observer, e) for e in events()))
        thread.start()
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert all(results) and len(results) == len(list(events()))
        assert observer.get_indicators() == UNKNOWN  # No producer-thread writes.
        await flush()
        assert observer.get_indicators()['refreshing_side'] == 'BID'
        observer.close()
    asyncio.run(run())


@pytest.mark.parametrize('flag', ['gap', 'no_data'])
def test_gap_seed_and_recovery(flag):
    async def run():
        observer = RefreshingObserver(asyncio.get_running_loop(), ID)
        for event in events(): assert submit(observer, event)
        await flush()
        assert observer.get_indicators()['refreshing_active'] is True
        assert observer.submit_snapshot(snapshot(5000, **{flag: True}))
        await flush()
        assert observer.get_indicators() == UNKNOWN
        assert observer.submit_snapshot(snapshot(6000))
        await flush()
        assert observer.get_indicators() == UNKNOWN
        assert observer.submit_snapshot(snapshot(6100))
        await flush()
        assert observer.get_indicators() == EMPTY
        for event in events(start=7000): assert submit(observer, event)
        await flush()
        assert observer.get_indicators()['refreshing_active'] is True
        observer.close()
    asyncio.run(run())


@pytest.mark.parametrize('kind', ['source_loss', 'close', 'overflow'])
def test_loss_latches_unknown_discards_pending_and_never_rearms(kind):
    async def run():
        observer = RefreshingObserver(asyncio.get_running_loop(), ID, max_pending=16)
        for event in events(): assert submit(observer, event)
        await flush()
        assert observer.get_indicators()['refreshing_active'] is True
        assert observer.submit_snapshot(snapshot(5000))
        if kind == 'source_loss':
            observer.source_unavailable()
        elif kind == 'close':
            observer.close()
        else:
            for i in range(15): assert observer.submit_snapshot(snapshot(5100 + i))
            assert observer.submit_snapshot(snapshot(5200)) is False
        assert observer.get_indicators() == UNKNOWN
        await flush()
        assert observer.get_indicators() == UNKNOWN
        assert observer.submit_trade(tick(6000)) is False
        assert observer.submit_snapshot(snapshot(6100)) is False
        observer.close()
    asyncio.run(run())


def test_equal_timestamp_trade_after_snapshot_is_fail_closed():
    async def run():
        observer = RefreshingObserver(asyncio.get_running_loop(), ID)
        for event in events(): assert submit(observer, event)
        await flush()
        assert observer.get_indicators()['refreshing_active'] is True
        assert observer.submit_trade(tick(4100))
        await flush()
        assert observer.get_indicators() == UNKNOWN
        observer.close()
    asyncio.run(run())


def test_callback_failure_disables_and_closed_loop_has_no_offthread_fallback():
    class BrokenPrices(list):
        def __iter__(self): raise RuntimeError('synthetic callback failure')
    async def run():
        observer = RefreshingObserver(asyncio.get_running_loop(), ID)
        for event in events(): assert submit(observer, event)
        await flush()
        assert observer.get_indicators()['refreshing_active'] is True
        bad = snapshot(5000)
        bad.bid_prices = BrokenPrices(bad.bid_prices)
        assert observer.submit_snapshot(bad)
        await flush()
        assert observer.get_indicators() == UNKNOWN
        assert not observer.submit_snapshot(snapshot(6000))
        observer.close()
    asyncio.run(run())
    loop = asyncio.new_event_loop()
    observer = RefreshingObserver(loop, ID)
    loop.close()
    assert not observer.submit_snapshot(snapshot(1000))
    assert observer.get_indicators() == UNKNOWN
    observer.close()


def test_reads_require_owner_loop_before_close():
    loop = asyncio.new_event_loop()
    observer = RefreshingObserver(loop, ID)
    try:
        with pytest.raises(RuntimeError, match='^refreshing observer reads require the owning loop$'):
            observer.get_indicators()
    finally:
        observer.close()
        loop.close()
    assert observer.get_indicators() == UNKNOWN
