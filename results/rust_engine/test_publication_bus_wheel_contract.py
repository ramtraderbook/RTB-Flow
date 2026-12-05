"""Observed stock wheel MessageBus baseline, not a Rust publisher parity test."""
from importlib import metadata, machinery
from pathlib import Path
import sys

import pytest
import nautilus_trader.common.component as component
from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.identifiers import TraderId

TOPIC = "contract.publication"


@pytest.fixture
def bus():
    return MessageBus(trader_id=TraderId("CONTRACT-001"), clock=TestClock())


def test_wheel_provenance():
    assert metadata.version("nautilus_trader") == "1.231.0"
    extension = Path(component.__file__).resolve()
    assert any(str(extension).endswith(suffix) for suffix in machinery.EXTENSION_SUFFIXES)
    assert extension.is_relative_to(Path(sys.prefix).resolve())
    print(f"native extension: {extension}; distribution: {metadata.version('nautilus_trader')}")


def test_priority_and_callback_identity(bus):
    trace = []
    def first(message): trace.append(("first", message))
    def second(message): trace.append(("second", message))
    def high(message): trace.append(("high", message))
    bus.subscribe(TOPIC, first, priority=0)
    bus.subscribe(TOPIC, second, priority=0)
    bus.subscribe(TOPIC, high, priority=2)
    bus.publish(TOPIC, "one")
    bus.unsubscribe(TOPIC, first)
    bus.publish(TOPIC, "two")
    assert trace == [("high", "one"), ("first", "one"), ("second", "one"),
                     ("high", "two"), ("second", "two")]
    print("priority trace:", trace)


@pytest.mark.parametrize("action,expected", [
    ("subscribe", [("outer", "A"), ("inner", "A"), ("inner", "observer"),
                   ("inner", "B"), ("outer", "B"), ("next", "A"),
                   ("next", "observer"), ("next", "B")]),
    ("unsubscribe", [("outer", "A"), ("inner", "A"), ("inner", "B"),
                     ("outer", "observer"), ("outer", "B"), ("next", "A"),
                     ("next", "B")]),
])
def test_mutation_and_nested_publish(bus, action, expected):
    trace = []
    def observer(message): trace.append((message, "observer"))
    def b(message): trace.append((message, "B"))
    def a(message):
        trace.append((message, "A"))
        if message == "outer":
            if action == "subscribe":
                bus.subscribe(TOPIC, observer, priority=1)
            else:
                bus.unsubscribe(TOPIC, observer)
            bus.publish(TOPIC, "inner")
    if action == "unsubscribe":
        bus.subscribe(TOPIC, observer, priority=1)
    bus.subscribe(TOPIC, a, priority=2)
    bus.subscribe(TOPIC, b)
    bus.publish(TOPIC, "outer")
    bus.publish(TOPIC, "next")
    print(f"{action} trace:", trace)
    assert trace == expected
    # An outer dispatch rebuilt after mutation is not the observed contract.
    if action == "unsubscribe":
        assert ("outer", "observer") in trace
    else:
        assert ("outer", "observer") not in trace


def test_failure_prefix_exception_identity_and_recovery(bus):
    trace = []
    error = RuntimeError("callback failure")
    def first(message): trace.append((message, "first"))
    def failing(message):
        trace.append((message, "failing"))
        if message == "fault": raise error
    def later(message): trace.append((message, "later"))
    def listener(message): trace.append((message, "listener"))
    bus.subscribe(TOPIC, first, priority=3)
    bus.subscribe(TOPIC, failing, priority=2)
    bus.subscribe(TOPIC, later, priority=1)
    bus.subscribe(TOPIC, listener)
    with pytest.raises(RuntimeError) as caught:
        bus.publish(TOPIC, "fault")
    assert caught.value is error
    assert trace == [("fault", "first"), ("fault", "failing")]
    bus.publish(TOPIC, "next")
    print("failure/recovery trace:", trace)
    assert trace == [("fault", "first"), ("fault", "failing"),
                     ("next", "first"), ("next", "failing"),
                     ("next", "later"), ("next", "listener")]
