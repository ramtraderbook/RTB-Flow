"""Opt-in, read-only Lab presenter for Data's private research inputs."""
from __future__ import annotations

import asyncio
import json
import math
import re
import time
from datetime import datetime, timezone
from threading import Lock
from typing import Any

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from backend.api.research_routes import DISCLAIMER, _assemble_live_scenarios, _safe_load_book
from backend.probability import book_store
from backend.probability.live_context import (
    classify_live_context, select_freshest_data_book, select_freshest_data_book_by_recency,
)
from backend.probability.live_market_inputs import LiveMarketInputs, _GENERAL_KEYS

_INPUT_PATH = "/api/data/v1/research/live-inputs"
_MAX_BODY_BYTES = 1024 * 1024
_REQUEST_DEADLINE_S = 3.0
_MAX_CAPTURE_AGE_MS = 30_000
_MAX_FUTURE_SKEW_MS = 5_000
_HEADERS = {"Cache-Control": "no-store"}


def _port(value: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,5}", value):
        raise ValueError("RTB_LAB_RESEARCH_DATA_PORT must be a decimal port")
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError("RTB_LAB_RESEARCH_DATA_PORT must be between 1 and 65535")
    return port


def _number(value: Any) -> bool:
    if value is None:
        return True
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _is_current(timestamp: int) -> bool:
    now = time.time() * 1000
    return now - _MAX_CAPTURE_AGE_MS <= timestamp <= now + _MAX_FUTURE_SKEW_MS


def _decode(body: bytes) -> tuple[LiveMarketInputs, int]:
    value = json.loads(body, object_pairs_hook=_object_pairs)
    if type(value) is not dict or set(value) != {
        "symbol", "is_stale", "captured_at_ms", "price", "general_values", "orderflow_values"
    }:
        raise ValueError("invalid research inputs")
    timestamp = value["captured_at_ms"]
    if type(timestamp) is not int or not _is_current(timestamp):
        raise ValueError("stale research inputs")
    if type(value["symbol"]) is not str or type(value["is_stale"]) is not bool or not _number(value["price"]):
        raise ValueError("invalid research inputs")
    value["symbol"].encode("utf-8")
    general = value["general_values"]
    if general is not None and (type(general) is not dict or not set(general) <= set(_GENERAL_KEYS)
                                or not all(_number(v) for v in general.values())):
        raise ValueError("invalid general values")
    orderflow = value["orderflow_values"]
    if orderflow is not None:
        if type(orderflow) is not dict or not set(orderflow) <= {"delta_history_5m"}:
            raise ValueError("invalid orderflow values")
        history = orderflow.get("delta_history_5m")
        if history is not None and (type(history) is not list or any(
            type(bar) is not dict or set(bar) != {"delta"} or not _number(bar["delta"])
            for bar in history
        )):
            raise ValueError("invalid delta history")
    return LiveMarketInputs(symbol=value["symbol"], is_stale=value["is_stale"], price=value["price"],
                            general_values=general, orderflow_values=orderflow), timestamp


async def _fetch(url: str, transport: httpx.AsyncBaseTransport | None) -> tuple[LiveMarketInputs, int]:
    # The outer deadline also bounds streaming and client cleanup, not just socket inactivity.
    async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                                 timeout=_REQUEST_DEADLINE_S) as client:
        async with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
            if response.status_code != 200 or response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ValueError("research inputs unavailable")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > _MAX_BODY_BYTES:
                    raise ValueError("research inputs too large")
                body.extend(chunk)
            return _decode(bytes(body))


def _filesystem_books(study_id: str):
    # No DB-backed index or Data presenter cache in Lab.
    books = []
    for book_id in book_store.list_books(study_id):
        book = _safe_load_book(study_id, book_id)
        if book is not None:
            books.append(book)
    return books


_SELECTION_CACHE: dict[str, tuple[tuple, Any]] = {}
_SELECTION_LOCK = Lock()


def _select_cached(study_id: str):
    # Include the resolved directory so independent working directories never share selections.
    directory = book_store.book_dir(study_id)
    with _SELECTION_LOCK:
        try:
            entries = []
            for path in directory.glob("*.json"):
                stat = path.stat()
                entries.append((path.name, stat.st_mtime_ns, stat.st_size))
            fingerprint = (str(directory.resolve()), tuple(sorted(entries)),
                           datetime.now(timezone.utc).date())
        except OSError:
            # A transient scan failure must not create a reusable empty selection.
            fingerprint = None
        cached = _SELECTION_CACHE.get(study_id)
        if fingerprint is not None and cached is not None and cached[0] == fingerprint:
            return cached[1]
        books = _filesystem_books(study_id)
        selector = select_freshest_data_book if study_id == "B" else select_freshest_data_book_by_recency
        selected = selector(books)
        if fingerprint is not None:
            _SELECTION_CACHE[study_id] = (fingerprint, selected)
        else:
            _SELECTION_CACHE.pop(study_id, None)
        return selected


def _select_filesystem_book():
    return _select_cached("B")


async def _select_other_filesystem_book(study_id: str):
    return await asyncio.to_thread(_select_cached, study_id)


def create_lab_research_context_router(port: str, *, transport: httpx.AsyncBaseTransport | None = None) -> APIRouter:
    url = f"http://127.0.0.1:{_port(port)}{_INPUT_PATH}"
    router = APIRouter()

    @router.get("/api/research/live/context")
    async def context() -> JSONResponse:
        try:
            inputs, captured_at_ms = await asyncio.wait_for(_fetch(url, transport), timeout=_REQUEST_DEADLINE_S)
            book = await asyncio.to_thread(_select_filesystem_book)
            if not _is_current(captured_at_ms):
                raise ValueError("stale research inputs")
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, TypeError, UnicodeError, RecursionError):
            return JSONResponse({"detail": "Research market inputs unavailable"}, status_code=503, headers=_HEADERS)
        result = classify_live_context(symbol=inputs.symbol, is_stale=inputs.is_stale, price=inputs.price,
                                       general_values=inputs.general_values, orderflow_values=inputs.orderflow_values,
                                       prior_day_book=book).to_dict()
        result["disclaimer"] = DISCLAIMER
        return JSONResponse(result, headers=_HEADERS)

    @router.get("/api/research/live/scenarios")
    async def scenarios() -> JSONResponse:
        try:
            inputs, captured_at_ms = await asyncio.wait_for(_fetch(url, transport), timeout=_REQUEST_DEADLINE_S)
            book = await asyncio.to_thread(_select_filesystem_book)
            context = classify_live_context(symbol=inputs.symbol, is_stale=inputs.is_stale, price=inputs.price,
                                            general_values=inputs.general_values,
                                            orderflow_values=inputs.orderflow_values, prior_day_book=book)
            result = await _assemble_live_scenarios(context, book, _select_other_filesystem_book)
            if not _is_current(captured_at_ms):
                raise ValueError("stale research inputs")
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, TypeError, UnicodeError, RecursionError):
            return JSONResponse({"detail": "Research market inputs unavailable"}, status_code=503, headers=_HEADERS)
        return JSONResponse(result, headers=_HEADERS)

    return router
