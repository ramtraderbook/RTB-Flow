"""Demand-driven, instance-local REST DOM snapshots (no feed-path work)."""
from __future__ import annotations

import asyncio
import math
import time

from fastapi import HTTPException

from backend.engine.dom import DOMProcessor
from backend.runtime_limits import DEPTH_FRESHNESS_MAX_AGE

# Match the existing 500ms visual cadence, not an exchange realtime guarantee.
REST_DOM_TTL_S = 0.5


def _fresh(timestamp: float) -> bool:
    age = time.time() - timestamp / 1000
    return math.isfinite(timestamp) and timestamp > 0 and 0 <= age <= DEPTH_FRESHNESS_MAX_AGE


def _check(dom: DOMProcessor) -> None:
    if (not dom.is_book_valid() or not _fresh(dom._last_depth_timestamp)
            or not math.isfinite(dom._current_price) or dom._current_price <= 0):
        raise HTTPException(503, "DOM unavailable, unsynchronized or stale")


def _observe_task(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()


def _liquidity(result: dict) -> dict:
    if not result.get("bids") or not result.get("asks"):
        raise HTTPException(503, "DOM liquidity unavailable")
    return result


class RESTDOMSnapshot:
    """One grouping task and one short-lived result per processor instance."""

    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.cached: dict | None = None
        self.captured_at = 0.0
        self.generation = -1

    async def get(self, dom: DOMProcessor) -> dict:
        _check(dom)
        if (self.cached is not None and self.generation == dom._book_generation
                and time.monotonic() - self.captured_at < REST_DOM_TTL_S
                and _fresh(self.cached["timestamp"])):
            return _liquidity(self.cached)
        if self.task is None:
            # No await between validity, timestamp and copying mutable inputs.
            raw = dom.capture_grouped_input()
            self.task = asyncio.create_task(self._build(dom, raw, time.monotonic()))
            # A disconnected caller must not cancel shared work or leave an
            # unobserved exception if all waiters disconnect.
            self.task.add_done_callback(_observe_task)
        result = await asyncio.shield(self.task)
        _check(dom)
        if self.generation != dom._book_generation or not _fresh(result["timestamp"]):
            raise HTTPException(503, "DOM changed synchronization or became stale")
        return result

    async def _build(self, dom: DOMProcessor, raw: dict, captured_at: float) -> dict:
        try:
            result = await asyncio.to_thread(DOMProcessor.group_levels, raw)
            result["timestamp"] = raw["timestamp"]
            _check(dom)
            if raw["generation"] != dom._book_generation or not _fresh(raw["timestamp"]):
                raise HTTPException(503, "DOM changed synchronization or became stale")
            self.cached = result
            self.generation = raw["generation"]
            self.captured_at = captured_at
            return _liquidity(result)
        finally:
            self.task = None


async def get_rest_dom(dom: DOMProcessor) -> dict:
    cache = getattr(dom, "_rest_dom_snapshot", None)
    if cache is None:
        cache = RESTDOMSnapshot()
        dom._rest_dom_snapshot = cache
    return await cache.get(dom)
