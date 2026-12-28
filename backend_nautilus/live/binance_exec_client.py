"""Nautilus Binance futures execution client subclass for intrabar live sessions.

T11 (S20, X3c): Binance's ALGO_UPDATE FINISHED for a triggered STOP_MARKET can
arrive before the ORDER_TRADE_UPDATE trades of its actual order.  The stock
adapter immediately emits a synthetic ``ALGO-<id>`` fill for the missing
quantity (and, for a partial fill, cancels the order); when the real trades
arrive moments later they are booked again, doubling the stop fill.  The same
happens when the stop quantity is larger than the quantity the venue could
execute (reduce-only capped).

This subclass holds that synthetic FINISHED handling for up to one second of
exchange time so the real trades can arrive first.  If they do not, the
original handler runs and still books the missing fill once.  Once a synthetic
ALGO fill has been booked for an order, later real fills for that same order
are ignored (they describe the quantity already booked).  Nothing in
site-packages is modified.
"""
from __future__ import annotations

import asyncio
import math
import re
import time
from decimal import Decimal, InvalidOperation
from typing import Any

from nautilus_trader.adapters.binance.common.enums import (
    BinanceAccountType,
    BinanceEnvironment,
    BinanceKeyType,
    BinanceOrderStatus,
)
from nautilus_trader.adapters.binance.config import BinanceExecClientConfig
from nautilus_trader.adapters.binance.futures.execution import (
    BinanceFuturesExecutionClient,
)
from nautilus_trader.adapters.binance.factories import (
    BinanceLiveExecClientFactory,
    _resolve_environment,
    get_api_key,
    get_api_secret,
    get_cached_binance_futures_instrument_provider,
    get_cached_binance_http_client,
    get_ws_base_url,
)
from nautilus_trader.adapters.binance.http.error import (
    BinanceError,
    get_binance_error_code,
)
from nautilus_trader.cache.cache import Cache
from nautilus_trader.common.component import LiveClock, MessageBus
from nautilus_trader.core.datetime import millis_to_nanos
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.live.factories import LiveExecClientFactory
from nautilus_trader.model.identifiers import ClientOrderId, PositionId, Venue

SYNTHETIC_ALGO_HOLD_NS = 1_000_000_000  # 1 s of exchange time
# A server-time answer slower than this says little about the clock (its error
# is up to half the round trip) and the venue refuses signed requests of a clock
# further away than its 5 s receive window: such a measurement is ignored.
CLOCK_OFFSET_MAX_ROUND_TRIP_MS = 1_000
CLOCK_OFFSET_MAX_ABS_MS = 5_000.0
# A changed offset is adopted only when two measurements agree within this
# tolerance (a real clock jump is accepted at once, a stray answer is ignored).
CLOCK_OFFSET_AGREE_MS = 200.0
# T25/Z6: a transient lookup failure (server busy, rate limit, clock, 5xx,
# timeout, network) proves nothing about an order.  Retry it with exponential
# backoff; never publish an OrderRejected or terminal state from it.
LOOKUP_BACKOFF_BASE_MS = 1_000
LOOKUP_BACKOFF_MAX_MS = 30_000
_ABSENT_ORDER_CODES = (-2013, -2011)
# "Send status unknown; execution status unknown": the order may be live or filled.
_UNKNOWN_SUBMIT = re.compile(r"-100[67]\b")
ABSENCE_READ_MARGIN_MS = 1000.0


def age_ms(clock: Any) -> float:
    """The one clock that ages of orders, submit windows and pauses are read from.

    Live it is the OS monotonic clock: it always advances, and no wall or
    exchange clock jump moves it.  A session driven by another node clock
    (a test clock) is aged by that clock.
    """
    if isinstance(clock, LiveClock):
        return time.monotonic_ns() / 1_000_000.0
    return float(clock.timestamp_ms())


class RTBLookupTransientError(RuntimeError):
    """A transient venue lookup failure: no order state may change from it."""


