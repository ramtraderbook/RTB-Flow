"""Integration seam tests for the private mark-source export (Strict TDD).

Actual parser, WS worker, AppState and routes execute with all other project
imports replaced before import. No lifespan or real service constructor runs.
The fixture restores sys.modules and leaves original package objects untouched.

Run:
    python -m pytest --noconftest backend/tests/test_mark_source_integration.py -q
"""
from __future__ import annotations

import asyncio
import ast
import importlib.abc
import importlib.util
from contextlib import nullcontext
from pathlib import Path
from fastapi import APIRouter
import json
import sys
import types
from types import SimpleNamespace

import pytest
from starlette.requests import Request

MAINNET_URLS = [
    "wss://fstream.binance.com/market/stream?streams="
    "btcusdt@aggTrade/btcusdt@markPrice@1s/btcusdt@forceOrder",
    "wss://fstream.binance.com/public/stream?streams=btcusdt@depth@100ms",
]
SNAPSHOT_KEYS = {
    "configured_symbol",
    "configured_environment",
    "configured_market",
    "observed_symbol",
    "event_time_ms",
    "mark_price",
    "source_generation",
}


class _FakeService:
    """No IO, tasks or real service constructors."""
    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        if name == "span":
            return lambda *args, **kwargs: nullcontext()
        return lambda *args, **kwargs: None


@pytest.fixture(autouse=True)
def isolated_modules():
    """Execute real seams behind pre-import fakes and restore package state."""
    global market_routes, MarkSourceExporter, stream_parser, ws_manager_module, AppState
    root = Path(__file__).resolve().parents[2]
    actual = {
        "backend.api.mark_source": "backend/api/mark_source.py",
        "backend.binance.stream_parser": "backend/binance/stream_parser.py",
        "backend.binance.ws_manager": "backend/binance/ws_manager.py",
        "backend.api.routes": "backend/api/routes.py",
        "backend.main": "backend/main.py",
    }
    saved = {k: v for k, v in sys.modules.items()
             if k.split(".")[0] in {"backend", "backend_nautilus"}}
    # Original package objects and their attributes are never mutated/reloaded.
    made = {}

    def package(name):
        if name in made:
            return made[name]
        module = types.ModuleType(name)
        module.__path__ = []
        made[name] = module
        sys.modules[name] = module
        if "." in name:
            parent, _, child = name.rpartition(".")
            setattr(package(parent), child, module)
        return module

    class DenyProjectImports(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] in {"backend", "backend_nautilus"}:
                raise AssertionError(f"Unstubbed project import: {fullname}")
            return None

    guard = DenyProjectImports()
    try:
        for name in saved:
            del sys.modules[name]
        package("backend")
        package("backend_nautilus")
        # Only module-scope imports, not function/class bodies. Missing imports
        # fail closed via the finder; no project initializer ever executes.
        def imports(nodes):
            for node in nodes:
                if isinstance(node, ast.ImportFrom):
                    yield node
                elif isinstance(node, ast.Try):
                    yield from imports(node.body)
        for relative in actual.values():
            tree = ast.parse((root / relative).read_text(encoding="utf-8"))
            for node in imports(tree.body):
                if not node.module or not node.module.startswith(("backend.", "backend_nautilus.")):
                    continue
                module = package(node.module)
                if node.module in actual:
                    continue
                for alias in node.names:
                    value = APIRouter() if alias.name == "router" else _FakeService
                    if alias.name.isupper():
                        value = 256
                    setattr(module, alias.name, value)
        # Lab route composition is unrelated to the capture seams under test.
        package("backend.api.lab_routers").available_lab_routers = lambda: []
        cfg = package("backend.config")
        cfg._MARK_SOURCE_TEST_FAKE = True
        cfg.TIMEFRAMES = {"5m": 300}
        cfg.settings = SimpleNamespace(write_queue_maxsize=256, write_queue_stats_interval_s=60)
        log = package("backend.utils.logger")
        log.get_logger = lambda *args, **kwargs: _FakeService()
        log.configure_noisy_loggers = lambda *args, **kwargs: None
        socket_stub = types.ModuleType("websockets")
        def no_socket(*args, **kwargs):
            raise AssertionError("Test must explicitly provide a fake transport")
        socket_stub.connect = no_socket
        prior_websockets = sys.modules.get("websockets")
        sys.modules["websockets"] = socket_stub
        sys.meta_path.insert(0, guard)
        for name, relative in actual.items():
            spec = importlib.util.spec_from_file_location(name, root / relative)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            parent, _, child = name.rpartition(".")
            setattr(package(parent), child, module)
            spec.loader.exec_module(module)
        market_routes = sys.modules["backend.api.routes"]
        MarkSourceExporter = sys.modules["backend.api.mark_source"].MarkSourceExporter
        stream_parser = sys.modules["backend.binance.stream_parser"]
        ws_manager_module = sys.modules["backend.binance.ws_manager"]
        AppState = sys.modules["backend.main"].AppState
        globals()["BinanceWSManager"] = ws_manager_module.BinanceWSManager
        yield
    finally:
        if guard in sys.meta_path:
            sys.meta_path.remove(guard)
        for name in tuple(sys.modules):
            if name.split(".")[0] in {"backend", "backend_nautilus"}:
                del sys.modules[name]
        sys.modules.update(saved)
        if "prior_websockets" in locals():
            if prior_websockets is None:
                sys.modules.pop("websockets", None)
            else:
                sys.modules["websockets"] = prior_websockets
        assert all(sys.modules[name] is module for name, module in saved.items())


