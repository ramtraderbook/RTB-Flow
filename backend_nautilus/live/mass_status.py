"""Periodic full execution mass status for intrabar sessions on a real venue.

Why this exists (T10, S6/S12)
------------------------------
On a real venue a stop's fill or cancel report can be lost (user-stream gap,
listen-key rotation).  Nautilus' own open-order check with
``open_check_open_only=True`` never resolves missing orders (L43), and
``open_check_open_only=False`` reconciles them through single-order queries
that mis-handle Binance algo stops (leaves orphans after a silent stream).
The Binance adapter already builds a full ``ExecutionMassStatus`` on
resubscribe (``_reconcile_after_resubscribe``); this module repeats that same
route periodically, without waiting for a reconnect, only for intrabar
sessions on a real venue.

Completeness (fail-closed)
--------------------------
The Binance report generators swallow ``BinanceError`` into ``[]``
(``generate_order_status_reports`` / ``generate_fill_reports`` /
``generate_position_status_reports`` catch ``BinanceError`` and return an
empty list, and the futures algo query logs a warning and returns partial
reports).  A mass status built from such a partial answer would mark a live
stop as gone or invent an inferred fill.  Every HTTP query executed during a
pass is therefore observed; if any of them raised, or the three report lists
were not all produced, the mass status is discarded and **nothing** is
reconciled.

Request weight (bounded against Binance's 2,400 requests/minute IP budget)
-------------------------------------------------------------------------
The pass is instrument-scoped (``GenerateOrderStatusReports``,
``GenerateFillReports`` and ``GeneratePositionStatusReports`` carry the
session instrument id), so the open-order endpoints are called with
``symbol=...``.  Worst case per pass (at most 12 HTTP queries; the adapter
queries both the cache's Nautilus symbol and the venue symbol, so the
per-symbol endpoints can be hit twice):

    3 x /fapi/v2/positionRisk        (weight 5 each)     = 15
    1 x /fapi/v1/openOrders          (symbol, weight 1)  = 1
    2 x /fapi/v1/allOrders           (weight 5 each)     = 10
    1 x /fapi/v1/openAlgoOrders      (symbol, <= 5)      = 5
    2 x /fapi/v1/allAlgoOrders       (weight <= 5 each)  = 10
    2 x /fapi/v1/userTrades          (weight 5 each)     = 10
    -------------------------------------------------------------
    bound per pass                                       = 60

With ``MASS_STATUS_INTERVAL_S = 30`` (flat) that is 120 weight/min (5 % of
2,400/min); with ``MASS_STATUS_EXPOSURE_INTERVAL_S = 10`` while a position
or a late-entry corrective slice is exposed it is 360 weight/min (15 %).
The unscoped ``generate_mass_status(lookback_mins=None)`` omits ``symbol`` on
the open endpoints (weight 40 each) and would cost ~115/pass (690/min at
10 s); the scoping is what makes the shorter exposure interval affordable.
The old 5 s unscoped open-order check alone cost 500-960 weight/min.

Cadence and overlap
-------------------
Cadence is exchange event time supplied by the strategy's own tick handlers
(never wall clock).  A pass runs at most every 30 s, or every 10 s while the
session is exposed.  A pass and the adapter's reconnect reconciliation
(``client.generate_mass_status``) are serialized by one ``asyncio.Lock``
installed around that adapter method: never two mass statuses at once.  The
pass never blocks the event loop (only awaits the adapter's async queries);
the reconciliation itself is synchronous on the event-loop thread.

Public API only, except one isolated access: the completeness observer
replaces the adapter's private ``_http_account`` / ``_futures_http_account``
attributes with a transparent proxy for the duration of the pass.  That
access lives in ``query_accounts``; a test fails if Nautilus changes those
attribute names.  The engine entry point is the public
``LiveExecutionEngine.reconcile_execution_mass_status``.
"""
from __future__ import annotations

import asyncio
import logging
import math
from contextlib import contextmanager
from typing import Any, Optional

from nautilus_trader.core.uuid import UUID4
from nautilus_trader.execution.messages import (
    GenerateFillReports,
    GenerateOrderStatusReports,
    GeneratePositionStatusReports,
)
from nautilus_trader.execution.reports import ExecutionMassStatus

