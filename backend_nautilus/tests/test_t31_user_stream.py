"""T31/S25 — real Binance user-stream client against a local HTTP/WS server.

No double of the library client: every test drives the real
``BinanceUserDataWebSocketClient`` from nautilus_trader 1.231 over 127.0.0.1.
The watcher under test is ``backend_nautilus.live.user_stream.UserStreamWatcher``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import websockets
from websockets.asyncio.server import serve as ws_serve
from websockets.datastructures import Headers
from websockets.http11 import Response


class _LocalServer:
    """Local Binance listenKey HTTP server + private stream WS server."""

    def __init__(self) -> None:
        self.http_calls = 0
        self.http_fail = False
        self.ws_requests = 0
        self.ws_connected = 0
        self.active = 0
        self.max_active = 0
        self.connections: list = []
        self.paths: list[str] = []
        self.ws_actions: list[str] = []
        self.ws_default = "accept"
        self._wss = None
        self._httpd = None
        self._thread = None

    def _fail_http(self) -> bool:
        value = self.http_fail
        return bool(value() if callable(value) else value)

    async def _process_request(self, connection, request):
        self.ws_requests += 1
        idx = self.ws_requests
        action = self.ws_actions.pop(0) if self.ws_actions else self.ws_default
        if action == "refuse":
            return connection.respond(503, "second connection refused\n")
        connection._rtb_action = action
        connection._rtb_index = idx
        return None

    async def _handler(self, ws):
        idx = getattr(ws, "_rtb_index", self.ws_connected + 1)
        action = getattr(ws, "_rtb_action", "accept")
        self.ws_connected += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.connections.append(ws)
        try:
            self.paths.append(ws.request.path)
        except Exception:
            pass
        try:
            if action == "close":
                await asyncio.sleep(0.05)
                await ws.close()
                return
            async for _ in ws:
                pass
        except Exception:
            pass
        finally:
            self.active -= 1

    async def __aenter__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                outer.http_calls += 1
                if outer._fail_http():
                    body = b'{"code":-1008,"msg":"busy"}'
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = json.dumps({"listenKey": f"key{outer.http_calls}"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_PUT(self):
                body = b"{}"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_DELETE(self):
                body = b"{}"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http_port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        self._wss = await ws_serve(
            self._handler, "127.0.0.1", 0,
            process_request=self._process_request,
        )
        self.ws_port = self._wss.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        try:
            for ws in list(self.connections):
                try:
                    await ws.close()
                except Exception:
                    pass
            if self._wss is not None:
                self._wss.close()
                await self._wss.wait_closed()
        finally:
            if self._httpd is not None:
                self._httpd.shutdown()
                self._httpd.server_close()

    async def send(self, index: int, message: dict) -> None:
        await self.connections[index].send(json.dumps(message))


def _make_client(server: _LocalServer, loop, clock, handler):
    from nautilus_trader.adapters.binance.common.enums import BinanceAccountType
    from nautilus_trader.adapters.binance.http.client import BinanceHttpClient
    from nautilus_trader.adapters.binance.websocket.user import (
        BinanceUserDataWebSocketClient,
    )

    http = BinanceHttpClient(
        clock=clock, api_key="offline-key", api_secret="offline-secret",
        base_url=f"http://127.0.0.1:{server.http_port}",
    )
    client = BinanceUserDataWebSocketClient(
        clock=clock,
        base_url="ws://127.0.0.1:1/ws",
        handler=handler,
        api_key="offline-key",
        api_secret="offline-secret",
        loop=loop,
        is_futures=True,
        stream_base_url=f"ws://127.0.0.1:{server.ws_port}/ws",
        is_ed25519=False,
        http_client=http,
        account_type=BinanceAccountType.USDT_FUTURES,
    )
    client._rtb_keep_http = http  # keep the HTTP client alive with the client
    return client


async def _wait_for(predicate, *, timeout=6.0, interval=0.02):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(interval)
    return predicate()


def _watcher(client, **kwargs):
    from backend_nautilus.live.user_stream import UserStreamWatcher

    return UserStreamWatcher(client, **kwargs)


def test_real_client_without_watcher_gives_up_for_ever_after_one_failed_reopen():
    async def scenario():
        async with _LocalServer() as server:
            from nautilus_trader.common.component import LiveClock

            loop = asyncio.get_running_loop()
            client = _make_client(server, loop, LiveClock(), lambda raw: None)
            await client.connect()
            await client.session_logon()
            await client.subscribe_user_data_stream()
            assert client._subscription_id == "key1"
            server.http_fail = True
            await server.send(0, {"e": "listenKeyExpired"})
            ok = await _wait_for(lambda: client._is_recovery_failed)
            assert ok
            assert client._subscription_id is None
            assert client._stream_client is None
            calls = server.http_calls
            await asyncio.sleep(0.4)
            # No further attempt: the library gave up for ever.
            assert server.http_calls == calls
            await client.disconnect()

    asyncio.run(scenario())


def test_watcher_recovers_real_client_when_reopen_http_is_refused_then_allowed(caplog):
    caplog.set_level(logging.CRITICAL, logger="backend_nautilus.live.user_stream")

    async def scenario():
        async with _LocalServer() as server:
            from nautilus_trader.common.component import LiveClock

            loop = asyncio.get_running_loop()
            client = _make_client(server, loop, LiveClock(), lambda raw: None)
            recovered = []

            async def on_recovery():
                recovered.append(1)

            watcher = _watcher(
                client, loop=loop, on_recovery=on_recovery,
                base_delay=0.05, max_delay=0.2,
            )
            await client.connect()
            await client.session_logon()
            await client.subscribe_user_data_stream()
            watcher.arm()
            watcher.start()
            try:
                assert watcher.is_alive()
                server.http_fail = True
                await server.send(0, {"e": "listenKeyExpired"})
                assert await _wait_for(lambda: not watcher.is_alive())
                status = watcher.status()
                assert status["state"] in ("down", "reopening")
                assert status["down_since_ms"] is not None
                # Keep failing until the watcher has retried more than once.
                assert await _wait_for(
                    lambda: watcher.status()["attempts"] >= 2, timeout=3.0,
                )
                calls_while_down = server.http_calls
                assert calls_while_down >= 3
                server.http_fail = False
                assert await _wait_for(
                    lambda: watcher.is_alive() and watcher.status()["reconnects"] >= 1,
                    timeout=5.0,
                )
                assert recovered, "detection read was not requested after reopening"
                assert server.max_active <= 1, server.max_active
                assert watcher.status()["down_since_ms"] is None
                assert server.ws_connected >= 2
                assert any(
                    "down since" in record.getMessage()
                    for record in caplog.records
                )
            finally:
                watcher.stop()
                await client.disconnect()

    asyncio.run(scenario())


def test_watcher_recovers_when_listen_key_is_refused():
    async def scenario():
        async with _LocalServer() as server:
            from nautilus_trader.common.component import LiveClock

            loop = asyncio.get_running_loop()
            client = _make_client(server, loop, LiveClock(), lambda raw: None)
            recovered = []

            async def on_recovery():
                recovered.append(1)

            watcher = _watcher(
                client, loop=loop, on_recovery=on_recovery,
                base_delay=0.05, max_delay=0.15,
            )
            await client.connect()
            await client.session_logon()
            await client.subscribe_user_data_stream()
            watcher.arm()
            watcher.start()
            try:
                server.http_fail = True
                await server.send(0, {"e": "listenKeyExpired"})
                assert await _wait_for(lambda: watcher.status()["attempts"] >= 3,
                                       timeout=4.0)
                server.http_fail = False
                assert await _wait_for(lambda: watcher.is_alive(), timeout=5.0)
                assert watcher.status()["reconnects"] >= 1
                assert recovered
                assert client._subscription_id is not None
            finally:
                watcher.stop()
                await client.disconnect()

    asyncio.run(scenario())


def test_watcher_recovers_when_connection_is_accepted_and_closed():
    async def scenario():
        async with _LocalServer() as server:
            from nautilus_trader.common.component import LiveClock

            loop = asyncio.get_running_loop()
            client = _make_client(server, loop, LiveClock(), lambda raw: None)
            recovered = []

            async def on_recovery():
                recovered.append(1)

            watcher = _watcher(
                client, loop=loop, on_recovery=on_recovery,
                base_delay=0.05, max_delay=0.15,
            )
            await client.connect()
            await client.session_logon()
            await client.subscribe_user_data_stream()
            watcher.arm()
            watcher.start()
            try:
                # The next connection is accepted and immediately closed;
                # later ones are refused until the failure window ends.
                server.ws_actions = ["close"]
                server.ws_default = "refuse"
                await server.send(0, {"e": "listenKeyExpired"})
                assert await _wait_for(lambda: not watcher.is_alive(), timeout=4.0)
                assert await _wait_for(lambda: watcher.status()["attempts"] >= 1,
                                       timeout=4.0)
                server.ws_default = "accept"
                assert await _wait_for(lambda: watcher.is_alive(), timeout=5.0)
                assert watcher.status()["reconnects"] >= 1
                assert recovered
                assert server.max_active <= 1, server.max_active
            finally:
                watcher.stop()
                await client.disconnect()

    asyncio.run(scenario())


def test_watcher_silent_stream_is_deaf_when_rest_knows_order_and_stream_does_not():
    async def scenario():
        async with _LocalServer() as server:
            from nautilus_trader.common.component import LiveClock

            loop = asyncio.get_running_loop()
            client = _make_client(server, loop, LiveClock(), lambda raw: None)
            recovered = []

            async def on_recovery():
                recovered.append(1)

            watcher = _watcher(
                client, loop=loop, on_recovery=on_recovery,
                base_delay=0.05, max_delay=0.15, deaf_proof_s=0.25,
            )
            await client.connect()
            await client.session_logon()
            await client.subscribe_user_data_stream()
            watcher.arm()
            watcher.start()
            try:
                assert watcher.is_alive()
                watcher.note_rest_order_status("O-deaf-1", "NEW")
                await asyncio.sleep(0.1)
                assert watcher.is_alive()
                assert await _wait_for(
                    lambda: watcher.status()["reconnects"] >= 1, timeout=4.0,
                )
                assert watcher.is_alive()
                assert watcher.status()["deaf_reopens"] >= 1
                assert recovered
                assert server.ws_connected >= 2
                assert server.max_active <= 1, server.max_active
            finally:
                watcher.stop()
                await client.disconnect()

    asyncio.run(scenario())


def test_watcher_does_not_call_a_stream_deaf_when_the_order_report_arrives():
    async def scenario():
        async with _LocalServer() as server:
            from nautilus_trader.common.component import LiveClock

            loop = asyncio.get_running_loop()
            client = _make_client(server, loop, LiveClock(), lambda raw: None)
            watcher = _watcher(
                client, loop=loop, base_delay=0.05, max_delay=0.15,
                deaf_proof_s=0.2,
            )
            await client.connect()
            await client.session_logon()
            await client.subscribe_user_data_stream()
            watcher.arm()
            watcher.start()
            try:
                watcher.note_rest_order_status("O-ok-1", "NEW")
                await server.send(0, {
                    "e": "ORDER_TRADE_UPDATE",
                    "o": {"c": "O-ok-1", "x": "NEW", "X": "NEW"},
                })
                await asyncio.sleep(0.4)
                assert watcher.is_alive()
                assert watcher.status()["deaf_reopens"] == 0
                assert watcher.status()["reconnects"] == 0
            finally:
                watcher.stop()
                await client.disconnect()

    asyncio.run(scenario())


def test_watcher_recovers_from_real_listen_key_expiry_message():
    async def scenario():
        async with _LocalServer() as server:
            from nautilus_trader.common.component import LiveClock

            loop = asyncio.get_running_loop()
            client = _make_client(server, loop, LiveClock(), lambda raw: None)
            recovered = []

            async def on_recovery():
                recovered.append(1)

            watcher = _watcher(
                client, loop=loop, on_recovery=on_recovery,
                base_delay=0.05, max_delay=0.15,
            )
            await client.connect()
            await client.session_logon()
            await client.subscribe_user_data_stream()
            watcher.arm()
            watcher.start()
            try:
                # The first automatic recovery attempt fails at HTTP.
                server.http_fail = lambda: server.http_calls <= 1 or (
                    server.http_calls == 2 and True
                )
                # Allow exactly the adapter's retry after the expiry to fail.
                server.http_fail = True
                await server.send(0, {"e": "listenKeyExpired"})
                assert await _wait_for(lambda: not watcher.is_alive(), timeout=4.0)
                server.http_fail = False
                assert await _wait_for(lambda: watcher.is_alive(), timeout=5.0)
                assert watcher.status()["reconnects"] >= 1
                assert recovered
                assert client._subscription_id is not None
            finally:
                watcher.stop()
                await client.disconnect()

    asyncio.run(scenario())


def test_watcher_default_waits_are_bounded():
    from backend_nautilus.live import user_stream as us

    assert us.FIRST_RETRY_DELAY_S == 0.0
    assert 0 < us.MAX_RETRY_DELAY_S <= 30.0
    assert 1.0 <= us.DEAF_PROOF_S <= 5.0


class _Handle:
    closed = False

    def is_active(self):
        return not self.closed

    def is_closed(self):
        return self.closed

    def is_disconnecting(self):
        return False

    def is_reconnecting(self):
        return False


def _clocked_watcher():
    """Watcher timing only: a minimal transport with a controllable clock."""
    from types import SimpleNamespace

    from backend_nautilus.live.user_stream import UserStreamWatcher

    ws = SimpleNamespace(
        _is_recovery_failed=False, _stream_client=_Handle(),
        _subscription_id="k", _use_rest_listen_key=True, _on_resubscribe=None,
    )

    async def reopen(pre_dispatch_hook=None):
        ws._stream_client = _Handle()
        ws._subscription_id = "k"

    async def drop():
        ws._stream_client = None

    ws._subscribe_rest = reopen
    ws._disconnect_stream = drop
    clock = [1000.0]
    watcher = UserStreamWatcher(
        ws, time_fn=lambda: clock[0], wall_fn=lambda: clock[0] * 1000,
        base_delay=1.0, jitter_fraction=0.0, deaf_proof_s=2.0,
    )
    watcher.arm()
    return watcher, ws, clock


def test_one_unreported_order_proves_deafness_only_once():
    watcher, _ws, clock = _clocked_watcher()

    async def scenario():
        for _ in range(5):
            watcher.note_rest_order_status("O-1", "NEW")
            clock[0] += 3.0
            await watcher.poll_once()
            await watcher.poll_once()

    asyncio.run(scenario())
    assert watcher.status()["deaf_reopens"] == 1


def test_first_try_of_a_later_outage_is_at_once_and_a_flapping_one_backs_off():
    watcher, ws, clock = _clocked_watcher()

    async def outage():
        ws._stream_client.closed = True
        before = watcher.status()["attempts"]
        await watcher.poll_once()
        return watcher.status()["attempts"] - before

    async def scenario():
        assert await outage() == 1
        clock[0] += 60.0
        assert await outage() == 1  # stable stream: at once again
        clock[0] += 0.1
        assert await outage() == 0  # flapping: waits
        clock[0] += 30.0
        await watcher.poll_once()
        assert watcher.is_alive()

    asyncio.run(scenario())


# ── market streams: a SUBSCRIBE lost after a reconnect ────────────────────

STREAMS = ["btcusdt@aggTrade", "btcusdt@kline_5m", "btcusdt@kline_1h"]


class _FailingSends:
    """The real client, whose first ``fail`` sends are refused as on testnet."""

    def __init__(self, client, fail):
        self._client, self.fail, self.sends = client, fail, 0

    async def send_text(self, data, *args):
        from nautilus_trader.core.nautilus_pyo3 import WebSocketClientError

        self.sends += 1
        if self.sends <= self.fail:
            raise WebSocketClientError("Cannot send text: connection not active")
        await self._client.send_text(data, *args)

    def __getattr__(self, name):
        return getattr(self._client, name)


def _market_reconnect(*, watched, fail, ignore=0):
    """Reconnect the real market client; report what the server was asked."""
    from nautilus_trader.adapters.binance.websocket.client import (
        BinanceWebSocketClient,
    )
    from nautilus_trader.common.component import LiveClock

    async def scenario():
        asked, conns, delivered = [], [], []
        ignored = [ignore]

        async def handler(ws):
            conns.append(ws)
            subscribed = [ws.request.path.split("streams=")[1]]

            async def feed():
                while True:
                    for stream in subscribed:
                        await ws.send(json.dumps({"stream": stream, "data": {}}))
                    await asyncio.sleep(0.02)

            task = asyncio.ensure_future(feed())
            try:
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("method") == "SUBSCRIBE":
                        asked.append((len(conns), sorted(msg["params"])))
                        if len(conns) > 1 and ignored[0]:
                            ignored[0] -= 1
                            continue
                        subscribed.extend(
                            p for p in msg["params"] if p not in subscribed
                        )
            except Exception:
                pass
            finally:
                task.cancel()

        async with ws_serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            loop = asyncio.get_running_loop()
            client = BinanceWebSocketClient(
                clock=LiveClock(), base_url=f"ws://127.0.0.1:{port}",
                handler=delivered.append, handler_reconnect=None, loop=loop,
            )
            watcher = None
            if watched:
                from backend_nautilus.live.user_stream import (
                    MarketStreamResubscriber,
                )

                watcher = MarketStreamResubscriber(
                    client, retry_s=0.05, data_wait_s=0.4,
                )
            client._streams = list(STREAMS)
            await client.connect()
            await asyncio.sleep(0.2)
            sends = _FailingSends(client._clients[0], fail)
            client._clients[0] = sends
            await conns[0].close()
            assert await _wait_for(lambda: len(conns) >= 2, timeout=8.0)
            held = []
            if watcher is not None:
                await _wait_for(lambda: watcher.hold_reason(), timeout=2.0)
                held.append(watcher.hold_reason())
                await _wait_for(lambda: not watcher.hold_reason(), timeout=8.0)
                held.append(watcher.hold_reason())
            else:
                await asyncio.sleep(1.5)
            delivered.clear()
            await asyncio.sleep(0.3)
            alive = {json.loads(raw)["stream"] for raw in delivered}
            status = watcher.status() if watcher is not None else None
            await client.disconnect()
            return [a for a in asked if a[0] > 1], alive, held, status

    return asyncio.run(scenario())


def test_library_never_subscribes_again_when_the_send_after_a_reconnect_fails():
    asked, alive, _held, _status = _market_reconnect(watched=False, fail=1)
    assert asked == []
    assert alive == {STREAMS[0]}  # only the stream in the URL comes back


@pytest.mark.parametrize("fail,ignore", [(1, 0), (4, 0), (0, 1)])
def test_market_streams_are_asked_again_and_entries_held_until_data_arrive(
    fail, ignore, caplog,
):
    caplog.set_level(logging.INFO, logger="backend_nautilus.live.user_stream")
    asked, alive, held, status = _market_reconnect(
        watched=True, fail=fail, ignore=ignore,
    )
    assert alive == set(STREAMS)
    assert held == ["market_stream_resubscribing", None]
    assert asked and len(asked) == 1 + ignore
    assert status["pending"] == [] and status["episodes"] == 1
    lines = [r.getMessage() for r in caplog.records]
    assert sum("market streams not subscribed" in m for m in lines) == 1
    assert sum("market streams flowing again" in m for m in lines) == 1