# TEST_DOUBLES

_EOF = object()


class _ControllableWS:
    """A fake socket whose incoming queue is driven by the test."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue = asyncio.Queue()

    def __aiter__(self) -> _ControllableWS:
        return self

    async def __anext__(self) -> str:
        item = await self._queue.get()
        if item is _EOF:
            raise StopAsyncIteration
        return item

    def push(self, message: str) -> None:
        self._queue.put_nowait(message)

    def close(self) -> None:
        self._queue.put_nowait(_EOF)


class _ClosingWS:
    """A fake socket that closes immediately (normal Stream end)."""

    def __aiter__(self) -> _ClosingWS:
        return self

    async def __anext__(self) -> str:
        raise StopAsyncIteration


class _FakeConnect:
    def __init__(self, ws: object) -> None:
        self._ws = ws

    async def __aenter__(self) -> object:
        return self._ws

    async def __aexit__(self, *exc: object) -> bool:
        return False


def _mark_message(
    *,
    price: str = "50000.5",
    symbol: str = "BTCUSDT",
    event_time: int = 1_700_000_000_000,
) -> str:
    return json.dumps(
        {
            "stream": "btcusdt@markPrice@1s",
            "data": {
                "p": price,
                "r": "0.0001",
                "T": event_time + 1_000,
                "E": event_time,
                "s": symbol,
            },
        }
    )


def _mark_event_data(
    *,
    generation: int,
    symbol: str = "BTCUSDT",
    event_time_ms: int = 1_700_000_000_000,
    mark_price: float = 50_000.0,
) -> dict:
    return {
        "mark_price": mark_price,
        "funding_rate": 0.0001,
        "next_funding_time": event_time_ms + 1_000,
        "timestamp": event_time_ms,
        "raw_symbol": symbol,
        "raw_event_time_ms": event_time_ms,
        "source_generation": generation,
    }


def _configured_exporter() -> MarkSourceExporter:
    exporter = MarkSourceExporter()
    exporter.configure(MAINNET_URLS)
    return exporter


async def _wait_until(predicate, *, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.005)


def _make_request(host: str | None) -> Request:
    headers = [
        (b"x-forwarded-for", b"127.0.0.1"),
        (b"x-real-ip", b"127.0.0.1"),
        (b"forwarded", b"for=127.0.0.1"),
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/internal/mark-source",
        "raw_path": b"/api/internal/mark-source",
        "root_path": "",
        "query_string": b"",
        "headers": headers,
        "client": None if host is None else (host, 51234),
        "server": ("testserver", 80),
    }
    return Request(scope)


# ── Isolation evidence ─────────────────────────────────────────────────


class TestImportIsolation:
    def test_target_modules_were_imported_fresh_with_fake_config(self) -> None:
        import backend.config as cfg

        assert getattr(cfg, "_MARK_SOURCE_TEST_FAKE", False) is True


# ── Parser seam ────────────────────────────────────────────────────────


class TestParserRawMetadata:
    def test_legacy_conversions_preserved_and_raw_metadata_added(self) -> None:
        parsed = stream_parser.parse_mark_price(
            {"p": "50000.5", "r": "0.0001", "T": 1_700_000_001_000, "E": 1_700_000_000_000, "s": "BTCUSDT"}
        )
        assert parsed["mark_price"] == 50_000.5
        assert parsed["funding_rate"] == 0.0001
        assert parsed["next_funding_time"] == 1_700_000_001_000
        assert parsed["timestamp"] == 1_700_000_000_000
        assert parsed["raw_symbol"] == "BTCUSDT"
        assert parsed["raw_event_time_ms"] == 1_700_000_000_000

    def test_raw_symbol_is_not_coerced(self) -> None:
        parsed = stream_parser.parse_mark_price(
            {"p": "1", "r": "0", "T": 1, "E": 2, "s": 12345}
        )
        assert parsed["raw_symbol"] == 12345

    def test_raw_event_time_is_not_coerced_into_identity(self) -> None:
        parsed = stream_parser.parse_mark_price(
            {"p": "1", "r": "0", "T": 1, "E": "1700000000000", "s": "BTCUSDT"}
        )
        assert parsed["timestamp"] == 1_700_000_000_000  # legacy coercion kept
        assert parsed["raw_event_time_ms"] == "1700000000000"  # raw, uncoerced


# ── WS manager seam: generation capture + disconnect hook ──────────────


class TestWsManagerGeneration:
    def test_reader_stamps_connection_generation_and_survives_late_reader(self, monkeypatch) -> None:
        async def run() -> None:
            seen: list[int] = []

            async def on_mark(data: dict) -> None:
                seen.append(data["source_generation"])

            manager = BinanceWSManager(
                "wss://example.test/stream", on_mark_price=on_mark, queue_maxsize=8
            )
            manager._running = True
            manager._ensure_workers()

            first = _ControllableWS()
            second = _ControllableWS()
            connections = [first, second]
            monkeypatch.setattr(
                ws_manager_module.websockets,
                "connect",
                lambda *a, **k: _FakeConnect(connections.pop(0)),
            )
            try:
                task1 = asyncio.create_task(manager._connect_and_listen("wss://one.test/stream"))
                await asyncio.sleep(0.02)
                first.push(_mark_message())
                await _wait_until(lambda: len(seen) >= 1)
                first.push(_mark_message(event_time=1_700_000_000_001))
                await _wait_until(lambda: len(seen) >= 2)
                assert seen[0] == seen[1]
                assert isinstance(seen[0], int) and seen[0] > 0

                task2 = asyncio.create_task(manager._connect_and_listen("wss://two.test/stream"))
                await asyncio.sleep(0.02)
                second.push(_mark_message())
                await _wait_until(lambda: len(seen) >= 3)
                assert seen[2] > seen[0]

                # A late message on the FIRST (older) reader must keep the
                # generation it captured at connect — never the current global.
                first.push(_mark_message(event_time=1_700_000_000_002))
                await _wait_until(lambda: len(seen) >= 4)
                assert seen[3] == seen[0]

                first.close()
                second.close()
                await asyncio.gather(task1, task2, return_exceptions=True)
            finally:
                manager._running = False
                await manager._stop_workers()

        asyncio.run(run())

    def test_disconnect_hook_receives_ending_generation(self, monkeypatch) -> None:
        async def run() -> None:
            hooks: list[int] = []
            seen: list[int] = []

            async def on_mark(data: dict) -> None:
                seen.append(data["source_generation"])

            manager = BinanceWSManager(
                "wss://example.test/stream",
                on_mark_price=on_mark,
                on_disconnect=hooks.append,
                queue_maxsize=8,
            )
            manager._running = True
            manager._ensure_workers()
            ws = _ControllableWS()
            monkeypatch.setattr(
                ws_manager_module.websockets, "connect", lambda *a, **k: _FakeConnect(ws)
            )
            try:
                task = asyncio.create_task(manager._connect_and_listen("wss://one.test/stream"))
                await asyncio.sleep(0.02)
                ws.push(_mark_message())
                await _wait_until(lambda: len(seen) >= 1)
                ws.close()
                await asyncio.gather(task, return_exceptions=True)
                assert hooks == [seen[0]]
            finally:
                manager._running = False
                await manager._stop_workers()

        asyncio.run(run())

    def test_normal_error_path_calls_disconnect_hook(self, monkeypatch) -> None:
        async def run() -> None:
            hooks: list[int] = []
            manager = BinanceWSManager(
                "wss://example.test/stream", on_disconnect=hooks.append, queue_maxsize=8
            )
            manager._running = True
            manager._ensure_workers()

            def boom(*a, **k):
                raise RuntimeError("connect boom")

            monkeypatch.setattr(ws_manager_module.websockets, "connect", boom)
            try:
                with pytest.raises(RuntimeError):
                    await manager._connect_and_listen("wss://one.test/stream")
                assert len(hooks) == 1
            finally:
                manager._running = False
                await manager._stop_workers()

        asyncio.run(run())

    def test_stop_invalidates_through_disconnect_hook(self, monkeypatch) -> None:
        async def run() -> None:
            hooks: list[int] = []
            manager = BinanceWSManager(
                "wss://example.test/stream", on_disconnect=hooks.append, queue_maxsize=8
            )
            ws = _ControllableWS()
            monkeypatch.setattr(
                ws_manager_module.websockets, "connect", lambda *a, **k: _FakeConnect(ws)
            )
            manager.start()
            await asyncio.sleep(0.05)
            await manager.stop()
            assert len(hooks) >= 1

        asyncio.run(run())

    def test_hook_failure_does_not_break_the_connection(self, monkeypatch) -> None:
        async def run() -> None:
            def boom(_generation: int) -> None:
                raise RuntimeError("hook boom")

            manager = BinanceWSManager(
                "wss://example.test/stream", on_disconnect=boom, queue_maxsize=8
            )
            manager._running = True
            manager._ensure_workers()
            monkeypatch.setattr(
                ws_manager_module.websockets,
                "connect",
                lambda *a, **k: _FakeConnect(_ClosingWS()),
            )
            try:
                await manager._connect_and_listen("wss://one.test/stream")  # must not raise
            finally:
                manager._running = False
                await manager._stop_workers()

        asyncio.run(run())

    def test_group_failure_invalidates_exporter(self, monkeypatch) -> None:
        async def run() -> None:
            exporter = _configured_exporter()
            manager = BinanceWSManager(
                ["wss://a.test/market/stream", "wss://b.test/public/stream"],
                on_disconnect=exporter.on_transport_disconnect,
                next_generation=exporter.begin_connection,
                queue_maxsize=8,
            )
            manager._running = True
            manager._ensure_workers()
            open_ws = _ControllableWS()
            closing_ws = _ClosingWS()
            connections = [open_ws, closing_ws]
            monkeypatch.setattr(
                ws_manager_module.websockets,
                "connect",
                lambda *a, **k: _FakeConnect(connections.pop(0)),
            )
            try:
                await asyncio.wait_for(manager._connect_all_and_listen(), timeout=2.0)
                snapshot, reason = exporter.snapshot()
                assert snapshot is None
                assert reason == "source_disconnected"
            finally:
                manager._running = False
                await manager._stop_workers()

        asyncio.run(run())


# ── AppState handler seam ──────────────────────────────────────────────


class TestAppStateMarkHandler:
    def _state(self) -> AppState:
        state = AppState()
        state.mark_source = _configured_exporter()
        return state

    def test_valid_mark_event_exports_and_updates_legacy_fields(self) -> None:
        state = self._state()
        generation = state.mark_source.begin_connection()
        event = {"type": "mark_price", "data": _mark_event_data(generation=generation)}
        asyncio.run(state._handle_critical_event(event))

        assert state.last_mark_price == 50_000.0
        assert state.funding_rate == 0.0001
        assert state.next_funding_time == 1_700_000_001_000
        assert state.price_timestamp == 1_700_000_000_000
        snapshot, reason = state.mark_source.snapshot()
        assert reason is None
        assert snapshot is not None
        assert snapshot["observed_symbol"] == "BTCUSDT"
        assert snapshot["source_generation"] == generation

    def test_private_ui_price_payload_is_unchanged(self) -> None:
        state = self._state()
        generation = state.mark_source.begin_connection()
        calls: list[tuple[str, dict | None]] = []
        state.enqueue_ui_update = lambda message_type, payload=None: calls.append(
            (message_type, payload)
        )
        asyncio.run(
            state._handle_critical_event(
                {"type": "mark_price", "data": _mark_event_data(generation=generation)}
            )
        )
        price_payloads = [payload for kind, payload in calls if kind == "price"]
        assert len(price_payloads) == 1
        assert set(price_payloads[0].keys()) == {
            "price",
            "mark_price",
            "funding_rate",
            "next_funding_time",
            "ts",
        }

    def test_export_callback_failure_does_not_break_legacy_pipeline(self) -> None:
        state = self._state()
        generation = state.mark_source.begin_connection()

        def boom(**_kwargs):
            raise RuntimeError("observe boom")

        state.mark_source.observe = boom
        asyncio.run(
            state._handle_critical_event(
                {"type": "mark_price", "data": _mark_event_data(generation=generation)}
            )
        )
        assert state.last_mark_price == 50_000.0

    def test_malformed_source_metadata_clears_export_without_legacy_break(self) -> None:
        state = self._state()
        generation = state.mark_source.begin_connection()
        asyncio.run(
            state._handle_critical_event(
                {"type": "mark_price", "data": _mark_event_data(generation=generation)}
            )
        )
        assert state.mark_source.snapshot()[0] is not None

        asyncio.run(
            state._handle_critical_event(
                {
                    "type": "mark_price",
                    "data": _mark_event_data(generation=generation, symbol="ETHUSDT"),
                }
            )
        )
        assert state.last_mark_price == 50_000.0
        snapshot, reason = state.mark_source.snapshot()
        assert snapshot is None
        assert reason == "symbol_mismatch"

    def test_queued_old_epoch_does_not_repopulate_after_reconfigure(self) -> None:
        async def run() -> None:
            state = AppState()
            exporter = _configured_exporter()
            state.mark_source = exporter
            old_generation = exporter.begin_connection()
            state.enqueue_critical_event(
                "mark_price", _mark_event_data(generation=old_generation)
            )
            # Reconfigure BEFORE the critical FIFO drains the queued event.
            exporter.configure(MAINNET_URLS)
            worker = asyncio.create_task(state._critical_event_worker())
            try:
                await _wait_until(lambda: state._critical_event_queue.qsize() == 0)
                await asyncio.sleep(0.02)
                snapshot, _ = exporter.snapshot()
                assert snapshot is None
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

        asyncio.run(run())


# ── Route seam ─────────────────────────────────────────────────────────


class TestMarkSourceRoute:
    @pytest.mark.parametrize("host", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
    def test_loopback_returns_exact_schema_and_no_store(self, monkeypatch, host) -> None:
        exporter = _configured_exporter()
        generation = exporter.begin_connection()
        exporter.observe(
            symbol="BTCUSDT",
            event_time_ms=1_700_000_000_000,
            mark_price=50_000.0,
            generation=generation,
        )
        monkeypatch.setattr(
            market_routes, "_app_state", SimpleNamespace(mark_source=exporter)
        )
        response = asyncio.run(market_routes.get_mark_source(_make_request(host)))
        assert response.status_code == 200
        assert response.headers.get("cache-control") == "no-store"
        body = json.loads(response.body)
        assert set(body.keys()) == SNAPSHOT_KEYS
        raw = response.body.decode().lower()
        assert "wss://" not in raw
        assert "token" not in raw
        assert "secret" not in raw
        assert "api_key" not in raw

    @pytest.mark.parametrize("host", [None, "testclient", "192.168.1.10", "8.8.8.8"])
    def test_non_loopback_or_missing_client_denied_404(self, monkeypatch, host) -> None:
        exporter = _configured_exporter()
        monkeypatch.setattr(
            market_routes, "_app_state", SimpleNamespace(mark_source=exporter)
        )
        response = asyncio.run(market_routes.get_mark_source(_make_request(host)))
        assert response.status_code == 404
        assert response.headers.get("cache-control") == "no-store"

    def test_forwarded_headers_never_grant_access(self, monkeypatch) -> None:
        exporter = _configured_exporter()
        monkeypatch.setattr(
            market_routes, "_app_state", SimpleNamespace(mark_source=exporter)
        )
        # client is LAN; forwarded headers claim loopback — still denied.
        response = asyncio.run(market_routes.get_mark_source(_make_request("192.168.1.10")))
        assert response.status_code == 404

    def test_forwarded_headers_never_deny_a_loopback_peer(self, monkeypatch) -> None:
        exporter = _configured_exporter()
        generation = exporter.begin_connection()
        exporter.observe(
            symbol="BTCUSDT",
            event_time_ms=1_700_000_000_000,
            mark_price=50_000.0,
            generation=generation,
        )
        monkeypatch.setattr(
            market_routes, "_app_state", SimpleNamespace(mark_source=exporter)
        )
        response = asyncio.run(market_routes.get_mark_source(_make_request("127.0.0.1")))
        assert response.status_code == 200

    def test_unavailable_reasons_are_bounded_and_no_store(self, monkeypatch) -> None:
        monkeypatch.setattr(market_routes, "_app_state", None)
        response = asyncio.run(market_routes.get_mark_source(_make_request("127.0.0.1")))
        assert response.status_code == 503
        assert response.headers.get("cache-control") == "no-store"
        assert json.loads(response.body)["reason"] == "app_not_initialized"

        monkeypatch.setattr(
            market_routes,
            "_app_state",
            SimpleNamespace(mark_source=MarkSourceExporter()),
        )
        response = asyncio.run(market_routes.get_mark_source(_make_request("127.0.0.1")))
        assert response.status_code == 503
        assert response.headers.get("cache-control") == "no-store"
        assert json.loads(response.body)["reason"] == "not_configured"

        exporter = _configured_exporter()
        monkeypatch.setattr(
            market_routes, "_app_state", SimpleNamespace(mark_source=exporter)
        )
        response = asyncio.run(market_routes.get_mark_source(_make_request("127.0.0.1")))
        assert response.status_code == 503
        assert json.loads(response.body)["reason"] == "no_mark_event_yet"

    def test_disconnected_source_returns_source_disconnected(self, monkeypatch) -> None:
        exporter = _configured_exporter()
        generation = exporter.begin_connection()
        exporter.on_transport_disconnect(generation)
        monkeypatch.setattr(
            market_routes, "_app_state", SimpleNamespace(mark_source=exporter)
        )
        response = asyncio.run(market_routes.get_mark_source(_make_request("127.0.0.1")))
        assert response.status_code == 503
        assert response.headers.get("cache-control") == "no-store"
        assert json.loads(response.body)["reason"] == "source_disconnected"


# ── Existing contract must not drift ───────────────────────────────────


class TestExistingPriceContract:
    def test_price_route_keeps_exact_five_keys(self, monkeypatch) -> None:
        monkeypatch.setattr(
            market_routes,
            "_app_state",
            SimpleNamespace(
                last_price=50_123.5,
                last_mark_price=50_120.0,
                funding_rate=0.0001,
                next_funding_time=1_700_000_000_000,
                price_timestamp=1_699_999_999_000,
            ),
        )
        result = asyncio.run(market_routes.get_price())
        assert set(result.keys()) == {
            "price",
            "mark_price",
            "funding_rate",
            "next_funding_time",
            "timestamp",
        }
        assert result["price"] == 50_123.5
        assert result["mark_price"] == 50_120.0


class TestInvalidationFIFO:
    @pytest.mark.parametrize("invalid_mode", ["bad-time", "missing-time", "old-generation"])
    def test_out_of_band_invalidation_fences_only_older_pending_exports(self, monkeypatch, invalid_mode):
        from fastapi import FastAPI
        import httpx

        async def run():
            state = AppState()
            state.mark_source.configure(MAINNET_URLS)
            main = sys.modules["backend.main"]
            monkeypatch.setattr(main, "state", state)
            monkeypatch.setattr(market_routes, "_app_state", state)
            ws = _ControllableWS()
            monkeypatch.setattr(ws_manager_module.websockets, "connect", lambda *a, **k: _FakeConnect(ws))
            manager = BinanceWSManager(MAINNET_URLS[0], on_mark_price=main._on_mark_price,
                next_generation=state.mark_source.begin_connection,
                on_mark_invalid=state.invalidate_mark_source,
                on_disconnect=state.mark_source.on_transport_disconnect)
            state.ws_manager = manager
            app = FastAPI()
            app.add_api_route("/api/internal/mark-source", market_routes.get_mark_source)
            manager.start()
            critical = None
            try:
                await _wait_until(lambda: manager.is_connected)
                transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 45001))
                async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                    ws.push(_mark_message())
                    await _wait_until(lambda: manager.get_stats()["totals"]["processed"] == 1)
                    if invalid_mode == "old-generation":
                        state.invalidate_mark_source(0)
                    else:
                        bad = json.loads(_mark_message())
                        if invalid_mode == "missing-time":
                            del bad["data"]["E"]
                        else:
                            bad["data"]["E"] = "bad"
                        ws.push(json.dumps(bad))
                        await _wait_until(lambda: manager.get_stats()["totals"]["parse_errors"] == 1)
                    before = await client.get("/api/internal/mark-source")
                    reason = "no_mark_event_yet" if invalid_mode == "old-generation" else "invalid_event"
                    assert before.status_code == 503 and before.json() == {"reason": reason}
                    counts = manager.get_stats()["totals"].copy()
                    critical = asyncio.create_task(state._critical_event_worker())
                    await state._critical_event_queue.join()
                    after = await client.get("/api/internal/mark-source")
                    assert manager.get_stats()["totals"] == counts
                    assert state.last_mark_price == 50000.5  # Legacy processing must not be fenced.
                    if invalid_mode == "old-generation":
                        assert after.status_code == 200
                        assert after.json()["event_time_ms"] == 1_700_000_000_000
                    else:
                        assert after.status_code == 503 and after.json() == {"reason": "invalid_event"}
                    ws.push(_mark_message(event_time=1_700_000_000_002))
                    await _wait_until(lambda: manager.get_stats()["totals"]["processed"] == 2)
                    await state._critical_event_queue.join()
                    recovered = await client.get("/api/internal/mark-source")
                    assert recovered.status_code == 200
                    assert recovered.json() == {
                        "configured_symbol": "BTCUSDT", "configured_environment": "mainnet",
                        "configured_market": "binance-usdm-futures", "observed_symbol": "BTCUSDT",
                        "event_time_ms": 1_700_000_000_002, "mark_price": 50000.5, "source_generation": 1,
                    }
                    assert all(r.headers["cache-control"] == "no-store" for r in (before, after, recovered))
            finally:
                if critical:
                    critical.cancel()
                    await asyncio.gather(critical, return_exceptions=True)
                await manager.stop()
        asyncio.run(asyncio.wait_for(run(), timeout=5))


class TestRecoveryFailures:
    def test_observation_exception_hides_previously_successful_route(self, monkeypatch):
        state = AppState()
        state.mark_source.configure(MAINNET_URLS)
        generation = state.mark_source.begin_connection()
        event = {"type": "mark_price", "data": _mark_event_data(generation=generation)}
        asyncio.run(state._handle_critical_event(event))
        monkeypatch.setattr(market_routes, "_app_state", state)
        assert asyncio.run(market_routes.get_mark_source(_make_request("127.0.0.1"))).status_code == 200
        def boom(**kwargs):
            raise RuntimeError("observe failed")
        state.mark_source.observe = boom
        asyncio.run(state._handle_critical_event(event))
        response = asyncio.run(market_routes.get_mark_source(_make_request("127.0.0.1")))
        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store"
        assert state.last_mark_price == 50000

    def test_route_snapshot_exception_is_bounded(self, monkeypatch):
        def boom():
            raise RuntimeError("private details")
        monkeypatch.setattr(market_routes, "_app_state", SimpleNamespace(mark_source=SimpleNamespace(snapshot=boom)))
        response = asyncio.run(market_routes.get_mark_source(_make_request("127.0.0.1")))
        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store"
        assert "private details" not in response.body.decode()

    @pytest.mark.parametrize("bad_field,bad_value", [
        ("p", "bad"), ("p", 10 ** 1000), ("p", True), ("p", "1" * 400),
        ("r", "bad"), ("T", "bad"), ("E", "bad"), ("E", 2 ** 53),
    ], ids=["price", "overflow", "bool", "long", "funding", "funding-time", "time", "unsafe-time"])
    def test_bad_raw_mark_through_real_worker_clears_export(self, monkeypatch, bad_field, bad_value):
        async def run():
            state = AppState()
            state.mark_source.configure(MAINNET_URLS)
            generation = state.mark_source.begin_connection()
            async def on_mark(data):
                await state._handle_critical_event({"type": "mark_price", "data": data})
            manager = BinanceWSManager(MAINNET_URLS, on_mark_price=on_mark)
            # Callback is additive; assigning it avoids a constructor-only RED.
            manager._on_mark_invalid = lambda generation, event_time: state.mark_source.invalidate_event(generation, event_time)
            manager._running = True
            manager._ensure_workers()
            monkeypatch.setattr(market_routes, "_app_state", state)
            try:
                good = json.loads(_mark_message())["data"]
                manager._enqueue("markPrice", good, generation)
                await manager._queues["markPrice"].join()
                assert state.mark_source.snapshot()[0] is not None
                previous_price = state.last_mark_price
                bad = dict(good, E=good["E"] + 1)
                bad[bad_field] = bad_value
                manager._enqueue("markPrice", bad, generation)
                await manager._queues["markPrice"].join()
                response = await market_routes.get_mark_source(_make_request("127.0.0.1"))
                assert response.status_code == 503
                assert response.headers["cache-control"] == "no-store"
                if bad_field in {"r", "T"} or bad_value == "bad" or bad_field == "p" and isinstance(bad_value, int) and not isinstance(bad_value, bool):
                    assert state.last_mark_price == previous_price
            finally:
                manager._running = False
                await manager._stop_workers()
        asyncio.run(run())

    def test_failed_disconnect_hook_cannot_leave_success_visible(self, monkeypatch):
        async def run():
            state = AppState()
            state.mark_source.configure(MAINNET_URLS)
            def boom(generation):
                raise RuntimeError("hook failed")
            async def on_mark(data):
                await state._handle_critical_event({"type": "mark_price", "data": data})
            manager = BinanceWSManager(MAINNET_URLS[0], on_mark_price=on_mark,
                on_disconnect=boom, next_generation=state.mark_source.begin_connection)
            state.ws_manager = manager
            monkeypatch.setattr(market_routes, "_app_state", state)
            ws = _ControllableWS()
            monkeypatch.setattr(ws_manager_module.websockets, "connect", lambda *a, **k: _FakeConnect(ws))
            manager._running = True
            manager._ensure_workers()
            task = asyncio.create_task(manager._connect_and_listen())
            try:
                await asyncio.sleep(0)
                ws.push(_mark_message())
                await _wait_until(lambda: state.mark_source.snapshot()[0] is not None)
                assert (await market_routes.get_mark_source(_make_request("127.0.0.1"))).status_code == 200
                ws.close()
                await task
                response = await market_routes.get_mark_source(_make_request("127.0.0.1"))
                assert response.status_code == 503
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                manager._running = False
                await manager._stop_workers()
        asyncio.run(run())


    def test_group_epoch_reconnect_and_delayed_critical_queue(self, monkeypatch):
        async def run():
            state = AppState()
            state.mark_source.configure(MAINNET_URLS)
            async def on_mark(data):
                state.enqueue_critical_event("mark_price", data)
            manager = BinanceWSManager(MAINNET_URLS, on_mark_price=on_mark,
                on_disconnect=state.mark_source.on_transport_disconnect,
                next_generation=state.mark_source.begin_connection)
            state.ws_manager = manager
            monkeypatch.setattr(market_routes, "_app_state", state)
            readers = [_ControllableWS() for _ in range(4)]
            pending = list(readers)
            monkeypatch.setattr(ws_manager_module.websockets, "connect", lambda *a, **k: _FakeConnect(pending.pop(0)))
            manager._running = True
            manager._ensure_workers()
            first = asyncio.create_task(manager._connect_all_and_listen())
            critical = None
            second = None
            try:
                await _wait_until(lambda: len(pending) == 2)
                readers[0].push(_mark_message())
                await _wait_until(lambda: state._critical_event_queue.qsize() == 1)
                queued = state._critical_event_queue._queue[0]
                old = queued["data"]["source_generation"]
                assert old == state.mark_source._counter  # one epoch for BOTH sockets
                critical = asyncio.create_task(state._critical_event_worker())
                await state._critical_event_queue.join()
                assert (await market_routes.get_mark_source(_make_request("127.0.0.1"))).status_code == 200
                critical.cancel()
                await asyncio.gather(critical, return_exceptions=True)
                readers[0].push(_mark_message(event_time=1_700_000_000_001))
                await _wait_until(lambda: state._critical_event_queue.qsize() == 1)
                readers[1].close()  # sibling closure invalidates a VALID snapshot
                await first
                assert (await market_routes.get_mark_source(_make_request("127.0.0.1"))).status_code == 503
                second = asyncio.create_task(manager._connect_all_and_listen())
                await _wait_until(lambda: not pending)
                assert state.mark_source._counter > old
                critical = asyncio.create_task(state._critical_event_worker())
                await state._critical_event_queue.join()
                assert state.mark_source.snapshot()[0] is None
                readers[2].push(_mark_message(event_time=1_700_000_000_002))
                await _wait_until(lambda: state.mark_source.snapshot()[0] is not None)
                assert (await market_routes.get_mark_source(_make_request("127.0.0.1"))).status_code == 200
                await manager.stop()
                assert (await market_routes.get_mark_source(_make_request("127.0.0.1"))).status_code == 503
            finally:
                for task in (first, second, critical):
                    if task is not None:
                        task.cancel()
                await asyncio.gather(*(task for task in (first, second, critical) if task is not None), return_exceptions=True)
                manager._running = False
                await manager._stop_workers()
        asyncio.run(run())


    def test_loopback_guard_precedes_any_state_access(self, monkeypatch):
        class Inaccessible:
            def __bool__(self):
                raise AssertionError("State must not be inspected")
            def __getattribute__(self, name):
                raise AssertionError("State must not be inspected")
        monkeypatch.setattr(market_routes, "_app_state", Inaccessible())
        response = asyncio.run(market_routes.get_mark_source(_make_request("192.168.1.2")))
        assert response.status_code == 404
        assert response.headers["cache-control"] == "no-store"

    def test_invalidation_hook_failure_is_also_latched_closed(self, monkeypatch):
        state = AppState()
        state.mark_source.configure(MAINNET_URLS)
        generation = state.mark_source.begin_connection()
        asyncio.run(state._handle_critical_event({"type": "mark_price", "data": _mark_event_data(generation=generation)}))
        assert state.mark_source.snapshot()[0] is not None
        def boom(*args):
            raise RuntimeError("invalidation failed")
        state.mark_source.invalidate_event = boom
        state.invalidate_mark_source(generation)
        monkeypatch.setattr(market_routes, "_app_state", state)
        response = asyncio.run(market_routes.get_mark_source(_make_request("127.0.0.1")))
        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store"

    def test_real_ws_queue_cannot_repopulate_after_reconfigure(self, monkeypatch):
        async def run():
            state = AppState()
            state.mark_source.configure(MAINNET_URLS)
            old = state.mark_source.begin_connection()
            async def on_mark(data):
                state.enqueue_critical_event("mark_price", data)
            manager = BinanceWSManager(MAINNET_URLS, on_mark_price=on_mark)
            manager._running = True
            manager._ensure_workers()
            critical = None
            try:
                manager._dispatch_raw_message(_mark_message(), old)
                await manager._queues["markPrice"].join()
                assert state._critical_event_queue.qsize() == 1
                state.mark_source.configure(MAINNET_URLS)
                fresh = state.mark_source.begin_connection()
                assert fresh > old
                critical = asyncio.create_task(state._critical_event_worker())
                await state._critical_event_queue.join()
                assert state.mark_source.snapshot()[0] is None
                manager._dispatch_raw_message(_mark_message(), fresh)
                await manager._queues["markPrice"].join()
                await state._critical_event_queue.join()
                assert state.mark_source.snapshot()[0]["source_generation"] == fresh
            finally:
                if critical is not None:
                    critical.cancel()
                    await asyncio.gather(critical, return_exceptions=True)
                manager._running = False
                await manager._stop_workers()
        asyncio.run(run())


@pytest.mark.parametrize("cancel", [False, True])
def test_identity_stop_preserves_capture_shutdown(cancel, monkeypatch):
    """Retirar la identidad no consume pendientes ante fallo/cancelación SQLite."""
    import sqlite3

    cfg = sys.modules["backend.config"]
    for name, value in dict(
        AGGRESSIVE_THRESHOLD_LARGE=0.01,
        AGGRESSIVE_THRESHOLD_WHALE=0.1,
        MAX_AGGRESSIVE_ORDERS=500,
    ).items():
        monkeypatch.setattr(cfg, name, value, raising=False)
    path = Path(__file__).resolve().parents[1] / "engine/aggressive_orders.py"
    spec = importlib.util.spec_from_file_location("_capture_probe", path)
    tracker_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tracker_module)

    async def run():
        state = AppState()
        tracker = tracker_module.AggressiveOrderTracker(pending_limit=1)
        for ts in (1, 2):
            tracker.add(dict(timestamp=ts, price=65000.0, quantity=0.02, is_buyer_maker=False))
        state.mark_source.configure(MAINNET_URLS)
        generation = state.mark_source.begin_connection()
        manager = BinanceWSManager(
            MAINNET_URLS, on_disconnect=state.mark_source.on_transport_disconnect
        )
        manager._running, manager._active_generation = True, generation
        state.ws_manager = manager
        monkeypatch.setattr(market_routes, "_app_state", state)
        event = dict(type="mark_price", data=_mark_event_data(generation=generation))
        await state._handle_critical_event(event)
        request = _make_request("127.0.0.1")
        assert (await market_routes.get_mark_source(request)).status_code == 200
        await manager.stop()
        await state._handle_critical_event(event)  # Evento atrasado del FIFO anterior.
        response = await market_routes.get_mark_source(request)
        assert (response.status_code, json.loads(response.body)) == (
            503, {"reason": "stale_generation"}
        )
        assert response.headers["cache-control"] == "no-store"
        before = tracker.snapshot_pending()
        error = asyncio.CancelledError if cancel else sqlite3.OperationalError

        class Failing:
            closed = False

            async def insert_aggressive_orders(self, rows):
                raise error()

            async def close(self):
                self.closed = True

        db = Failing()
        with pytest.raises(error):
            await sys.modules["backend.main"].shutdown_flush_aggressive_orders(db, tracker)
        assert db.closed and tracker.snapshot_pending() == before
        assert tracker.snapshot_pending()[0] is before[0]
        assert tracker.get_capture_status()["skipped_total"] == 1

    asyncio.run(run())
