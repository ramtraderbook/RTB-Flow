"""Helpers for the T31 live-session tests and fuzz driver (double venue)."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Optional

from backend_nautilus.live.user_stream import UserStreamWatcher
from backend_nautilus.tests import _t9_live_venue_double as D


class _Handle:
    def __init__(self, active: bool = True) -> None:
        self.active = active
        self.closed = not active
        self.disconnecting = False
        self.reconnecting = False
        self.disconnected = False

    def is_active(self) -> bool:
        return bool(self.active and not self.closed and not self.disconnected)

    def is_closed(self) -> bool:
        return bool(self.closed or self.disconnected)

    def is_disconnecting(self) -> bool:
        return self.disconnecting

    def is_reconnecting(self) -> bool:
        return self.reconnecting

    async def disconnect(self) -> None:
        self.disconnecting = True
        self.active = False
        self.closed = True
        self.disconnecting = False
        self.disconnected = True


class FakeUserStreamClient:
    """Watcher-facing stand-in for BinanceUserDataWebSocketClient in the double."""

    def __init__(self, venue: Any, *, healthy: bool = True) -> None:
        self.venue = venue
        self._use_rest_listen_key = True
        self._is_authenticated = True
        self._is_recovery_failed = False
        self._recovery_lock = asyncio.Lock()
        self._subscription_id = "key0" if healthy else None
        self._stream_client = _Handle(active=healthy) if healthy else None
        self._http_user = None
        self._on_resubscribe = None
        self._handle_stream_message = lambda raw: None
        self.watcher: Optional[UserStreamWatcher] = None
        self.allow_connect: Callable[[], bool] = lambda: True
        self.connects = 0
        self.failed_connects = 0
        self.deliver_events = healthy
        self.stay_deaf = False
        self.active_streams = 1 if healthy else 0
        self.max_active_streams = self.active_streams
        self.stream_fail_reason = ""

    def _transport_alive(self) -> bool:
        return bool(self._subscription_id and self._stream_client is not None
                    and self._stream_client.is_active())

    def note_message(self, raw: bytes) -> None:
        try:
            self._handle_stream_message(raw)
        except Exception:
            pass

    def deliver(self, raw: bytes) -> bool:
        """Deliver a user-stream event to the adapter when the stream is up."""
        if not self.deliver_events or not self._transport_alive():
            return False
        self.note_message(raw)
        self.venue.client._handle_user_ws_message(raw)
        return True

    def close_stream(self, *, reason: str = "closed") -> None:
        handle = self._stream_client
        if handle is not None and handle.is_active():
            handle.active = False
            handle.closed = True
            self.active_streams = max(0, self.active_streams - 1)
        self.stream_fail_reason = reason

    async def _disconnect_stream(self) -> None:
        handle = self._stream_client
        self._stream_client = None
        if handle is not None:
            was_active = handle.is_active()
            await handle.disconnect()
            if was_active:
                self.active_streams = max(0, self.active_streams - 1)

    def _cancel_keepalive(self) -> None:
        pass

    async def _subscribe_rest(self, pre_dispatch_hook=None) -> str:
        if not self.allow_connect():
            self.failed_connects += 1
            self.stream_fail_reason = "refused"
            raise RuntimeError("listenKey/stream connection refused")
        self.connects += 1
        self._subscription_id = f"key{self.connects}"
        self._stream_client = _Handle(active=True)
        self.active_streams += 1
        self.max_active_streams = max(self.max_active_streams, self.active_streams)
        self.deliver_events = not self.stay_deaf
        if pre_dispatch_hook is not None:
            await pre_dispatch_hook()
        return self._subscription_id

    async def disconnect(self) -> None:
        await self._disconnect_stream()
        self._subscription_id = None


class T31Venue(D.Venue):
    """Venue double whose user stream goes through FakeUserStreamClient."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.stream: Optional[FakeUserStreamClient] = None
        self.entry_while_down: list = []
        self.position_queries = 0

    def ws(self, m, dt=1):
        def go():
            if self.drop and self.drop(m):
                return
            raw = json.dumps(m).encode()
            if self.stream is not None:
                if not self.stream.deliver(raw):
                    return
            else:
                self.client._handle_user_ws_message(raw)
            self.pump()
        self.at(dt, go)
        if self.dup:
            self.at(dt + 7, go)

    def call(self, kind, c, f):
        if kind == "entry" and self.stream is not None and self.stream.watcher is not None:
            try:
                alive = self.stream.watcher.is_alive()
            except Exception:
                alive = False
            if not alive:
                self.entry_while_down.append((self.t, str(c)))
        return super().call(kind, c, f)

    async def query_futures_position_risk(self, symbol=None, **k):
        self.position_queries += 1
        return await super().query_futures_position_risk(symbol=symbol, **k)


def make_t31_session(tmp_path, direction="LONG", *, stream_healthy=True, **kwargs):
    """Build the real live double session plus a controllable user stream."""
    original_venue = D.Venue
    D.Venue = T31Venue
    try:
        s, v = D.make(tmp_path, direction, **kwargs)
    finally:
        D.Venue = original_venue
    clock = v.clock
    fake = FakeUserStreamClient(v, healthy=stream_healthy)
    v.stream = fake
    v.client._ws_client = fake
    reconciler = s.__dict__.get("_live_mass_status_reconciler")

    def _recovery():
        if reconciler is not None:
            reconciler.request_read()
        elif callable(getattr(v.client, "rtb_request_read", None)):
            v.client.rtb_request_read()

    watcher = UserStreamWatcher(
        fake,
        loop=v.loop,
        on_recovery=_recovery,
        base_delay=0.05,
        max_delay=0.2,
        jitter_fraction=0.2,
        deaf_proof_s=0.5,
        time_fn=lambda: v.t / 1000.0,
        wall_fn=lambda: D.B + v.t,
    )
    fake.watcher = watcher
    s._live_user_stream_watcher = watcher
    watcher.arm()
    return s, v, watcher, fake


def watch_poll(v, watcher) -> dict:
    """Advance the watcher at the current simulated time."""
    return v.loop.run_until_complete(watcher.poll_once())


def silence_with_watch(s, v, watcher, ms, dt=50, step=None):
    """Silence loop that also drives the watcher on every step."""
    end = v.t + ms
    un = mx = 0
    while v.t < end:
        watch_poll(v, watcher)
        v.run_to(min(end, v.t + dt))
        v.pump()
        if step is not None:
            step(v.t)
        if abs(v.pos) > 1e-9 and v.stops() + v.closes() + 1e-9 < abs(v.pos):
            un += dt
            mx = max(mx, un)
        else:
            un = 0
    return mx


def run_with_watch(s, v, watcher, t0, t1, px=None, dt=20, cb=None):
    """D.tick loop with watcher polling and naked-position tracking."""
    t = t0
    un = mx = 0
    while t < t1:
        t += dt
        watch_poll(v, watcher)
        D.tick(s, v, t, px(t) if callable(px) else px)
        if cb:
            cb(t)
        if abs(v.pos) > 1e-9 and v.stops() + v.closes() + 1e-9 < abs(v.pos):
            un += dt
            mx = max(mx, un)
        else:
            un = 0
    return t, mx
