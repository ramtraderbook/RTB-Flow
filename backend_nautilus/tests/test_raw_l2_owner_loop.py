"""Pruebas de transporte con un asyncio loop real y productor en otro thread."""
import asyncio
from threading import Event, Thread, get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend_nautilus.live.raw_l2_dispatch import create_layering_dispatcher
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.test_actor_planner_layering import _LAYERING_KEYS
from backend_nautilus.tests.test_pulling_actor import snapshot


@pytest.fixture
def setup_dispatch():
    loop = asyncio.new_event_loop()
    errors = []
    loop.set_exception_handler(lambda _loop, context: errors.append(context))
    registry = RegistryAdapter()
    for key in _LAYERING_KEYS:
        registry.set(key, 'previous')
    seen = []
    actor = SimpleNamespace(is_running=True, on_data=lambda data: seen.append((get_ident(), data)))
    node = SimpleNamespace(get_event_loop=Mock(return_value=loop), stop=Mock())
    log = Mock()
    def create(**kwargs):
        return create_layering_dispatcher(node, actor, registry, log, **kwargs)
    yield loop, registry, seen, actor, node, log, create, errors
    loop.close()


def flush(loop):
    loop.run_until_complete(asyncio.sleep(0))


def test_producer_never_writes_actor_and_owner_preserves_fifo_timestamp(setup_dispatch):
    loop, registry, seen, actor, node, log, create, errors = setup_dispatch
    dispatch = create()
    frames = [snapshot(1000), snapshot(1100)]
    accepted = []
    producer = Thread(target=lambda: accepted.extend(dispatch.submit(frame) for frame in frames))
    producer.start()
    producer.join(timeout=1)
    assert not producer.is_alive()
    assert accepted == [True, True]
    assert seen == []
    flush(loop)
    assert seen == [(get_ident(), frame) for frame in frames]
    assert [frame.ts_event for _, frame in seen] == [1_000_000_000, 1_100_000_000]
    node.get_event_loop.assert_called_once_with()
    node.stop.assert_not_called()
    assert errors == []


@pytest.mark.parametrize('capacity', [None, 2])
def test_overflow_disables_delivery_and_invalidates_on_owner_once(setup_dispatch, capacity):
    loop, registry, seen, actor, node, log, create, errors = setup_dispatch
    dispatch = create() if capacity is None else create(max_pending=capacity)
    limit = 32 if capacity is None else capacity
    for index in range(limit):
        assert dispatch.submit(snapshot(1000 + index)) is True
    assert dispatch.submit(snapshot(1200)) is False
    assert all(registry.get(key) == 'previous' for key in _LAYERING_KEYS)
    flush(loop)
    assert seen == []
    assert {key: registry.get(key) for key in _LAYERING_KEYS} == dict.fromkeys(_LAYERING_KEYS)
    assert dispatch.submit(snapshot(1300)) is False
    log.error.assert_called_once()
    node.stop.assert_not_called()
    assert errors == []


def test_close_suppresses_pending_and_future_callbacks(setup_dispatch):
    loop, registry, seen, actor, node, log, create, errors = setup_dispatch
    dispatch = create()
    assert dispatch.submit(snapshot(1000)) is True
    dispatch.close()
    assert dispatch.submit(snapshot(1100)) is False
    flush(loop)
    assert seen == []
    log.error.assert_not_called()
    assert errors == []


def test_stopped_actor_is_not_called_and_capture_input_is_unchanged(setup_dispatch):
    loop, registry, seen, actor, node, log, create, errors = setup_dispatch
    actor.is_running = False
    dispatch = create()
    frame = snapshot(1000)
    assert dispatch.submit(frame) is True
    flush(loop)
    assert seen == []
    assert frame.gap is False and frame.no_data is False
    actor.is_running = True
    assert dispatch.submit(frame) is True
    flush(loop)
    assert seen == [(get_ident(), frame)]
    assert errors == []


def test_callback_failure_latches_unknown_without_stopping_node(setup_dispatch):
    loop, registry, seen, actor, node, log, create, errors = setup_dispatch
    def broken(data):
        raise ValueError('broken callback')
    actor.on_data = broken
    dispatch = create()
    assert dispatch.submit(snapshot(1000)) is True
    flush(loop)
    assert {key: registry.get(key) for key in _LAYERING_KEYS} == dict.fromkeys(_LAYERING_KEYS)
    assert dispatch.submit(snapshot(1100)) is False
    log.error.assert_called_once()
    node.stop.assert_not_called()
    assert errors == []


def test_close_waits_for_inflight_callback(setup_dispatch):
    loop, registry, seen, actor, node, log, create, errors = setup_dispatch
    started, attempted, closed = Event(), Event(), Event()
    def callback(frame):
        started.set()
        assert attempted.wait(1)
        assert not closed.is_set()
        seen.append(frame)
    actor.on_data = callback
    dispatch = create()
    def close_on_thread():
        if started.wait(1):
            attempted.set()
            dispatch.close()
            closed.set()
    closer = Thread(target=close_on_thread, daemon=True)
    closer.start()
    assert dispatch.submit(snapshot(1000)) is True
    flush(loop)
    closer.join(timeout=1)
    assert not closer.is_alive() and closed.is_set()
    assert len(seen) == 1 and errors == []


def test_closed_loop_rejects_without_off_thread_actor_write(setup_dispatch):
    loop, registry, seen, actor, node, log, create, errors = setup_dispatch
    dispatch = create()
    loop.close()
    assert dispatch.submit(snapshot(1000)) is False
    assert seen == []


def test_missing_owning_loop_refuses_construction(setup_dispatch):
    setup_dispatch[4].get_event_loop.return_value = None
    with pytest.raises(ValueError, match='open owning loop'):
        setup_dispatch[6]()


@pytest.mark.parametrize('bad', [0, True])
def test_invalid_capacity_is_rejected(setup_dispatch, bad):
    with pytest.raises(ValueError, match='positive integer'):
        setup_dispatch[6](max_pending=bad)