logger = logging.getLogger("backend_nautilus.live.mass_status")

# Cadence on exchange event time (milliseconds come from the tick timestamp).
MASS_STATUS_INTERVAL_S = 30.0
MASS_STATUS_EXPOSURE_INTERVAL_S = 10.0

# Bounded request weight: see module docstring for the per-endpoint table.
MASS_STATUS_WEIGHT_BOUND_PER_PASS = 60.0
BINANCE_FUTURES_REQUEST_WEIGHT_PER_MINUTE = 2400.0
MASS_STATUS_MAX_QUERIES_PER_PASS = 12

# Nautilus adapter private attributes holding the HTTP account objects used by
# the report generators.  Isolated here so a Nautilus rename fails one test.
_HTTP_ACCOUNT_ATTRIBUTES = ("_http_account", "_futures_http_account")


def worst_case_requests_per_minute(interval_s: float) -> float:
    """Worst-case Binance request weight per minute for one cadence."""
    interval = float(interval_s)
    if not math.isfinite(interval) or interval <= 0.0:
        raise ValueError("interval_s must be positive")
    return MASS_STATUS_WEIGHT_BOUND_PER_PASS * (60.0 / interval)


def query_accounts(client: Any) -> list[Any]:
    """Return the adapter's HTTP account objects (the only private access).

    The Binance report generators call ``self._http_account`` /
    ``self._futures_http_account``.  A Nautilus upgrade that renames either
    attribute makes this return fewer objects and breaks the completeness
    observer; ``test_t10_live_mass_status`` asserts both are present on the
    real Binance client.
    """
    accounts: list[Any] = []
    seen: set[int] = set()
    for name in _HTTP_ACCOUNT_ATTRIBUTES:
        account = getattr(client, name, None)
        if account is None or id(account) in seen:
            continue
        seen.add(id(account))
        accounts.append(account)
    return accounts


class _QueryFailureProxy:
    """Transparent proxy recording exceptions raised by any ``query_*`` call."""

    def __init__(self, target: Any, failures: list[BaseException]) -> None:
        object.__setattr__(self, "_t10_target", target)
        object.__setattr__(self, "_t10_failures", failures)

    def __getattr__(self, name: str) -> Any:
        attr = getattr(object.__getattribute__(self, "_t10_target"), name)
        if not callable(attr) or not name.startswith("query_"):
            return attr
        failures = object.__getattribute__(self, "_t10_failures")

        def recorded(*args: Any, **kwargs: Any) -> Any:
            try:
                result = attr(*args, **kwargs)
            except Exception as exc:  # the adapter may swallow this
                failures.append(exc)
                raise
            if asyncio.iscoroutine(result) or hasattr(result, "__await__"):
                async def awaited() -> Any:
                    try:
                        return await result
                    except Exception as exc:
                        failures.append(exc)
                        raise
                return awaited()
            return result

        return recorded

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(object.__getattribute__(self, "_t10_target"), name, value)


@contextmanager
def _record_query_failures(client: Any):
    """Observe every exception of the adapter's HTTP query calls in a pass."""
    failures: list[BaseException] = []
    originals: list[tuple[str, Any]] = []
    accounts = query_accounts(client)
    for name in _HTTP_ACCOUNT_ATTRIBUTES:
        account = getattr(client, name, None)
        if account is None or not any(account is a for a in accounts):
            continue
        originals.append((name, account))
        setattr(client, name, _QueryFailureProxy(account, failures))
    try:
        yield failures
    finally:
        for name, account in originals:
            try:
                setattr(client, name, account)
            except Exception:  # pragma: no cover - attribute always writable
                pass


def _serialise_generate_mass_status(client: Any, lock: asyncio.Lock):
    """Serialize the adapter's own (reconnect) mass status with our passes."""
    original = client.generate_mass_status

    async def generate_mass_status_serialized(lookback_mins: Optional[int] = None) -> Any:
        async with lock:
            return await original(lookback_mins=lookback_mins)

    client.generate_mass_status = generate_mass_status_serialized

    def restore() -> None:
        try:
            client.generate_mass_status = original
        except Exception:  # pragma: no cover
            pass

    return restore


