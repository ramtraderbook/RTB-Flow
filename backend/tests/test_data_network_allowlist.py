"""ASGI peer allowlist contract; no network or application lifespan services."""

import asyncio
import json

import pytest


def _middleware(app):
    # Imported only when the test is run, in the parent's isolated checkout.
    from backend.api.network_allowlist import DataNetworkAllowlistMiddleware

    return DataNetworkAllowlistMiddleware(app)


def _exercise(app, scope):
    events = []

    async def receive():
        return {"type": "websocket.connect"} if scope["type"] == "websocket" else {"type": "http.request", "body": b""}

    async def send(event):
        events.append(event)

    asyncio.run(app(scope, receive, send))
    return events


def _scope(kind, client, headers=()):
    return {
        "type": kind,
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "scheme": "ws" if kind == "websocket" else "http",
        "method": "GET",
        "path": "/allowlist-test-nonexistent",
        "raw_path": b"/allowlist-test-nonexistent",
        "query_string": b"",
        "headers": list(headers),
        "server": ("localhost", 8000),
        "client": client,
        "subprotocols": [],
    }


async def _downstream(scope, receive, send):
    if scope["type"] == "http":
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    elif scope["type"] == "websocket":
        await send({"type": "websocket.accept"})
    else:
        await send({"type": "lifespan.startup.complete"})


def _assert_forbidden(events):
    assert events[0]["type"] == "http.response.start"
    assert events[0]["status"] == 403
    headers = {key.lower(): value.lower() for key, value in events[0]["headers"]}
    assert headers[b"cache-control"] == b"no-store"
    assert json.loads(b"".join(event.get("body", b"") for event in events[1:])) == {"detail": "forbidden"}


@pytest.mark.parametrize("host", [
    "127.0.0.1", "127.255.255.255", "::1", "::ffff:127.0.0.1",
    "100.64.0.1", "100.127.255.255", "::ffff:100.64.0.1",
    "fd7a:115c:a1e0::1",
])
def test_default_allowed_peers(monkeypatch, host):
    monkeypatch.delenv("RTB_DATA_ALLOWED_NETWORKS", raising=False)
    events = _exercise(_middleware(_downstream), _scope("http", (host, 1234)))
    assert events[0]["status"] == 204


@pytest.mark.parametrize("client", [("8.8.8.8", 1234), ("testclient", 1234), None])
def test_untrusted_or_missing_peer_denied(monkeypatch, client):
    monkeypatch.delenv("RTB_DATA_ALLOWED_NETWORKS", raising=False)
    _assert_forbidden(_exercise(_middleware(_downstream), _scope("http", client)))


def test_forwarded_headers_cannot_override_direct_peer(monkeypatch):
    monkeypatch.delenv("RTB_DATA_ALLOWED_NETWORKS", raising=False)
    scope = _scope("http", ("8.8.8.8", 1234), [
        (b"x-forwarded-for", b"127.0.0.1"),
        (b"x-real-ip", b"100.64.0.1"),
        (b"forwarded", b"for=127.0.0.1"),
    ])
    _assert_forbidden(_exercise(_middleware(_downstream), scope))


def test_websocket_denied_before_accept(monkeypatch):
    monkeypatch.delenv("RTB_DATA_ALLOWED_NETWORKS", raising=False)
    events = _exercise(_middleware(_downstream), _scope("websocket", ("8.8.8.8", 1234)))
    assert events == [{"type": "websocket.close", "code": 1008}] or (
        events and events[0]["type"] == "websocket.http.response.start"
        and events[0]["status"] == 403
        and all(event["type"] != "websocket.accept" for event in events)
    )


def test_allowed_websocket_reaches_downstream(monkeypatch):
    monkeypatch.delenv("RTB_DATA_ALLOWED_NETWORKS", raising=False)
    assert _exercise(_middleware(_downstream), _scope("websocket", ("::1", 1234))) == [
        {"type": "websocket.accept"}
    ]


def test_lifespan_passes_through_unchanged(monkeypatch):
    monkeypatch.delenv("RTB_DATA_ALLOWED_NETWORKS", raising=False)
    scope = {"type": "lifespan", "state": {"marker": object()}}
    seen = []

    async def downstream(actual_scope, receive, send):
        seen.append(actual_scope)
        assert await receive() == {"type": "lifespan.startup"}
        await send({"type": "lifespan.startup.complete"})

    async def receive():
        return {"type": "lifespan.startup"}

    events = []

    async def send(event):
        events.append(event)

    asyncio.run(_middleware(downstream)(scope, receive, send))
    assert seen == [scope] and seen[0] is scope
    assert events == [{"type": "lifespan.startup.complete"}]


def test_env_override_replaces_defaults_and_accepts_mapped_ipv4(monkeypatch):
    monkeypatch.setenv("RTB_DATA_ALLOWED_NETWORKS", "192.0.2.0/24, 2001:db8::/32")
    app = _middleware(_downstream)
    for host in ("192.0.2.1", "::ffff:192.0.2.1", "2001:db8::1"):
        assert _exercise(app, _scope("http", (host, 1234)))[0]["status"] == 204
    _assert_forbidden(_exercise(app, _scope("http", ("127.0.0.1", 1234))))


@pytest.mark.parametrize("value", ["not-a-cidr", "127.0.0.0/8,invalid", ""])
def test_invalid_env_fails_before_lifespan_reaches_downstream(monkeypatch, value):
    monkeypatch.setenv("RTB_DATA_ALLOWED_NETWORKS", value)
    called = []

    async def downstream(scope, receive, send):
        called.append(scope)

    async def receive():
        return {"type": "lifespan.startup"}

    async def send(event):
        pass

    with pytest.raises((ValueError, RuntimeError), match="RTB_DATA_ALLOWED_NETWORKS"):
        app = _middleware(downstream)
        asyncio.run(app({"type": "lifespan"}, receive, send))
    assert not called


def test_data_app_has_allowlist(monkeypatch):
    from backend.main import app

    monkeypatch.delenv("RTB_DATA_ALLOWED_NETWORKS", raising=False)
    monkeypatch.setattr(app, "middleware_stack", None)
    denied = _exercise(app, _scope("http", ("8.8.8.8", 1234)))
    _assert_forbidden(denied)
    allowed = _exercise(app, _scope("http", ("127.0.0.1", 1234)))
    assert allowed[0]["status"] == 404


def test_data_allowlist_runs_before_cors_preflight(monkeypatch):
    from backend.main import app

    monkeypatch.setattr(app, "middleware_stack", None)
    headers = [
        (b"origin", b"http://localhost:5173"),
        (b"access-control-request-method", b"GET"),
    ]
    for peer, expected in [("192.0.2.1", 403), ("127.0.0.1", 200)]:
        scope = _scope("http", (peer, 1234), headers)
        scope["method"] = "OPTIONS"
        assert _exercise(app, scope)[0]["status"] == expected