def _is_authoritative_absence(exc: BaseException) -> bool:
    try:
        code = get_binance_error_code(exc)
        if code is not None and int(code.value) in _ABSENT_ORDER_CODES:
            return True
    except Exception:
        pass
    message = getattr(exc, "message", None)
    code = None
    if isinstance(message, dict):
        code = message.get("code")
    elif isinstance(message, str):
        import json as _json
        try:
            parsed = _json.loads(message)
            if isinstance(parsed, dict):
                code = parsed.get("code")
        except Exception:
            pass
    if code is None:
        code = getattr(exc, "code", None)
    try:
        return int(code) in _ABSENT_ORDER_CODES
    except (TypeError, ValueError):
        return "does not exist" in str(message).lower() or "unknown order" in str(message).lower()

# Captured before any compatibility patch so both the subclass and a patched
# stock instance call the real adapter implementations.
_BASE_HANDLE_ALGO_UPDATE = BinanceFuturesExecutionClient._handle_algo_update
_BASE_GENERATE_ORDER_FILLED = BinanceFuturesExecutionClient.generate_order_filled
_BASE_GENERATE_ORDER_REJECTED = BinanceFuturesExecutionClient.generate_order_rejected


class RTBBinanceFuturesExecutionClient(BinanceFuturesExecutionClient):
    """Real Binance futures client with single-booking of ALGO FINISHED fills."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._rtb_state_init()

    def _rtb_state_init(self) -> None:
        if not hasattr(self, "_rtb_held_finished"):
            self._rtb_held_finished: dict[str, tuple[int, Any, int, str]] = {}
        if not hasattr(self, "_rtb_finished_seq"):
            self._rtb_finished_seq = 0
        if not hasattr(self, "_rtb_algo_synthetic_booked"):
            self._rtb_algo_synthetic_booked: set[str] = set()
        if not hasattr(self, "_rtb_clock_offset_ms"):
            self._rtb_clock_offset_ms: float | None = None
        if not hasattr(self, "_rtb_lookup_state"):
            # key -> {"last": "ok"|"absent"|"unknown", "failures": int,
            # "next_ms": float, "last_error": str}
            self._rtb_lookup_state: dict[str, dict[str, Any]] = {}
        if not hasattr(self, "_rtb_submit_deadlines"):
            self._rtb_submit_deadlines = {}
            track = getattr(self, "_rtb_track_submit", None)
            methods = getattr(self, "_submit_order_method", None)
            if callable(track) and methods:
                for kind, submit in tuple(methods.items()):
                    self._submit_order_method[kind] = track(submit)
        if not getattr(self, "_rtb_ts_wrapped", False):
            self._rtb_ts_wrapped = True
            for attr in ("_http_account", "_futures_http_account"):
                account = getattr(self, attr, None)
                if account is not None:
                    self._rtb_wrap_account_timestamp(account)

    def _rtb_track_submit(self, submit: Any) -> Any:
        async def send(order, *args, **kwargs):
            # This wraps each real submit attempt, including adapter retries.
            # The same correction is used by the account's signed timestamp.
            cid = str(order.client_order_id)
            measured = self._rtb_clock_offset_ms
            margin_ms = ABSENCE_READ_MARGIN_MS
            if measured is None:
                # Unknown clock offset: wait as if it were the largest accepted.
                margin_ms += CLOCK_OFFSET_MAX_ABS_MS
            self._rtb_lookup_state.pop("c:" + cid, None)
            self._rtb_submit_deadlines[cid] = (
                age_ms(self._clock) + float(self._recv_window) + margin_ms
            )
            return await submit(order, *args, **kwargs)

        return send

    def _rtb_wrap_account_timestamp(self, account: Any) -> None:
        """Signed REST timestamps follow the measured exchange-clock offset.

        BinanceHttpClient measures the server clock once at connect and signs
        with the local clock for ever; a local clock jump beyond recvWindow
        (-1021) makes every signed lookup/cancel fail permanently.  Once the
        periodic measurement knows the offset, account requests use it.
        """
        if getattr(account, "_rtb_ts_wrapped", False):
            return
        original = getattr(account, "_timestamp", None)
        if not callable(original):
            return
        client = self

        def _timestamp() -> str:
            try:
                local = int(client._clock.timestamp_ms())
            except Exception:
                return original()
            offset = getattr(client, "_rtb_clock_offset_ms", None)
            if offset is None:
                return original()
            try:
                value = int(round(float(local) - float(offset)))
            except (TypeError, ValueError):
                return original()
            if not math.isfinite(float(value)):
                return original()
            return str(value)

        try:
            setattr(account, "_timestamp", _timestamp)
            setattr(account, "_rtb_ts_wrapped", True)
        except Exception:
            pass

    # ── X3c: hold synthetic ALGO FINISHED up to 1 s ──────────────────────
    def rtb_held_finished_ids(self) -> set[str]:
        return set(getattr(self, "_rtb_held_finished", {}))

    def rtb_synthetic_algo_booked_ids(self) -> set[str]:
        self._rtb_state_init()
        return set(self._rtb_algo_synthetic_booked)

    def rtb_clock_offset_ms(self) -> float | None:
        """Local wall clock minus exchange server time (ms), once connected."""
        self._rtb_state_init()
        return self._rtb_clock_offset_ms

    def _rtb_plausible_offset(self, server: Any, before: Any, after: Any) -> float | None:
        """Return a plausible local-minus-exchange offset, or None if unusable."""
        if server is None or before is None or after is None:
            return None
        if not 0 <= after - before <= CLOCK_OFFSET_MAX_ROUND_TRIP_MS:
            return None
        try:
            offset = (before + after) / 2.0 - float(server)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(offset) or abs(offset) > CLOCK_OFFSET_MAX_ABS_MS:
            return None
        return offset

    def _rtb_note_server_time(self, server: Any, before: Any, after: Any) -> bool:
        """Accept one server-time answer; a slow or impossible one is ignored."""
        offset = self._rtb_plausible_offset(server, before, after)
        if offset is None:
            return False
        self._rtb_clock_offset_ms = offset
        return True

    async def _rtb_measure_offset(self) -> float | None:
        self._rtb_state_init()
        try:
            before = int(self._clock.timestamp_ms())
            server = await self._http_market.request_server_time()
            after = int(self._clock.timestamp_ms())
        except Exception:
            return None
        return self._rtb_plausible_offset(server, before, after)

    async def rtb_refresh_clock_offset(self) -> bool:
        """Measure the clock again (weight 1): it can jump or drift in a session."""
        first = await self._rtb_measure_offset()
        if first is None:
            return False
        current = self._rtb_clock_offset_ms
        if current is not None and abs(first - current) > CLOCK_OFFSET_AGREE_MS:
            # A single answer can be plausible and wrong: adopt a change only
            # when two measurements in a row agree.
            second = await self._rtb_measure_offset()
            if second is None or abs(second - first) > CLOCK_OFFSET_AGREE_MS:
                return False
            self._rtb_clock_offset_ms = (first + second) / 2.0
            return True
        self._rtb_clock_offset_ms = first
        return True

    async def _connect(self) -> None:
        self._rtb_state_init()
        market = getattr(self, "_http_market", None)
        original = (
            getattr(market, "request_server_time", None)
            if market is not None else None
        )
        if callable(original):
            async def _rtb_request_server_time():
                try:
                    before = int(self._clock.timestamp_ms())
                except Exception:
                    before = None
                server = await original()
                try:
                    after = int(self._clock.timestamp_ms())
                except Exception:
                    after = None
                if self._rtb_note_server_time(server, before, after):
                    self._log.info(
                        f"Exchange clock offset {self._rtb_clock_offset_ms:.0f} ms "
                        "(local minus Binance server time); data delays are "
                        "measured against the exchange clock"
                    )
                return server

            try:
                market.request_server_time = _rtb_request_server_time
            except Exception:
                original = None
        try:
            await super()._connect()
        finally:
            if original is not None:
                try:
                    market.request_server_time = original
                except Exception:
                    pass

    @staticmethod
    def _finished_needs_hold(order_data: Any, order: Any) -> bool:
        if order is None or getattr(order, "is_closed", False):
            return False
        aq = getattr(order_data, "aq", None)
        if not aq or str(aq) == "0":
            return False
        ap = getattr(order_data, "ap", None)
        if not ap or str(ap) == "0":
            return False
        try:
            executed = Decimal(str(aq))
            local = Decimal(str(getattr(order, "filled_qty", 0) or 0))
        except (InvalidOperation, TypeError, ValueError):
            return False
        return executed > local

    def _handle_algo_update(self, raw: bytes) -> None:
        self._rtb_state_init()
        try:
            algo_update = self._decoder_futures_algo_update.decode(raw)
        except Exception:
            _BASE_HANDLE_ALGO_UPDATE(self, raw)
            return
        order_data = algo_update.o
        caid = str(getattr(order_data, "caid", "") or "")
        if caid.startswith("RTBNET-"):
            net = getattr(self, "rtb_position_net", None)
            handler = getattr(net, "on_algo_update", None) if net is not None else None
            if callable(handler):
                try:
                    handler(order_data, millis_to_nanos(algo_update.T))
                except Exception as exc:  # pragma: no cover - defensive live guard
                    self._log.warning(
                        f"PositionNet ALGO_UPDATE handler failed for {caid}: {exc}",
                    )
            return
        if order_data.X == BinanceOrderStatus.FINISHED and order_data.caid:
            cid = ClientOrderId(order_data.caid)
            order = self._cache.order(cid)
            if self._finished_needs_hold(order_data, order):
                ts_event = millis_to_nanos(algo_update.T)
                self._rtb_finished_seq += 1
                token = self._rtb_finished_seq
                key = str(order_data.caid)
                self._rtb_held_finished[key] = (token, order_data, ts_event, cid)
                now_ns = int(self._clock.timestamp_ns())
                due_ns = max(ts_event + SYNTHETIC_ALGO_HOLD_NS, now_ns + 1)
                timer_name = f"rtb-algo-finished-{key}-{token}"

                def release(*_args: Any, _key: str = key, _token: int = token) -> None:
                    entry = self._rtb_held_finished.get(_key)
                    if entry is None or entry[0] != _token:
                        return
                    self._rtb_held_finished.pop(_key, None)
                    _, data, event_ns, order_cid = entry
                    try:
                        current = self._cache.order(order_cid)
                        if current is not None and not current.is_closed:
                            data.handle_algo_update(self, event_ns)
                    except Exception as exc:  # pragma: no cover - defensive live guard
                        self._log.exception(
                            f"Deferred ALGO FINISHED handler failed for {order_cid}: {exc}",
                        )

                def schedule_release(*_args: Any, _release=release) -> None:
                    try:
                        self._loop.call_soon_threadsafe(_release)
                    except RuntimeError:
                        pass

                try:
                    self._clock.set_time_alert_ns(timer_name, due_ns, schedule_release)
                    return
                except Exception:
                    self._rtb_held_finished.pop(key, None)
        _BASE_HANDLE_ALGO_UPDATE(self, raw)

    async def _reconcile_after_resubscribe(self) -> None:
        # No full mass status: it races with trading and asks trades twice.
        request = getattr(self, "rtb_request_read", None)
        if callable(request):
            request()

    def _rtb_clock_ms(self) -> float:
        try:
            return float(self._clock.timestamp_ms())
        except Exception:
            return 0.0

    @staticmethod
    def _lookup_key(command: Any) -> str | None:
        cid = getattr(command, "client_order_id", None)
        if cid is not None:
            text = str(getattr(cid, "value", cid))
            if text and text != "None":
                return "c:" + text
        vid = getattr(command, "venue_order_id", None)
        if vid is not None:
            text = str(getattr(vid, "value", vid))
            if text and text != "None":
                return "v:" + text
        return None

    def rtb_lookup_authority(self, key: Any) -> str | None:
        """Last answer authority for an order lookup key (cid text or v:<id>)."""
        self._rtb_state_init()
        text = str(getattr(key, "value", key) or "")
        state = self._rtb_lookup_state.get("c:" + text)
        if state is None:
            state = self._rtb_lookup_state.get("v:" + text)
        return state.get("last") if isinstance(state, dict) else None

    def _rtb_note_lookup(
        self, key: str | None, now_ms: float, last: str, error: Any = None,
    ) -> None:
        if not key:
            return
        self._rtb_state_init()
        state = self._rtb_lookup_state.setdefault(key, {})
        state["last"] = last
        if last == "unknown":
            failures = int(state.get("failures", 0) or 0) + 1
            state["failures"] = failures
            delay = min(
                LOOKUP_BACKOFF_MAX_MS,
                LOOKUP_BACKOFF_BASE_MS * (2 ** min(failures - 1, 5)),
            )
            state["next_ms"] = float(now_ms) + float(delay)
            state["last_error"] = str(error)[:160] if error is not None else ""
            if failures == 1 or failures % 5 == 0:
                self._log.warning(
                    f"Order status lookup {key} unavailable ({state['last_error']}); "
                    f"no terminal state published; retry in {int(delay)} ms"
                )
        else:
            state["failures"] = 0
            state["next_ms"] = None
            state["last_error"] = None

    async def _rtb_parse_normal_report(self, command: Any) -> tuple[Any, str]:
        cid_obj = getattr(command, "client_order_id", None)
        vid_obj = getattr(command, "venue_order_id", None)
        if vid_obj is not None:
            binance_order = await self._http_account.query_order(
                symbol=command.instrument_id.symbol.value,
                order_id=int(vid_obj.value),
            )
        else:
            binance_order = await self._http_account.query_order(
                symbol=command.instrument_id.symbol.value,
                orig_client_order_id=(
                    cid_obj.value if cid_obj is not None else None
                ),
            )
        if not binance_order or (
            getattr(binance_order, "origQty", None)
            and Decimal(binance_order.origQty) == 0
        ):
            return None, "absent"
        report = binance_order.parse_to_order_status_report(
            account_id=self.account_id,
            instrument_id=self._get_cached_instrument_id(binance_order.symbol),
            report_id=UUID4(),
            enum_parser=self._enum_parser,
            treat_expired_as_canceled=self._treat_expired_as_canceled,
            ts_init=self._clock.timestamp_ns(),
        )
        return report, "ok"

    async def generate_order_status_report(self, command: Any) -> Any:
        """Authoritative-only order status lookup (T25/Z6).

        A real report or the venue's -2013/-2011 answer may change order state.
        Any other failure (server busy -1008, disconnected -1001, rate limit
        -1003, clock -1021, 5xx, timeout, network) proves nothing: it is
        retried with backoff and never becomes an OrderRejected or terminal
        state.  Binance algo stops are tried after the normal endpoint, as the
        stock futures adapter does.
        """
        self._rtb_state_init()
        cid_obj = getattr(command, "client_order_id", None)
        vid_obj = getattr(command, "venue_order_id", None)
        if cid_obj is None and vid_obj is None:
            return None
        key = self._lookup_key(command)
        # Sampled BEFORE either endpoint, not when a slow answer gets back.
        now_ms = age_ms(self._clock)
        state = self._rtb_lookup_state.get(key) if key else None
        if (
            isinstance(state, dict)
            and state.get("next_ms") is not None
            and now_ms < float(state["next_ms"])
        ):
            raise RTBLookupTransientError(
                f"order status lookup backing off for {key} "
                f"(next in {int(float(state['next_ms']) - now_ms)} ms)"
            )
        report = None
        authoritative = False
        transient_error: BaseException | None = None
        # 1) Normal order endpoint.
        try:
            report, status = await self._rtb_parse_normal_report(command)
            if status == "ok":
                authoritative = True
            else:
                authoritative = True  # venue answered: no such normal order yet
        except (BinanceError, OSError, TimeoutError, asyncio.TimeoutError) as exc:
            if _is_authoritative_absence(exc):
                authoritative = True
            else:
                transient_error = exc
        if report is not None:
            self._rtb_note_lookup(key, now_ms, "ok")
            if (
                report.venue_position_id is None
                and not getattr(self, "_is_dual_side_position", False)
                and getattr(self, "use_position_ids", True)
            ):
                report.venue_position_id = PositionId(f"{report.instrument_id}-BOTH")
            return report
        # 2) Algo order endpoint (stops): a real status wins even if the normal
        # endpoint failed; only the arena's own answer can prove absence.
        try:
            algo_order = await self._futures_http_account.query_algo_order(
                algo_id=int(vid_obj.value) if vid_obj is not None else None,
                client_algo_id=cid_obj.value if cid_obj is not None else None,
            )
        except (BinanceError, OSError, TimeoutError, asyncio.TimeoutError) as exc:
            if _is_authoritative_absence(exc):
                algo_order = None
                algo_absent = True
            else:
                algo_order = None
                algo_absent = False
                if transient_error is None:
                    transient_error = exc
        except Exception as exc:
            # Non-network exceptions (e.g. a caller's explicit lookup stop)
            # propagate: they must not be confused with a venue answer.
            raise
        else:
            algo_absent = algo_order is None
        if algo_order is not None:
            try:
                report = algo_order.parse_to_order_status_report(
                    account_id=self.account_id,
                    instrument_id=self._get_cached_instrument_id(algo_order.symbol),
                    report_id=UUID4(),
                    enum_parser=self._futures_enum_parser,
                    ts_init=self._clock.timestamp_ns(),
                )
            except ValueError as exc:
                self._rtb_note_lookup(key, now_ms, "unknown", exc)
                raise RTBLookupTransientError(
                    f"cannot parse algo order status for {key}: {exc}"
                ) from exc
            self._rtb_note_lookup(key, now_ms, "ok")
            if (
                report.venue_position_id is None
                and not getattr(self, "_is_dual_side_position", False)
                and getattr(self, "use_position_ids", True)
            ):
                report.venue_position_id = PositionId(f"{report.instrument_id}-BOTH")
            return report
        if transient_error is not None:
            self._rtb_note_lookup(key, now_ms, "unknown", transient_error)
            raise RTBLookupTransientError(
                f"order status lookup failed for {key}: {transient_error}"
            ) from transient_error
        if authoritative and algo_absent:
            deadline = self._rtb_submit_deadlines.get(str(cid_obj))
            if deadline is not None and now_ms < deadline:
                self._rtb_note_lookup(key, now_ms, "unknown", "submit window open")
                state = self._rtb_lookup_state[key]
                state["next_ms"] = min(state["next_ms"], deadline)
                raise RTBLookupTransientError(f"submit window open for {key}")
            self._rtb_note_lookup(key, now_ms, "absent")
            return None
        # Should not be reached; treat as unknown rather than absence.
        self._rtb_note_lookup(key, now_ms, "unknown", "no authoritative answer")
        raise RTBLookupTransientError(
            f"order status lookup incomplete for {key}"
        )

    def generate_order_rejected(
        self, strategy_id: Any, instrument_id: Any, client_order_id: Any,
        reason: str, ts_event: int, due_post_only: bool = False,
    ) -> None:
        """An entry whose submit has no known outcome is asked, not rejected."""
        note = getattr(self, "rtb_note_unknown_submit", None)
        if note is not None and _UNKNOWN_SUBMIT.search(str(reason)):
            order = self._cache.order(client_order_id)
            # A post-only (maker) entry has its own guard and timed proof.
            if order is not None and (
                order.is_reduce_only or not getattr(order, "is_post_only", False)
            ):
                self._log.warning(
                    f"Submit of {client_order_id} has an unknown outcome "
                    f"({reason}); asking the venue instead of rejecting it",
                )
                note(client_order_id)
                return
        _BASE_GENERATE_ORDER_REJECTED(
            self, strategy_id, instrument_id, client_order_id, reason,
            ts_event, due_post_only,
        )

    def generate_order_filled(self, *args: Any, **kwargs: Any) -> None:
        self._rtb_state_init()
        cid = kwargs.get("client_order_id")
        if cid is None and len(args) >= 3:
            cid = args[2]
        trade_id = kwargs.get("trade_id")
        if trade_id is None and len(args) >= 6:
            trade_id = args[5]
        cid_text = str(cid) if cid is not None else None
        trade_text = str(trade_id) if trade_id is not None else ""
        if cid_text:
            if trade_text.startswith("ALGO-"):
                self._rtb_algo_synthetic_booked.add(cid_text)
            elif cid_text in self._rtb_algo_synthetic_booked:
                self._log.debug(
                    f"Ignoring later real fill {trade_text} for {cid_text}: "
                    "its synthetic ALGO fill was already booked",
                )
                return
        _BASE_GENERATE_ORDER_FILLED(self, *args, **kwargs)


class RTBBinanceExecClientFactory(LiveExecClientFactory):
    """Factories using RTBBinanceFuturesExecutionClient for futures accounts."""

    @staticmethod
    def create(
        loop: asyncio.AbstractEventLoop,
        name: str,
        config: BinanceExecClientConfig,
        msgbus: MessageBus,
        cache: Cache,
        clock: LiveClock,
    ) -> Any:
        if config.key_type == BinanceKeyType.RSA:
            raise ValueError(
                "RSA keys are not supported for Binance execution clients. "
                "Use Ed25519 or HMAC keys instead.",
            )
        if not config.account_type.is_futures:
            return BinanceLiveExecClientFactory.create(
                loop=loop, name=name, config=config, msgbus=msgbus,
                cache=cache, clock=clock,
            )
        environment = _resolve_environment(config.environment)
        api_key = config.api_key or get_api_key(config.account_type, environment)
        api_secret = config.api_secret or get_api_secret(config.account_type, environment)
        client = get_cached_binance_http_client(
            clock=clock,
            account_type=config.account_type,
            api_key=api_key,
            api_secret=api_secret,
            key_type=config.key_type,
            base_url=config.base_url_http,
            environment=environment,
            is_us=config.us,
            proxy_url=config.proxy_url,
        )
        default_base_url_ws = get_ws_base_url(
            account_type=config.account_type,
            environment=environment,
            is_us=config.us,
        )
        provider = get_cached_binance_futures_instrument_provider(
            client=client,
            clock=clock,
            account_type=config.account_type,
            config=config.instrument_provider,
            venue=config.venue,
        )
        return RTBBinanceFuturesExecutionClient(
            loop=loop,
            client=client,
            msgbus=msgbus,
            cache=cache,
            clock=clock,
            instrument_provider=provider,
            base_url_ws=config.base_url_ws or default_base_url_ws,
            account_type=config.account_type,
            name=name,
            config=config,
            environment=environment,
            api_key=api_key,
            api_secret=api_secret,
        )


def install_stock_futures_authoritative_lookup(client: Any) -> bool:
    """Give a stock-factory futures client the T25 authoritative lookup only.

    The stock ``generate_order_status_report`` emits OrderRejected after three
    transient failures (-1008/-1003/5xx/timeouts) and deletes its counter,
    which can mark a filled/live order rejected and leave the position unseen.
    This binds only the lookup methods of the RTB subclass onto the instance;
    entry/exit order submission and fills of the stock client are untouched.
    """
    if not isinstance(client, BinanceFuturesExecutionClient) or isinstance(
        client, RTBBinanceFuturesExecutionClient,
    ):
        return False
    if getattr(client, "_rtb_authoritative_lookup", False):
        return True
    names = (
        "_rtb_state_init", "_rtb_wrap_account_timestamp", "_rtb_clock_ms",
        "_rtb_track_submit", "rtb_lookup_authority", "_rtb_note_lookup",
        "_rtb_parse_normal_report", "generate_order_status_report",
        "rtb_refresh_clock_offset", "rtb_clock_offset_ms",
        "_rtb_measure_offset", "_rtb_plausible_offset",
        "generate_order_rejected",
    )
    try:
        for name in names:
            method = getattr(RTBBinanceFuturesExecutionClient, name)
            setattr(client, name, method.__get__(client, type(client)))
        client._lookup_key = RTBBinanceFuturesExecutionClient._lookup_key
        client._rtb_state_init()
        client._rtb_authoritative_lookup = True
    except Exception:
        return False
    return True


def patch_stock_binance_futures_client() -> None:
    """Compatibility for old test doubles that bind the stock class directly.

    The production runner and the suite double use
    ``RTBBinanceFuturesExecutionClient``.  Older harnesses import the stock
    class before importing ``backend_nautilus``; assigning these two isolated
    methods onto the already-bound class object keeps their behaviour equal to
    the subclass without touching site-packages.
    """
    if (
        BinanceFuturesExecutionClient._handle_algo_update
        is RTBBinanceFuturesExecutionClient._handle_algo_update
        and BinanceFuturesExecutionClient.generate_order_filled
        is RTBBinanceFuturesExecutionClient.generate_order_filled
    ):
        return
    BinanceFuturesExecutionClient._rtb_state_init = (
        RTBBinanceFuturesExecutionClient._rtb_state_init
    )
    BinanceFuturesExecutionClient._handle_algo_update = (
        RTBBinanceFuturesExecutionClient._handle_algo_update
    )
    BinanceFuturesExecutionClient.generate_order_filled = (
        RTBBinanceFuturesExecutionClient.generate_order_filled
    )
    BinanceFuturesExecutionClient.rtb_held_finished_ids = (
        RTBBinanceFuturesExecutionClient.rtb_held_finished_ids
    )