async def build_execution_mass_status(
    client: Any, instrument_id: Any, ts_ns: int,
) -> Optional[ExecutionMassStatus]:
    """Build a complete, instrument-scoped ``ExecutionMassStatus`` from the adapter.

    Returns ``None`` when any of the three report generators did not return a
    list.  Query failures swallowed by the adapter are recorded by
    ``_record_query_failures`` in the caller, not here.
    """
    mass_status = ExecutionMassStatus(
        client_id=client.id,
        account_id=client.account_id,
        venue=client.venue,
        report_id=UUID4(),
        ts_init=ts_ns,
    )
    order_command = GenerateOrderStatusReports(
        instrument_id=instrument_id,
        start=None,
        end=None,
        open_only=False,
        command_id=UUID4(),
        ts_init=ts_ns,
    )
    fill_command = GenerateFillReports(
        instrument_id=instrument_id,
        start=None,
        end=None,
        venue_order_id=None,
        command_id=UUID4(),
        ts_init=ts_ns,
    )
    position_command = GeneratePositionStatusReports(
        instrument_id=instrument_id,
        start=None,
        end=None,
        command_id=UUID4(),
        ts_init=ts_ns,
    )
    reports = await asyncio.gather(
        client.generate_order_status_reports(order_command),
        client.generate_fill_reports(fill_command),
        client.generate_position_status_reports(position_command),
    )
    order_reports, fill_reports, position_reports = reports
    if order_reports is None or fill_reports is None or position_reports is None:
        return None
    mass_status.add_order_reports(list(order_reports))
    mass_status.add_fill_reports(list(fill_reports))
    mass_status.add_position_reports(list(position_reports))
    return mass_status


