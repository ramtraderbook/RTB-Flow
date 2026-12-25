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
from nautilus_trader.cache.cache import Cache
from nautilus_trader.common.component import LiveClock, MessageBus
from nautilus_trader.core.datetime import millis_to_nanos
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

# Captured before any compatibility patch so both the subclass and a patched
# stock instance call the real adapter implementations.
_BASE_HANDLE_ALGO_UPDATE = BinanceFuturesExecutionClient._handle_algo_update
_BASE_GENERATE_ORDER_FILLED = BinanceFuturesExecutionClient.generate_order_filled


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
        if order is None or not getattr(order, "is_open", False):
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
                        if current is not None and current.is_open:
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

    async def generate_order_status_report(self, command: Any) -> Any:
        report = await super().generate_order_status_report(command)
        if (
            report is not None
            and report.venue_position_id is None
            and not getattr(self, "_is_dual_side_position", False)
            and getattr(self, "use_position_ids", True)
        ):
            report.venue_position_id = PositionId(f"{report.instrument_id}-BOTH")
        return report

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
