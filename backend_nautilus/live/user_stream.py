"""T31/S25 — watcher that keeps the Binance user stream alive for ever.

NautilusTrader 1.231's ``BinanceUserDataWebSocketClient`` gives up for good
after one failed recovery attempt (``user data stream is NOT active,
disconnecting`` sets ``_is_recovery_failed`` and never retries).  This module
watches the real library client, exposes the stream state (``alive``,
``reopening``, ``down`` with the time it went down), reopens it for ever with
exponential backoff and jitter (first try at once, never more than 30 s between
tries, serialized so two streams never coexist), and asks for a detection read
after every reopening.  It also detects a connected-but-deaf stream when the
acceptance of an own order is known by REST and the stream never reports it
within the stated proof time.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import random
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

logger = logging.getLogger("backend_nautilus.live.user_stream")

# First reopen attempt is immediate; later waits grow exponentially and jitter
# within [1 - jitter, 1] of the cap, never above 30 s.
FIRST_RETRY_DELAY_S = 0.0
BASE_RETRY_DELAY_S = 0.5
MAX_RETRY_DELAY_S = 30.0
JITTER_FRACTION = 0.25
# Stated time after which an own order acceptance known by REST and never
# reported by the stream proves the stream is deaf.
DEAF_PROOF_S = 2.0
# A stream that stayed up this long starts a new outage with an immediate try.
REOPEN_TIMEOUT_S = 10.0  # one reopening attempt, listenKey request included
STABLE_ALIVE_S = 30.0
# Poll period of the background loop.
POLL_INTERVAL_S = 0.1
# Keep the seen-cid memory bounded.
_SEEN_CIDS_MAX = 5_000


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class UserStreamWatcher:
    """Owns the liveness, reopening and deaf detection of one real user stream."""

    def __init__(
        self,
        ws_client: Any,
        *,
        loop: Any = None,
        on_recovery: Optional[Callable[[], Any]] = None,
        base_delay: float = BASE_RETRY_DELAY_S,
        max_delay: float = MAX_RETRY_DELAY_S,
        jitter_fraction: float = JITTER_FRACTION,
        deaf_proof_s: float = DEAF_PROOF_S,
        rng: Optional[random.Random] = None,
        time_fn: Optional[Callable[[], float]] = None,
        wall_fn: Optional[Callable[[], float]] = None,
        poll_interval_s: float = POLL_INTERVAL_S,
        on_heartbeat: Optional[Callable[[], Any]] = None,
        ignore_trade_lite: bool = False,
        on_trade_lite: Optional[Callable[[str, str], Any]] = None,
    ) -> None:
        self._ws = ws_client
        self._loop = loop
        self._on_recovery = on_recovery
        self._base_delay = max(0.0, float(base_delay))
        self._max_delay = min(MAX_RETRY_DELAY_S, max(0.0, float(max_delay)))
        self._jitter_fraction = min(0.9, max(0.0, float(jitter_fraction)))
        self._deaf_proof_s = max(0.0, float(deaf_proof_s))
        self._rng = rng if rng is not None else random.Random()
        self._time_fn = time_fn if time_fn is not None else time.monotonic
        self._wall_fn = wall_fn if wall_fn is not None else (lambda: time.time() * 1000.0)
        self._poll_interval_s = max(0.01, float(poll_interval_s))
        self._on_heartbeat = on_heartbeat
        # T45: Binance sends TRADE_LITE fills which the stock futures client
        # drops while use_trade_lite is off ("TradeLite event received but not
        # enabled in config").  Such a frame must not count as the stream
        # having delivered our order, or the deaf proof never fires.
        self._ignore_trade_lite = bool(ignore_trade_lite)
        self._on_trade_lite = on_trade_lite

        self._armed = False
        self._stopped = False
        self._state = "down"
        self._down_since_ms: Optional[float] = None
        self._down_reason: Optional[str] = None
        self._next_retry_at: Optional[float] = None
        self._attempts = 0
        self._reconnects = 0
        self._deaf_reopens = 0
        self._last_error: Optional[str] = None
        self._last_message_ms: Optional[float] = None
        self._rest_known: dict[str, float] = {}
        self._stream_seen_cids: dict[str, None] = {}
        self._episode_attempts = 0
        self._alive_since: Optional[float] = None
        self._task: Optional[asyncio.Task] = None
        self._attempt_lock: asyncio.Lock = asyncio.Lock()
        self._original_on_resubscribe = getattr(ws_client, "_on_resubscribe", None)
        self._original_stream_handler = getattr(ws_client, "_handle_stream_message", None)
        self._attached = False
        self.attach()

    # ── attach / lifecycle ────────────────────────────────────────────────
    def attach(self) -> None:
        """Wrap the real client's message and resubscribe hooks (before connect)."""
        if self._attached or self._ws is None:
            return
        self._attached = True
        handler = getattr(self._ws, "_handle_stream_message", None)
        if callable(handler) and not getattr(handler, "_rtb_watcher_wrapped", False):
            watcher = self

            def wrapped(raw: bytes):
                try:
                    watcher.note_stream_message(raw)
                except Exception:
                    pass
                return handler(raw)

            wrapped._rtb_watcher_wrapped = True  # type: ignore[attr-defined]
            try:
                setattr(self._ws, "_handle_stream_message", wrapped)
            except Exception:
                pass
        # Route the adapter's own resubscribe hook through the watcher so every
        # reopening asks for a detection read (never the stock full mass status
        # when we have a recovery callback for the session).
        if hasattr(self._ws, "_on_resubscribe"):
            try:
                setattr(self._ws, "_on_resubscribe", self._adapter_hook)
            except Exception:
                pass

    async def _adapter_hook(self) -> None:
        await self._call_recovery_hook()

    def arm(self) -> None:
        """Start supervising after the client's initial connection."""
        self.attach()
        if self._armed:
            return
        self._armed = True
        self._stopped = False
        now = float(self._time_fn())
        if self._transport_healthy():
            self._state = "alive"
            self._alive_since = now
            self._down_since_ms = None
            self._down_reason = None
            self._next_retry_at = None
        else:
            self._enter_down(now, "stream_not_connected")

    def start(self) -> Optional[asyncio.Task]:
        """Run the supervision loop on the event loop."""
        self.attach()
        if self._loop is None:
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                try:
                    self._loop = asyncio.get_event_loop()
                except Exception:
                    self._loop = None
        if self._task is not None and not self._task.done():
            return self._task
        if self._loop is None:
            return None
        self._stopped = False
        self._task = self._loop.create_task(self.run())
        return self._task

    def stop(self) -> None:
        self._stopped = True
        task = self._task
        self._task = None
        if task is not None and not task.done():
            try:
                task.cancel()
            except Exception:
                pass

    async def run(self) -> None:
        poll: Optional[asyncio.Task] = None
        try:
            while not self._stopped:
                delay = self._poll_interval_s
                try:
                    if self._on_heartbeat is not None:
                        try:
                            self._on_heartbeat()
                        except Exception:
                            pass
                    # A reopening that hangs must not stop the heartbeat:
                    # it drives the venue reads while the stream is down.
                    if poll is None or poll.done():
                        poll = asyncio.ensure_future(self.poll_once())
                    await asyncio.wait({poll}, timeout=self._poll_interval_s)
                    if poll.done():
                        poll.result()
                    if self._armed and self._state == "down" and self._next_retry_at is not None:
                        wait = float(self._next_retry_at) - float(self._time_fn())
                        delay = max(0.005, min(self._poll_interval_s, wait))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # never let the watcher die
                    self._last_error = f"{type(exc).__name__}: {exc}"
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            pass
        finally:
            if poll is not None and not poll.done():
                poll.cancel()

    # ── observations from the session ─────────────────────────────────────
    def note_stream_message(self, raw: Any) -> None:
        """Observe a raw user-stream frame (called before the adapter handler)."""
        self._last_message_ms = float(self._wall_fn())
        try:
            if isinstance(raw, bytes):
                text = raw.decode("utf-8", errors="replace")
            else:
                text = str(raw)
            obj = json.loads(text)
        except Exception:
            return
        if self._ignore_trade_lite and isinstance(obj, dict) and obj.get("e") == "TRADE_LITE":
            # The execution client drops this frame (use_trade_lite=false).
            # Ask the venue on the owner loop; the frame never books a fill.
            cid = obj.get("c")
            trade_id = obj.get("t")
            callback = self._on_trade_lite
            if callable(callback) and isinstance(cid, str) and cid:
                args = (cid, "" if trade_id is None else str(trade_id))

                def dispatch(*_args: Any, _cb: Callable[[str, str], Any] = callback, _a: tuple = args) -> None:
                    try:
                        _cb(*_a)
                    except Exception as exc:
                        logger.warning(
                            "[user_stream] dropped TRADE_LITE callback failed: %s: %s",
                            type(exc).__name__, exc,
                        )

                loop = self._loop
                if loop is not None:
                    try:
                        loop.call_soon_threadsafe(dispatch)
                    except RuntimeError:
                        dispatch()
                else:
                    dispatch()
            return
        for cid in _extract_client_order_ids(obj):
            if cid in self._rest_known:
                self._rest_known.pop(cid, None)
            self._mark_seen(cid)

    def _mark_seen(self, cid: str) -> None:
        self._stream_seen_cids[cid] = None
        while len(self._stream_seen_cids) > _SEEN_CIDS_MAX:
            del self._stream_seen_cids[next(iter(self._stream_seen_cids))]

    def note_rest_order_status(self, cid: Any, status: Any = None) -> None:
        """Record that REST knows an own order that the stream has not reported."""
        key = str(getattr(cid, "value", cid) or "")
        if not key:
            return
        text = str(status or "").lower()
        if not text or text in ("absent", "not_found", "none", "rejected_absent"):
            return
        if key in self._stream_seen_cids:
            return
        if self._state != "alive":
            return
        if key not in self._rest_known:
            self._rest_known[key] = float(self._time_fn())

    # ── health / state ────────────────────────────────────────────────────
    def _transport_healthy(self) -> bool:
        ws = self._ws
        if ws is None:
            return False
        if getattr(ws, "_is_recovery_failed", False):
            return False
        stream = getattr(ws, "_stream_client", None)
        if stream is None:
            return False
        try:
            if stream.is_closed() or stream.is_disconnecting():
                return False
            if hasattr(stream, "is_reconnecting") and stream.is_reconnecting():
                return False
            if hasattr(stream, "is_active") and not stream.is_active():
                return False
        except Exception:
            return False
        if not getattr(ws, "_subscription_id", None):
            return False
        if not getattr(ws, "_use_rest_listen_key", False):
            if not getattr(ws, "_is_authenticated", False):
                return False
        return True

    def _enter_down(self, now: float, reason: str) -> None:
        was_alive = self._state == "alive"
        self._state = "down"
        self._down_reason = reason
        if was_alive or self._down_since_ms is None:
            self._down_since_ms = float(self._wall_fn())
            logger.critical(
                "[user_stream] user stream down since %s (%s); new entries "
                "blocked, stops/closes/targets continue",
                _utc_iso(), reason,
            )
        if (
            was_alive and self._alive_since is not None
            and now - self._alive_since >= STABLE_ALIVE_S
        ):
            self._episode_attempts = 0
        self._next_retry_at = now + self._compute_delay_s(self._episode_attempts)

    def _mark_alive(self, now: float) -> None:
        was_armed_down = self._state != "alive"
        reason = self._down_reason
        down_ms = self._down_since_ms
        self._state = "alive"
        self._alive_since = now
        self._down_since_ms = None
        self._down_reason = None
        self._next_retry_at = None
        self._last_error = None
        self._rest_known.clear()
        if was_armed_down and down_ms is not None:
            down_s = max(0.0, (float(self._wall_fn()) - float(down_ms)) / 1000.0)
            logger.info(
                "[user_stream] user stream alive again after %.1f s (%d attempt(s), reason=%s)",
                down_s, self._attempts, reason,
            )
        if was_armed_down and reason != "stream_not_connected" and down_ms is not None:
            self._reconnects += 1
            if str(reason or "").startswith("deaf_stream"):
                self._deaf_reopens += 1

    def _refresh_healthy_sync(self, now: float) -> bool:
        if not self._armed or self._stopped:
            return False
        if self._transport_healthy():
            if self._state == "alive":
                return True
            return False
        if self._state == "alive":
            self._enter_down(now, "stream_unavailable")
        return False

    def is_alive(self) -> bool:
        """True only while the stream is really connected and not down."""
        if not self._armed or self._stopped:
            return False
        now = float(self._time_fn())
        if self._transport_healthy():
            if self._state == "alive":
                self._check_deaf(now)
                return self._state == "alive"
            return False
        if self._state == "alive":
            self._enter_down(now, "stream_unavailable")
        return False

    def _check_deaf(self, now: float) -> bool:
        if self._state != "alive" or not self._rest_known:
            return False
        for cid, seen_at in list(self._rest_known.items()):
            if now - float(seen_at) >= self._deaf_proof_s - 1e-9:
                self._rest_known.clear()
                # One order proves it once: its report will never come.
                self._mark_seen(cid)
                self._enter_down(now, f"deaf_stream:{cid}")
                return True
        return False

    def _compute_delay_s(self, failures: int) -> float:
        if failures <= 0:
            return FIRST_RETRY_DELAY_S
        exponent = min(failures - 1, 12)
        base = self._base_delay * (2 ** exponent)
        cap = self._max_delay if self._max_delay > 0 else MAX_RETRY_DELAY_S
        raw = min(cap, max(0.0, base))
        if raw <= 0.0:
            return 0.0
        factor = 1.0 - self._jitter_fraction * self._rng.random()
        return min(cap, max(0.0, raw * factor))

    async def _call_recovery_hook(self) -> None:
        hook = self._on_recovery
        if hook is not None:
            try:
                result = hook()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                self._last_error = f"recovery_hook: {type(exc).__name__}: {exc}"
            return
        original = self._original_on_resubscribe
        if original is not None:
            try:
                result = original()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                self._last_error = f"resubscribe_hook: {type(exc).__name__}: {exc}"

    async def _reopen_once(self, *, force: bool = False) -> bool:
        ws = self._ws
        if ws is None:
            return False
        self.attach()
        lock = getattr(ws, "_recovery_lock", None)
        if lock is None or not hasattr(lock, "__aenter__"):
            lock = self._attempt_lock
        hook_called = {"value": False}

        async def pre_hook() -> None:
            hook_called["value"] = True
            await self._call_recovery_hook()

        async with lock:
            # Another path may have recovered while we waited (never for a
            # stream known to be deaf: it must be replaced).
            if not force and self._transport_healthy():
                if not hook_called["value"]:
                    await self._call_recovery_hook()
                return True
            try:
                cancel_keepalive = getattr(ws, "_cancel_keepalive", None)
                if callable(cancel_keepalive):
                    cancel_keepalive()
            except Exception:
                pass
            try:
                disconnect_stream = getattr(ws, "_disconnect_stream", None)
                if callable(disconnect_stream):
                    await disconnect_stream()
                else:
                    disconnect = getattr(ws, "disconnect", None)
                    if callable(disconnect):
                        await disconnect()
            except Exception:
                pass
            try:
                ws._subscription_id = None
            except Exception:
                pass
            try:
                ws._is_recovery_failed = False
            except Exception:
                pass
            try:
                if getattr(ws, "_use_rest_listen_key", False):
                    subscribe_rest = getattr(ws, "_subscribe_rest", None)
                    if not callable(subscribe_rest):
                        raise RuntimeError("REST listenKey reopen unavailable")
                    await subscribe_rest(pre_dispatch_hook=pre_hook)
                else:
                    api_client = getattr(ws, "_client", None)
                    if api_client is None or (
                        hasattr(api_client, "is_closed") and api_client.is_closed()
                    ):
                        await ws.connect()
                    await ws.session_logon()
                    await ws.subscribe_user_data_stream(pre_dispatch_hook=pre_hook)
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                try:
                    ws._is_recovery_failed = True
                except Exception:
                    pass
                try:
                    disconnect_stream = getattr(ws, "_disconnect_stream", None)
                    if callable(disconnect_stream):
                        await disconnect_stream()
                except Exception:
                    pass
                try:
                    ws._subscription_id = None
                except Exception:
                    pass
                return False
            if not hook_called["value"]:
                await pre_hook()
            return self._transport_healthy()

    async def poll_once(self, now: Optional[float] = None) -> dict[str, Any]:
        """One supervision step; safe to call from a loop task or a driver."""
        if not self._armed or self._stopped:
            return self.status()
        current = float(self._time_fn() if now is None else now)
        healthy = self._transport_healthy()
        deaf_down = str(self._down_reason or "").startswith("deaf_stream")
        if healthy and self._state == "alive":
            self._check_deaf(current)
            if self._state == "alive":
                return self.status()
            deaf_down = True
        elif healthy and self._state != "alive" and not deaf_down:
            # Recovered externally (adapter) or by our own reopen.
            was_reopening = self._state == "reopening"
            self._mark_alive(current)
            if not was_reopening:
                # Adapter recovered on its own: still ask for the read.
                await self._call_recovery_hook()
            return self.status()
        elif not healthy and self._state == "alive":
            self._enter_down(current, "stream_unavailable")

        if self._state == "down":
            if self._next_retry_at is not None and current < self._next_retry_at - 1e-9:
                return self.status()
            self._state = "reopening"
            try:
                ok = await asyncio.wait_for(
                    self._reopen_once(force=deaf_down), REOPEN_TIMEOUT_S,
                )
            except asyncio.TimeoutError:
                ok = False
                self._last_error = f"reopen timed out after {REOPEN_TIMEOUT_S:.0f} s"
                try:
                    self._ws._is_recovery_failed = True
                    self._ws._subscription_id = None
                except Exception:
                    pass
            self._attempts += 1
            self._episode_attempts += 1
            if ok and self._transport_healthy():
                self._mark_alive(current)
            else:
                failures = max(1, self._episode_attempts)
                delay = self._compute_delay_s(failures)
                self._state = "down"
                self._next_retry_at = current + delay
                if self._last_error is None:
                    self._last_error = "reopen_failed"
        return self.status()

    # ── observability ─────────────────────────────────────────────────────
    def status(self) -> dict[str, Any]:
        now_mono = float(self._time_fn())
        wall_now = float(self._wall_fn())
        state = self._state if self._armed else "down"
        alive = bool(self._armed and not self._stopped and state == "alive")
        next_in = None
        if self._armed and state == "down" and self._next_retry_at is not None:
            next_in = max(0.0, float(self._next_retry_at) - now_mono)
        return {
            "state": state,
            "alive": alive,
            "down_since_ms": (
                int(self._down_since_ms)
                if self._down_since_ms is not None else None
            ),
            "down_for_s": (
                max(0.0, (wall_now - float(self._down_since_ms)) / 1000.0)
                if self._down_since_ms is not None and not alive else 0.0
            ),
            "down_reason": self._down_reason,
            "attempts": int(self._attempts),
            "reconnects": int(self._reconnects),
            "deaf_reopens": int(self._deaf_reopens),
            "next_retry_in_s": next_in,
            "last_error": self._last_error,
            "deaf_proof_s": float(self._deaf_proof_s),
            "deaf_pending": len(self._rest_known),
            "last_message_ms": (
                int(self._last_message_ms)
                if self._last_message_ms is not None else None
            ),
        }

    snapshot = status


