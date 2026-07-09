"""Tests for retry-loop logging in BinanceRESTClient (Fix G).

A bare ``httpx.RequestError("")`` formats to an empty string, which used to
produce a useless ``"Error de red en intento 1/3: . Reintentando"`` log. The
retry loop must always surface the exception class name.
"""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest

from backend.binance import rest_client as rest_client_mod
from backend.binance.rest_client import BinanceRESTClient, MAX_RETRIES


class _RaisingClient:
    """Stand-in for httpx.AsyncClient that always raises a bare RequestError."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.calls = 0

    async def request(self, *_args, **_kwargs):
        self.calls += 1
        raise self._exc


def test_bare_request_error_logs_exception_class(monkeypatch):
    # No network: patch the sleep between retries so the test is fast.
    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr("backend.binance.rest_client.asyncio.sleep", _no_sleep)

    # The module logger has propagate=False, so caplog (root-based) cannot see
    # it. Attach a capturing handler directly to the module logger instead.
    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Capture(level=logging.WARNING)
    rest_client_mod.logger.addHandler(handler)
    try:
        client = BinanceRESTClient(api_key="k", base_url="https://example.invalid")
        # Inject a fake client so no real HTTP is performed.
        client._client = _RaisingClient(httpx.RequestError(""))

        with pytest.raises(httpx.RequestError):
            asyncio.run(client._request("GET", "/fapi/v1/ping"))
    finally:
        rest_client_mod.logger.removeHandler(handler)

    net_warnings = [
        rec.getMessage()
        for rec in records
        if "Error de red" in rec.getMessage()
    ]
    # MAX_RETRIES - 1 network-error warnings (last attempt re-raises without log).
    assert len(net_warnings) == MAX_RETRIES - 1
    for msg in net_warnings:
        assert "RequestError" in msg, msg
        # The detail must never be empty ("intento 1/3: ." was the bug).
        assert "intento" in msg and ": ." not in msg


def _capture_module_logger():
    """Attach a capturing handler to the module logger (propagate=False)."""
    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Capture(level=logging.WARNING)
    rest_client_mod.logger.addHandler(handler)
    return records, handler


def test_network_error_retry_log_contains_request_path(monkeypatch):
    """F8 regression lock: the network-error retry warning must include the
    request path — otherwise the operator can't tell which endpoint is flapping."""

    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr("backend.binance.rest_client.asyncio.sleep", _no_sleep)

    records, handler = _capture_module_logger()
    try:
        client = BinanceRESTClient(api_key="k", base_url="https://example.invalid")
        client._client = _RaisingClient(httpx.RequestError("boom"))

        with pytest.raises(httpx.RequestError):
            asyncio.run(client._request("GET", "/fapi/v1/openInterest"))
    finally:
        rest_client_mod.logger.removeHandler(handler)

    net_warnings = [rec.getMessage() for rec in records if "Error de red" in rec.getMessage()]
    assert len(net_warnings) == MAX_RETRIES - 1
    for msg in net_warnings:
        assert "/fapi/v1/openInterest" in msg, msg


def test_network_error_retry_log_surfaces_cause(monkeypatch):
    """F8 regression lock: when the httpx.RequestError has a __cause__ (the
    real underlying OSError/ssl error httpx typically chains), the retry log
    must surface it — otherwise the detail collapses to an opaque 'RequestError()'."""

    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr("backend.binance.rest_client.asyncio.sleep", _no_sleep)

    try:
        raise httpx.RequestError("") from OSError("boom")
    except httpx.RequestError as exc:
        chained_exc = exc

    records, handler = _capture_module_logger()
    try:
        client = BinanceRESTClient(api_key="k", base_url="https://example.invalid")
        client._client = _RaisingClient(chained_exc)

        with pytest.raises(httpx.RequestError):
            asyncio.run(client._request("GET", "/fapi/v1/ping"))
    finally:
        rest_client_mod.logger.removeHandler(handler)

    net_warnings = [rec.getMessage() for rec in records if "Error de red" in rec.getMessage()]
    assert len(net_warnings) == MAX_RETRIES - 1
    for msg in net_warnings:
        assert "OSError" in msg and "boom" in msg, msg


class _StatusClient:
    """Stand-in for httpx.AsyncClient that always returns a 5xx response."""

    def __init__(self, status_code: int) -> None:
        self._status_code = status_code
        self.calls = 0

    async def request(self, method, path, **_kwargs):
        self.calls += 1
        request = httpx.Request(method, f"https://example.invalid{path}")
        return httpx.Response(self._status_code, request=request, headers={})


def test_5xx_retry_log_contains_status_code_and_path(monkeypatch):
    """F8 regression lock: the 5xx retry warning must include BOTH the HTTP
    status code and the request path."""

    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr("backend.binance.rest_client.asyncio.sleep", _no_sleep)

    records, handler = _capture_module_logger()
    try:
        client = BinanceRESTClient(api_key="k", base_url="https://example.invalid")
        client._client = _StatusClient(503)

        with pytest.raises(httpx.HTTPStatusError):
            asyncio.run(client._request("GET", "/fapi/v1/klines"))
    finally:
        rest_client_mod.logger.removeHandler(handler)

    warnings_5xx = [rec.getMessage() for rec in records if "Error 5xx" in rec.getMessage()]
    assert len(warnings_5xx) == MAX_RETRIES - 1
    for msg in warnings_5xx:
        assert "503" in msg, msg
        assert "/fapi/v1/klines" in msg, msg