class PeriodicMassStatusReconciler:
    """Periodic full execution mass status for one intrabar real-venue session."""

    def __init__(
        self,
        strategy: Any,
        engine: Any,
        client: Any,
        *,
        loop: Any,
        instrument_id: Any,
        interval_s: float = MASS_STATUS_INTERVAL_S,
        exposure_interval_s: float = MASS_STATUS_EXPOSURE_INTERVAL_S,
    ) -> None:
        self._strategy = strategy
        self._engine = engine
        self._client = client
        self._loop = loop
        self._instrument_id = instrument_id
        self._interval_ms = float(interval_s) * 1000.0
        self._exposure_interval_ms = float(exposure_interval_s) * 1000.0
        self._lock = asyncio.Lock()
        self._restore_generate = _serialise_generate_mass_status(client, self._lock)
        self._in_flight = False
        self._last_attempt_ms: Optional[float] = None
        self._last_ts_ms: Optional[float] = None
        self._last_result: Optional[str] = None
        self._count = 0
        self._repaired_count = 0
        self._last_repaired_ts_ms: Optional[float] = None
        self._busy_skips = 0
        self._tasks: set = set()

    # ── cadence (exchange event time) ─────────────────────────────────────
    def interval_ms(self, exposed: bool) -> float:
        return self._exposure_interval_ms if exposed else self._interval_ms

    def poll(self, now_ms: float, *, exposed: bool = False) -> None:
        """Schedule a pass when the exchange clock reaches the next cadence."""
        try:
            now = float(now_ms)
        except (TypeError, ValueError):
            return
        if not math.isfinite(now) or now <= 0.0 or self._in_flight:
            return
        if self._last_attempt_ms is None:
            self._last_attempt_ms = now
            return
        if now - self._last_attempt_ms < self.interval_ms(exposed) - 1e-9:
            return
        if self._lock.locked():
            # The adapter's own reconnect reconciliation is running.
            self._last_attempt_ms = now
            self._busy_skips += 1
            return
        self._last_attempt_ms = now
        self._in_flight = True
        try:
            task = self._loop.create_task(self._run_pass(now))
        except Exception:
            self._in_flight = False
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ── one pass ──────────────────────────────────────────────────────────
    async def _run_pass(self, now_ms: float) -> None:
        result = "failed"
        try:
            if self._lock.locked():
                result = "busy"
                self._busy_skips += 1
                return
            await self._lock.acquire()
            try:
                self._last_ts_ms = now_ms
                mass_status, failures = await self._build(int(now_ms * 1_000_000))
                if failures:
                    result = "incomplete"
                    logger.debug(
                        "[live] periodic execution mass status discarded: %d query "
                        "failure(s) during the pass (%s); nothing reconciled",
                        len(failures), failures[0],
                    )
                    return
                if mass_status is None:
                    result = "incomplete"
                    logger.debug(
                        "[live] periodic execution mass status discarded: report "
                        "generators returned no complete report; nothing reconciled",
                    )
                    return
                before = self._state_signature()
                self._engine.reconcile_execution_mass_status(mass_status)
                after = self._state_signature()
                repaired = (
                    before is not None and after is not None and before != after
                )
                if repaired:
                    result = "repaired"
                    self._repaired_count += 1
                    self._last_repaired_ts_ms = now_ms
                    logger.warning(
                        "[live] periodic execution mass status repaired execution "
                        "state (orders/position changed): %s -> %s",
                        before, after,
                    )
                else:
                    result = "unchanged"
            finally:
                self._lock.release()
        except Exception as exc:
            result = "failed"
            logger.error(
                "[live] periodic execution mass status pass failed: %s: %s",
                type(exc).__name__, exc,
            )
        finally:
            self._count += 1
            self._last_result = result
            self._in_flight = False

    async def _build(self, ts_ns: int) -> tuple[Optional[ExecutionMassStatus], list]:
        failures: list[BaseException] = []
        mass_status: Optional[ExecutionMassStatus] = None
        with _record_query_failures(self._client) as failures:
            try:
                mass_status = await build_execution_mass_status(
                    self._client, self._instrument_id, ts_ns,
                )
            except Exception as exc:
                failures.append(exc)
        return mass_status, failures

    # ── repair detection (strategy-owned order/position state only) ──────
    def _state_signature(self) -> Optional[tuple]:
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return None
        try:
            orders = tuple(sorted(
                (
                    str(order.client_order_id),
                    str(order.status),
                    str(order.filled_qty),
                    str(order.leaves_qty),
                )
                for order in (cache.orders(instrument_id=self._instrument_id) or [])
                if str(getattr(order, "strategy_id", "")) != "EXTERNAL"
            ))
            portfolio = getattr(self._strategy, "portfolio", None)
            net = None
            if portfolio is not None:
                value = float(portfolio.net_position(self._instrument_id))
                if math.isfinite(value):
                    net = round(value, 9)
            return orders, net
        except Exception:
            return None

    # ── observability ─────────────────────────────────────────────────────
    def status(self) -> dict[str, Any]:
        return {
            "last_ts": self._last_ts_ms,
            "result": self._last_result,
            "count": self._count,
            "repaired_count": self._repaired_count,
            "last_repaired_ts": self._last_repaired_ts_ms,
            "busy_skips": self._busy_skips,
            "interval_s": self._interval_ms / 1000.0,
            "exposure_interval_s": self._exposure_interval_ms / 1000.0,
        }

    def close(self) -> None:
        """Restore the adapter method and cancel any pass still in flight."""
        self._restore_generate()
        for task in list(self._tasks):
            if not task.done():
                task.cancel()


def install_periodic_mass_status(
    strategy: Any,
    engine: Any,
    client: Any,
    *,
    loop: Any,
    instrument_id: Any,
    interval_s: float = MASS_STATUS_INTERVAL_S,
    exposure_interval_s: float = MASS_STATUS_EXPOSURE_INTERVAL_S,
) -> PeriodicMassStatusReconciler:
    """Attach the periodic mass-status reconciler to an intrabar real-venue session."""
    reconciler = PeriodicMassStatusReconciler(
        strategy, engine, client,
        loop=loop, instrument_id=instrument_id,
        interval_s=interval_s, exposure_interval_s=exposure_interval_s,
    )
    setattr(strategy, "_live_mass_status_reconciler", reconciler)
    return reconciler