def _extract_client_order_ids(obj: Any) -> list[str]:
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key in ("c", "caid", "ci"):
                value = node.get(key)
                if isinstance(value, str) and value and len(value) <= 128:
                    if value not in found:
                        found.append(value)
            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                if isinstance(value, (dict, list)):
                    walk(value)

    if isinstance(obj, (dict, list)):
        walk(obj)
    return found


# Time the venue gets to send data for a stream after SUBSCRIBE was sent.
MARKET_DATA_WAIT_S = 5.0
MARKET_HOLD_REASON = "market_stream_resubscribing"


class MarketStreamResubscriber:
    """Repeat the SUBSCRIBE of a market client until every stream sends again.

    After a reconnect the library sends SUBSCRIBE once and only warns when the
    send fails; only the stream named in the URL comes back.  Entries are held
    from the reconnect until each stream has delivered a message.
    """

    def __init__(
        self,
        ws_client: Any,
        *,
        retry_s: float = 0.5,
        max_retry_s: float = MAX_RETRY_DELAY_S,
        data_wait_s: float = MARKET_DATA_WAIT_S,
    ) -> None:
        self._ws = ws_client
        self._retry_s = float(retry_s)
        self._max_retry_s = float(max_retry_s)
        self._data_wait_s = float(data_wait_s)
        self._pending: dict[int, set[str]] = {}
        self._generation: dict[int, int] = {}
        self._episodes = 0
        self._sends = 0
        deliver = ws_client._handler

        def watched(raw: bytes) -> Any:
            if self._pending:
                self._note(raw)
            return deliver(raw)

        # Set before connect: the socket keeps the handler it was built with.
        ws_client._handler = watched
        ws_client._resubscribe_client = self._resubscribe

    def _note(self, raw: bytes) -> None:
        try:
            stream = json.loads(raw).get("stream")
        except Exception:
            return
        for streams in self._pending.values():
            streams.discard(stream)

    def hold_reason(self) -> Optional[str]:
        return MARKET_HOLD_REASON if any(self._pending.values()) else None

    def status(self) -> dict[str, Any]:
        return {
            "pending": sorted(s for v in self._pending.values() for s in v),
            "episodes": self._episodes,
            "subscribe_attempts": self._sends,
        }

    async def _resubscribe(self, client_id: int, streams: list[str]) -> None:
        generation = self._generation.get(client_id, 0) + 1
        self._generation[client_id] = generation
        if not any(self._pending.values()):
            self._episodes += 1
        self._pending[client_id] = set(streams)
        delay = self._retry_s
        reported = False
        while self._generation.get(client_id) == generation:
            client = self._ws._clients.get(client_id)
            if client is None:  # disconnected on purpose
                self._pending.pop(client_id, None)
                return
            pending = self._pending.get(client_id)
            if not pending:
                break
            self._sends += 1
            try:
                await client.send_text(json.dumps(
                    self._ws._create_subscribe_msg(streams=sorted(pending)),
                ).encode())
                wait = self._data_wait_s
                error = f"no data {wait:.1f} s after SUBSCRIBE"
            except Exception as exc:
                wait = delay * (1.0 - JITTER_FRACTION * random.random())
                delay = min(self._max_retry_s, delay * 2)
                error = f"{type(exc).__name__}: {exc}"
            end = time.monotonic() + wait
            while self._pending.get(client_id) and time.monotonic() < end:
                await asyncio.sleep(min(0.05, wait))
            if self._pending.get(client_id) and not reported:
                reported = True
                logger.critical(
                    "[market_stream] market streams not subscribed since the "
                    "reconnect (%s): %s; entries held, trying until they are",
                    error, ", ".join(sorted(self._pending[client_id])),
                )
        if self._generation.get(client_id) == generation:
            self._pending.pop(client_id, None)
            if reported:
                logger.info(
                    "[market_stream] market streams flowing again (%d subscribe "
                    "attempt(s) so far)", self._sends,
                )
