"""F4 — the [LOOP-LAG] warning must attribute blame, not censor alive tasks.

The old `Counter(names).most_common(5)` was a census of alive task names: with
every count at 1, ties resolved by insertion order and long-lived singletons
appeared in EVERY lag warning purely because they exist — which misdirected a
whole investigation at innocent components.
"""
from __future__ import annotations

import asyncio
import logging
import time

from backend.main import _loop_lag_monitor


def _blocking_marker_sleep() -> None:
    """Named marker so the sampled stack is recognizable."""
    time.sleep(0.9)


def test_lag_warning_samples_blocking_callback_and_drops_tie_ranking():
    async def scenario() -> None:
        monitor = asyncio.create_task(_loop_lag_monitor(), name="loop-lag-monitor")
        # Innocent long-lived singletons that the old census always blamed.
        innocents = [
            asyncio.create_task(asyncio.sleep(30), name=f"innocent-singleton-{i}")
            for i in range(5)
        ]
        try:
            await asyncio.sleep(0.5)  # let the monitor + sampler thread spin up
            _blocking_marker_sleep()  # block the loop >500ms
            await asyncio.sleep(0.3)  # let the monitor wake and log
        finally:
            monitor.cancel()
            for t in innocents:
                t.cancel()

    # The project logger does not propagate to root, so attach a handler
    # directly instead of relying on caplog.
    records: list[logging.LogRecord] = []

    class _Collector(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    target_logger = logging.getLogger("backend.main")
    handler = _Collector(level=logging.WARNING)
    target_logger.addHandler(handler)
    try:
        asyncio.run(scenario())
    finally:
        target_logger.removeHandler(handler)

    lag_records = [r.getMessage() for r in records if "[LOOP-LAG]" in r.getMessage()]
    assert lag_records, "a >500ms block must produce a [LOOP-LAG] warning"
    msg = " ".join(lag_records)

    # Real attribution: the sampled stack names the blocking callback.
    assert "_blocking_marker_sleep" in msg

    # No tie-broken census presented as a culprit ranking.
    assert "top5=" not in msg
    assert "NO es un ranking" in msg
    # Singletons (count == 1) must not be listed as accumulating.
    assert "innocent-singleton" not in msg
