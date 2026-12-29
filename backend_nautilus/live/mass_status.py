"""Detection-first periodic venue reconciliation for intrabar real sessions.

T11 (S19, X1/X2) replaces the old periodic full ``ExecutionMassStatus`` pass.
On a healthy session that pass described different moments (X1) and asked
every trade twice (X2), so Nautilus invented fills/EXTERNAL orders/positions.

Design
------
Every 10 s while the session has a position or a live order (30 s otherwise,
exchange event time), a read asks the venue only what the comparison needs:

    query_futures_position_risk(symbol)  weight 5
    query_open_algo_orders(symbol)       weight <= 5
    query_open_orders(symbol)            weight 1
    requested read weight                = 11

A read **counts** only when all three queries succeeded and no *material*
order/position change of this session happened from before the first query to
after the last answer: accepted/updated/filled/canceled/expired orders and
fills.  A request the venue refuses (rejected new order, cancel/modify
rejection, denied) does not change an order or the position, so it neither
discards a read nor extends the in-flight settle; strategy retry storms over a
lost report can therefore no longer starve the comparison.  A read discarded
because a query failed or because a material change happened while it was in
flight is retried after ``DIFFERENCE_RETRY_INTERVAL_S`` = 1 s (a counted read
at the 10 s exposure cadence is 66 weight/min and at 30 s flat 22/min).
Liveness bound: with each query round trip completing within T seconds, a
scheduled read completes and counts within one exposure cadence plus T
(10 s + T; T <= 3 s in the accepted slow-REST soak = 13 s) even while the
venue refuses every strategy retry.

Request budget: one comparison read is 11 weight (positionRisk 5 + openAlgo
<=5 + openOrders 1).  A reconnect asks for an immediate detection read and at
most one fast confirmation (the next read may start immediately); every other
read start is gated at least 1 s after the previous read start, including
several reconnects in a row.  Worst-case read weight is therefore 2 reads per
1 s window = 120 reads/min = 1320 weight/min (with no reconnect it is 660/min).
No start/position read is issued at session start: the first healthy counted
read is the first rolling anchor.

Rolling anchor and trades proof: the anchor is the last counted read in which
venue net == cache net with no order in flight and no missing session order; it
stores the read's exchange time, its net, the filled quantity of each session
order, and the trade ids already booked at that moment.  A healthy counted read
refreshes the anchor (every 10 s exposed / 30 s flat) and the recent anchors
are kept for PROOF_ANCHOR_HISTORY_MS = 120 s, so a late position answer that
agrees with a wrong cache cannot drop the anchor that precedes a lost fill.
A confirmed position difference queries userTrades from the oldest kept anchor
minus 1 s overlap to now, in windows of at most 7 days (Binance's
startTime/endTime limit), 500-trade pages via from_id, at most 3 userTrades
queries per repair attempt (page limit protection: at most 1,500 trades in
the window; three empty 7-day windows cover up to ~21 days without an anchor).
Every venue trade carries its order id and trade id, so the primary proof
books each missing trade of a session order on that order itself (never as a
separate position fill); an order whose synthetic ALGO fill already booked its
quantity under another trade id is left alone.  Only trades of orders unknown
to the session are left to the net proof: per candidate anchor (newest to
oldest) the booked delta since the anchor is compared with the venue trades
after it.  Before the first anchor or on any partial/failed/truncated answer
(or more than the page/time budget) no position difference is proved.

Stated wrong-state bounds: a difference visible at the venue is repaired (or
reported CRITICAL and entries held) within VISIBLE_REPAIR_BOUND_MS = 30 s plus
the REST round-trip time (10 s exposure cadence + 1 s confirmation + 12 s
repair spacing).  A stale position answer that agrees with a wrong cache can
hide a difference for at most PROOF_ANCHOR_HISTORY_MS = 120 s (the pre-loss
anchor is still kept), giving STALE_PROOF_BOUND_MS = 150 s plus REST round
trips for that case; the same bound covers trades visible later than the
position and trades visible before it.  If a difference still cannot be proved
after 3 repair attempts (~36 s), a CRITICAL is logged, entries are held with
reason mass_status_unproved (exits and stops are never held), and the status
snapshot says unproved_difference/entries_held.

Repair budget: a confirmed difference repair attempt is spaced at least
REPAIR_RETRY_INTERVAL_S = 12 s (max 5 attempts/min).  At most 8 session orders
can be missing at once under the live intrabar order roles (1 entry + up to 3
stops (active, S12 replacement, S18 corrective) + 2 targets + up to 2 closes)
and at most 8 are resolved per attempt.  Each missing order uses at most one
status/algo query (conservatively 5 weight) and one userTrades query (5
weight) = 10 weight, so missing-order resolution is at most 8 * 10 = 80
weight per attempt = 400/min; a position repair uses at most 3 * 5 = 15
weight per attempt.  Comparison reads + repair queries are therefore at most
1320 + 400 = 1720 weight/min, leaving 680 weight/min (28 %) of Binance's
2,400/min budget for the other REST users of the process.  A read never writes
anything.

Only a difference (a session live order missing at the venue, or the venue
position differing from the cache) seen by **two counted reads in a row** and
not explained by an order in flight is repaired, and only that order or
position.  Each missing order is resolved from its own single-order status
report and its own trades (each trade once), applied with the engine's public
per-report reconciliation (``reconcile_execution_report``).  If a position
difference remains after the order repairs, the snapshot is older than those
repairs and a new read decides; otherwise the difference is resolved in the
direction of the venue without inventing a second position id.  Confirmation
compares the underlying venue-cache difference, so transient retry orders that
make one read explain the position half and the next read not explain it no
longer alternate the signature and block confirmation.  A user-stream
reconnect requests this detection read immediately instead of the adapter's
full mass status; orders active before the request are settled for the
detection and its confirmation, which runs at the next available event (one
fast confirmation per accepted reconnect, then the normal 1 s retry).  Paper
(Sandbox) boots flat; on real/testnet lanes Nautilus startup reconciliation
runs before strategy on_start, and an existing venue position/order already
booked in the cache latches entries blocked for the session (exits allowed,
operator told to flatten/cancel/restart) while the first equal counted read
anchors it without double counting.  A start position not booked in the cache
has no equal read, hence no anchor and no position-difference proof (never
invented by detection).  One WARNING is logged per repair.  Snapshot fields
expose reads, discarded reads, differences, repairs, the anchor time/net,
trade-query weight/page cap, repair spacing and the missing-order cap.

The previous full mass status builder stays available as a guarded helper, but
the periodic reconciler does not use it on a healthy session.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import math

from collections import Counter
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from typing import Any, Optional

from nautilus_trader.core.uuid import UUID4
from nautilus_trader.execution.messages import (
    GenerateFillReports,
    GenerateOrderStatusReport,
    GenerateOrderStatusReports,
    GeneratePositionStatusReports,
)
from nautilus_trader.execution.reports import ExecutionMassStatus, OrderStatusReport
from nautilus_trader.model.enums import (
    OrderSide,
    OrderStatus,
    OrderType,
    TimeInForce,
    TriggerType,
)
from nautilus_trader.model.identifiers import ClientOrderId, PositionId, VenueOrderId
from nautilus_trader.model.objects import Quantity

from backend_nautilus.live.position_net import is_net_cid
from backend_nautilus.live import provisional_stop as provisional
from backend_nautilus.live.binance_exec_client import age_ms

logger = logging.getLogger("backend_nautilus.live.mass_status")

# Cadence on exchange event time (milliseconds come from the tick timestamp).
MASS_STATUS_INTERVAL_S = 30.0
MASS_STATUS_EXPOSURE_INTERVAL_S = 10.0
# T20/S6: the production live intrabar session reads the venue every 5 s with
# an exposed position (the budget still holds: reconnect gate caps at 120/min).
MASS_STATUS_LIVE_EXPOSURE_INTERVAL_S = 5.0
# T31/S25/S26: an entry sent and not answered by the venue (stream alive or
# not) is asked by REST after this stated time, not at the next periodic read.
ENTRY_ANSWER_TIMEOUT_S = 1.5
ENTRY_ANSWER_TIMEOUT_MS = ENTRY_ANSWER_TIMEOUT_S * 1000.0
# A lookup still unanswered at this age proves nothing either.
REDUCE_ONLY_PROOF_BOUND_MS = 2_500.0
# Between the two flat reads that may remove a stop while an entry is in doubt.
FLAT_CONFIRM_GAP_MS = 1_000.0
ENTRY_LOOKUP_RETRY_MAX_S = 5.0
# While the user stream is known down: with an exposed position or an own
# order without an answer, the venue is read at this cadence.  A comparison
# read is COMPARISON_READ_WEIGHT = 11 (positionRisk 5 + openAlgo <=5 +
# openOrders 1), so 1.5 s is at most 40 reads/min = 440 weight/min, leaving
# room for repairs inside Binance's 2,400/min budget.
USER_STREAM_DOWN_READ_INTERVAL_S = 1.5
USER_STREAM_DOWN_READ_INTERVAL_MS = USER_STREAM_DOWN_READ_INTERVAL_S * 1000.0
# T45: a dropped TRADE_LITE frame asks its open order once now, then at most
# once after the last slice of a burst; frames closer than this are coalesced.
TRADE_LITE_QUERY_PACE_MS = 1_000.0
TRADE_LITE_SEEN_MAX = 5_000

# A discarded/incomplete/activity read is retried after this spacing.
DIFFERENCE_RETRY_INTERVAL_S = 1.0
# Difference must repeat in two counted reads in a row.
REQUIRED_CONFIRMATIONS = 2
# A recently submitted/modified/cancelled order is still in flight.
IN_FLIGHT_SETTLE_MS = 5_000.0

# Bounded request weight of one comparison read: positionRisk 5 + openAlgo <=5
# + openOrders 1 = 11.  Retained legacy constant for the fallback mass status
# weight bound (see build_execution_mass_status docstring).
MASS_STATUS_WEIGHT_BOUND_PER_PASS = 11.0
COMPARISON_READ_WEIGHT = 11.0
USER_STREAM_DOWN_READ_WEIGHT_PER_MIN = (
    COMPARISON_READ_WEIGHT * (60.0 / USER_STREAM_DOWN_READ_INTERVAL_S)
)
BINANCE_FUTURES_REQUEST_WEIGHT_PER_MINUTE = 2400.0
MASS_STATUS_MAX_QUERIES_PER_PASS = 12
# Binance USD-M userTrades: weight 5 per page, default/max page 500/1000,
# and startTime/endTime may span at most 7 days.
# We request 500-trade pages so both server caps are paged correctly.
USER_TRADES_QUERY_WEIGHT = 5.0
USER_TRADES_PAGE_LIMIT = 500
MAX_USER_TRADES_PAGES = 3
USER_TRADES_OVERLAP_MS = 1_000.0
# An agreeing read can be wrong: Binance documents positionRisk as possibly late.
# An anchor becomes the proven fallback only when a later read, at least this
# much newer, agrees too.
ANCHOR_MATURITY_MS = 8_000.0
# The rolling proof keeps the recent anchors so a late agreeing position
# answer cannot drop the anchor that precedes a lost fill.  120 s covers a
# stale Binance position answer many times over and keeps the query window
# small (the userTrades page budget is for the session's own trades).
PROOF_ANCHOR_HISTORY_MS = 120_000.0
PROOF_ANCHOR_HISTORY_MAX = 32
# Stated bounds (S19/T15): once a difference is visible at the venue it is
# repaired or becomes CRITICAL + entries held within this bound plus the REST
# round-trip time (cadence 10 s + 1 s confirmation + 12 s repair spacing).
VISIBLE_REPAIR_BOUND_MS = 30_000.0
# A stale/agreeing position answer can hide a difference at most this long
# (proof anchors older than PROOF_ANCHOR_HISTORY_MS are dropped); after that
# the pre-loss anchor still proves the lost trade, so the total wrong-state
# bound for a stale agreeing answer is PROOF_ANCHOR_HISTORY_MS +
# VISIBLE_REPAIR_BOUND_MS (150 s) plus REST round trips.
STALE_PROOF_BOUND_MS = PROOF_ANCHOR_HISTORY_MS + VISIBLE_REPAIR_BOUND_MS
USER_TRADES_MAX_WINDOW_MS = 7 * 24 * 60 * 60 * 1000 - 1_000
# A confirmed difference repair is spaced so queries stay well below the
# 2,400/min Binance budget even with missing-order report/trade queries.
REPAIR_RETRY_INTERVAL_S = 12.0
# The local clock is measured against the exchange again after this long
# (server time, weight 1), so a clock step cannot hold entries for the session.
CLOCK_REFRESH_INTERVAL_MS = 60_000.0
# A difference that stays unproved for this many attempts (about 36 s) is said
# aloud: nothing repairs it and the open quantity may have no stop.
UNPROVED_CRITICAL_ATTEMPTS = 3
UNPROVED_CRITICAL_INTERVAL_MS = 300_000.0
# Live intrabar session order roles: 1 entry + up to 3 stops (active,
# replacement, corrective) + 2 targets + up to 2 closes = 8 open orders.
MAX_MISSING_ORDERS_PER_REPAIR = 8
# Conservative per-missing-order HTTP weight: status/algo query <=5 + trades 5.
MISSING_ORDER_QUERY_WEIGHT = 10.0

# Nautilus adapter private attributes holding the HTTP account objects used by
# the report generators.  Isolated here so a Nautilus rename fails one test.
_HTTP_ACCOUNT_ATTRIBUTES = ("_http_account", "_futures_http_account")


def worst_case_requests_per_minute(interval_s: float) -> float:
    """Worst-case Binance request weight per minute for one read cadence."""
    interval = float(interval_s)
    if not math.isfinite(interval) or interval <= 0.0:
        raise ValueError("interval_s must be positive")
    return COMPARISON_READ_WEIGHT * (60.0 / interval)


def query_accounts(client: Any) -> list[Any]:
    """Return the adapter's HTTP account objects (the only private access)."""
    accounts: list[Any] = []
    seen: set[int] = set()
    for name in _HTTP_ACCOUNT_ATTRIBUTES:
        account = getattr(client, name, None)
        if account is None or id(account) in seen:
            continue
        seen.add(id(account))
        accounts.append(account)
    return accounts


def _futures_account(client: Any) -> Any:
    account = getattr(client, "_futures_http_account", None)
    if account is None:
        account = getattr(client, "_http_account", None)
    return account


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
    """Observe every exception of the adapter's HTTP query calls."""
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
    """Serialize the adapter's own (reconnect) mass status with any repair."""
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
    """Build a complete, instrument-scoped ``ExecutionMassStatus`` (guarded).

    Kept for the full-mass-status fallback and for the HTTP observer test; the
    periodic reconciler uses detection-first single-order reconciliation.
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


def _is_no_such_error(exc: BaseException) -> bool:
    message = getattr(exc, "message", None)
    code = None
    if isinstance(message, dict):
        code = message.get("code")
    elif isinstance(message, str):
        try:
            parsed = json.loads(message)
            if isinstance(parsed, dict):
                code = parsed.get("code")
        except Exception:
            pass
    if code is None:
        code = getattr(exc, "code", None)
    try:
        return int(code) in (-2013, -2011)
    except (TypeError, ValueError):
        return "does not exist" in str(message).lower() or "unknown order" in str(message).lower()


def _quantity_float(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        as_double = getattr(value, "as_double", None)
        if callable(as_double):
            value = as_double()
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _cid_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, ClientOrderId):
        return value.value
    text = str(value)
    if text.startswith("ClientOrderId('") and text.endswith("')"):
        return text[len("ClientOrderId('"):-2]
    return text or None


def _extract_cid(args: tuple, kwargs: dict) -> Optional[str]:
    for key in ("client_order_id", "order", "command"):
        value = kwargs.get(key)
        if value is not None:
            cid = _cid_text(getattr(value, "client_order_id", value))
            if cid:
                return cid
    if args:
        value = args[0]
        cid = _cid_text(getattr(value, "client_order_id", value))
        if cid:
            return cid
    return None


def _ms_from_ts(ts_event: Any) -> Optional[float]:
    try:
        value = int(ts_event)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    if value > 10**14:
        return float(value // 1_000_000)
    return float(value)


class PeriodicMassStatusReconciler:
    """Detection-first periodic order/position reconciliation for one session."""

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
        retry_interval_s: float = DIFFERENCE_RETRY_INTERVAL_S,
        in_flight_ms: float = IN_FLIGHT_SETTLE_MS,
    ) -> None:
        self._strategy = strategy
        self._engine = engine
        self._client = client
        self._loop = loop
        self._instrument_id = instrument_id
        self._interval_ms = float(interval_s) * 1000.0
        self._exposure_interval_ms = float(exposure_interval_s) * 1000.0
        self._retry_interval_ms = float(retry_interval_s) * 1000.0
        self._in_flight_ms = float(in_flight_ms)
        self._lock = asyncio.Lock()
        self._restore_generate = _serialise_generate_mass_status(client, self._lock)
        self._in_flight = False
        self._last_attempt_ms: Optional[float] = None
        self._next_due_ms: Optional[float] = None
        self._last_ts_ms: Optional[float] = None
        self._last_read_ts_ms: Optional[float] = None
        self._last_now_ms: float = 0.0
        self._session_first_activity_ms: Optional[float] = None
        self._hand_order_cids: dict[str, str] = {}
        self._hand_position_explained = False
        self._last_result: Optional[str] = None
        self._count = 0
        self._repaired_count = 0
        self._last_repaired_ts_ms: Optional[float] = None
        self._busy_skips = 0
        self._tasks: set = set()
        # Detection observability
        self._reads = 0
        self._counted_reads = 0
        self._discarded_reads = 0
        self._discarded_reasons: Counter = Counter()
        self._differences = 0
        self._confirmed_differences = 0
        self._repairs = 0
        self._repair_failures = 0
        self._last_difference: Optional[dict[str, Any]] = None
        self._pending_difference: Optional[tuple] = None
        self._last_discarded_reason: Optional[str] = None
        # Order activity tracking (accepted order/position changes invalidate a
        # read; a request the venue refuses does not).
        self._activity_seq = 0
        self._order_activity_ms: dict[str, float] = {}
        self._restore_hooks: list[tuple[Any, str, Any]] = []
        # Reconnect-requested detection: orders active before the request are
        # settled for the detection pass and its confirmation reads.
        self._read_requested = False
        self._requested_detection_cutoff_ms: Optional[float] = None
        self._leftover_since_ms: Optional[float] = None
        # At most one immediate confirmation read per accepted reconnect.
        self._fast_confirmation_available = False
        self._fast_confirmation_due = False
        # Rolling anchor: last counted read where venue net == cache net, with
        # no order in flight and no missing session order.
        self._anchor: Optional[dict[str, Any]] = None
        # Previous anchor, confirmed by a later agreeing read (late answers).
        self._mature_anchor: Optional[dict[str, Any]] = None
        self._anchor_history: list[dict[str, Any]] = []
        self._unproved_in_a_row = 0
        self._last_unproved_log_ms: Optional[float] = None
        self._repair_not_before_ms: Optional[float] = None
        # T25/Z5-Z6: order ownership is separate from signed net.  When a
        # venue trade's order is unknown to the session and a compatible own
        # order with an unresolved outcome could explain it (or a missing
        # order lookup did not produce an authoritative answer), the position
        # stays ambiguous: entries held, no booking/close, provisional stop.
        self._ownership_identity_unconfirmed = False
        self._provisional_identity_cid: Optional[str] = None
        self._suppress_trade_recording = False
        self._discard_hand_stop_cids: set[str] = set()
        self._hand_position_expected = False
        self._ambiguous_entry_cid: Optional[str] = None
        self._identity_unconfirmed_since_ms: Optional[float] = None
        self._identity_unconfirmed_attempts = 0
        self._identity_last_log_ms: Optional[float] = None
        self._lookup_backoff: dict[str, dict[str, Any]] = {}
        self._trade_lite_seen: dict[tuple[str, str], None] = {}
        self._trade_lite_state: dict[str, dict[str, Any]] = {}
        self._proof_stale = False
        self._flat_answer_seq: Optional[int] = None
        self._own_trade_identity_cid: Optional[str] = None
        self._restore_lookup_guard = lambda: None
        self._last_clock_refresh_ms: Optional[float] = None
        # T31/S25: own entries whose venue answer has not arrived yet.
        self._unanswered_entries: dict[str, dict[str, Any]] = {}
        self._unanswered_inflight: set[str] = set()
        self._unanswered_tasks: set = set()
        self._unanswered_failures: dict[str, dict[str, Any]] = {}
        self._order_apply_locks: dict[str, asyncio.Lock] = {}
        self._final_absence_cids: set[str] = set()
        self._late_absence_venue_to_cid: dict[str, str] = {}
        # Entries an earlier session ended without an answer for.
        self._prior_unresolved: dict[str, dict[str, Any]] = {}
        self._prior_inflight = False
        self._prior_next_ms = 0.0
        self._doubt_flat: Optional[tuple[int, float]] = None
        self._doubt_reported: set[str] = set()
        self._doubt_reported_ms: dict[Any, float] = {}
        self._install_activity_hooks()
        try:
            client.rtb_request_read = self.request_read
            client.rtb_note_unknown_submit = self.note_unknown_submit
            client.rtb_answer_unknown_submit = self.answer_unknown_submit
        except Exception:
            pass

    def request_read(self) -> None:
        """Ask for an immediate detection read after a user-stream reconnect."""
        self._requested_detection_cutoff_ms = self._age_now_ms()
        self._read_requested = True
        self._next_due_ms = self._last_now_ms

    def note_unknown_submit(self, client_order_id: Any) -> None:
        """An entry submit without outcome: ask for it at the stated time."""
        cid = _cid_text(client_order_id)
        if cid and cid not in self._unanswered_entries:
            self._unanswered_entries[cid] = {
                "submitted_ms": self._age_now_ms(), "attempts": 0,
            }

    def note_prior_unresolved(self, records: Any) -> None:
        """Ask for the entries an earlier session left unresolved."""
        for record in records or []:
            cid = str(record.get("client_order_id") or "")
            if cid:
                self._prior_unresolved[cid] = {
                    "client_order_id": cid,
                    "final_after_ms": float(record.get("final_after_ms") or 0.0),
                    "reduce_only": bool(record.get("reduce_only")),
                }

    def prior_unresolved_records(self) -> list[dict[str, Any]]:
        return [dict(record) for record in self._prior_unresolved.values()]

    async def _ask_prior_unresolved(self, now_ms: float) -> None:
        try:
            for cid, record in list(self._prior_unresolved.items()):
                if record.get("filled"):
                    continue
                # One record that fails never hides the ones after it.
                try:
                    await self._ask_prior_record(cid, record, now_ms)
                except Exception as exc:
                    logger.warning(
                        "[live] earlier unresolved order %s not answered: %s: %s",
                        cid, type(exc).__name__, exc,
                    )
        finally:
            self._prior_next_ms = self._age_now_ms() + ENTRY_ANSWER_TIMEOUT_MS
            self._prior_inflight = False

    async def _ask_prior_record(
        self, cid: str, record: dict[str, Any], now_ms: float,
    ) -> None:
        async with self._lock:
            sent_ms = self._signed_now_ms()  # before the read leaves
            report, status = await self._single_order_report(cid, None, now_ms)
        if report is None:
            if status == "not_found" and sent_ms > record["final_after_ms"]:
                self._prior_unresolved.pop(cid, None)
                logger.info(
                    "[live] order %s of the earlier session is not at the venue",
                    cid,
                )
        elif report.is_open:
            await self._cancel_prior_order(cid, report)
        elif (
            _quantity_float(report.filled_qty) > 0
            and not record["reduce_only"]
        ):
            # Never adopted: the operator closes it and restarts.
            record["filled"] = True
            logger.critical(
                "[live] entry %s of the earlier session FILLED %s; no new "
                "entry in this session. Check the position and its stop: "
                "scripts/flatten_venue.py", cid, report.filled_qty,
            )
        else:
            self._prior_unresolved.pop(cid, None)

    def _writes_allowed(self) -> bool:
        """Same dry-run / kill-switch gate as the strategy's protection writes."""
        gate = getattr(
            getattr(self._strategy, "_config", None), "execution_gate", None,
        )
        if gate is None:
            return True
        if getattr(gate, "dry_run", True):
            return False
        return bool(getattr(gate, "enabled", False) or getattr(gate, "_tripped", False))

    async def _cancel_prior_order(self, cid: str, report: Any) -> None:
        if not self._writes_allowed():
            logger.warning(
                "[live] earlier-session order %s not cancelled: writes blocked "
                "by the execution gate (dry run or gate disabled)", cid,
            )
            return
        account = _futures_account(self._client)
        symbol = self._instrument_id.symbol.value
        if report.order_type != OrderType.STOP_MARKET:
            await account.cancel_order(symbol=symbol, orig_client_order_id=cid)
            return
        rows = await account.query_futures_position_risk(symbol=symbol)
        if abs(self._net_from_position_rows(rows)) > 1e-9:
            # Same rule as every stop cancel: it may be all that protects.
            logger.warning(
                "[live] stop %s of the earlier session kept: a position is open "
                "at the venue; check it by hand", cid,
            )
            return
        await account.cancel_algo_order(client_algo_id=cid)

    def answer_unknown_submit(self, client_order_id: Any) -> None:
        """Ask now, also when the strategy is not polling."""
        self.note_unknown_submit(client_order_id)
        self._service_unanswered_entries(self._signed_now_ms())

    def _own_open_order(self, cid: str) -> Any:
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return None
        try:
            order = cache.order(ClientOrderId(cid))
        except Exception:
            return None
        if order is None or getattr(order, "is_closed", False):
            return None
        if getattr(order, "instrument_id", None) not in (None, self._instrument_id):
            return None
        if str(getattr(order, "strategy_id", "")) == "EXTERNAL":
            return None
        return order

    def _ask_trade_lite_order(self, cid: str, order: Any) -> None:
        # Entry: the existing per-order resolver.  Reduce-only (stop, target,
        # close): there is no per-entry resolver for them, so ask the mass
        # status at once (request_read) and let its venue answer decide.
        if getattr(order, "is_reduce_only", False):
            self.request_read()
        else:
            self.query_entry_now(cid)

    def note_trade_lite(self, client_order_id: Any, trade_id: Any = None) -> None:
        """A TRADE_LITE frame the client drops named one of our open orders.

        Never books a fill from the frame: it only asks the venue for the
        order (entry) or the mass status (reduce-only), once per order and
        trade id, coalescing a burst into one now + one after the last slice.
        """
        cid = _cid_text(client_order_id)
        if not cid:
            return
        tid = "" if trade_id is None else str(trade_id)
        if tid:
            key = (cid, tid)
            if key in self._trade_lite_seen:
                return
            self._trade_lite_seen[key] = None
            while len(self._trade_lite_seen) > TRADE_LITE_SEEN_MAX:
                del self._trade_lite_seen[next(iter(self._trade_lite_seen))]
        order = self._own_open_order(cid)
        if order is None:
            self._trade_lite_state.pop(cid, None)
            return
        now = self._age_now_ms()
        state = self._trade_lite_state.get(cid)
        if state is None:
            self._trade_lite_state[cid] = {
                "last_ask_ms": now, "last_frame_ms": now, "pending": False,
            }
            self._ask_trade_lite_order(cid, order)
            return
        state["last_frame_ms"] = now
        if (
            not state["pending"]
            and now - float(state["last_ask_ms"]) >= TRADE_LITE_QUERY_PACE_MS - 1e-9
        ):
            state["last_ask_ms"] = now
            self._ask_trade_lite_order(cid, order)
        else:
            state["pending"] = True
            if not getattr(order, "is_reduce_only", False):
                info = self._unanswered_entries.get(cid)
                if isinstance(info, dict):
                    due = max(float(state["last_frame_ms"]), float(state["last_ask_ms"])) + TRADE_LITE_QUERY_PACE_MS
                    info["next_ms"] = max(float(info.get("next_ms") or 0.0), due)

    def _service_trade_lite_pending(self) -> None:
        if not self._trade_lite_state:
            return
        now = self._age_now_ms()
        for cid, state in list(self._trade_lite_state.items()):
            order = self._own_open_order(cid)
            if order is None:
                self._trade_lite_state.pop(cid, None)
                continue
            if not state.get("pending"):
                continue
            due = max(
                float(state.get("last_frame_ms", now)),
                float(state.get("last_ask_ms", now)),
            ) + TRADE_LITE_QUERY_PACE_MS
            if not getattr(order, "is_reduce_only", False):
                info = self._unanswered_entries.get(cid)
                if isinstance(info, dict):
                    info["next_ms"] = max(float(info.get("next_ms") or 0.0), due)
            if now < due - 1e-9:
                continue
            if not getattr(order, "is_reduce_only", False) and cid in self._unanswered_inflight:
                continue
            state["last_ask_ms"] = now
            state["pending"] = False
            self._ask_trade_lite_order(cid, order)

    def query_entry_now(self, client_order_id: Any, callback: Any = None) -> None:
        """Ask one own order by client id at once (S31, weight 1), then retry."""
        cid = _cid_text(client_order_id)
        if not cid:
            return
        now = self._age_now_ms()
        info = self._unanswered_entries.get(cid)
        if info is None:
            info = {"submitted_ms": now, "attempts": 0}
            self._unanswered_entries[cid] = info
        if callable(callback):
            info["callback"] = callback
        info["generation"] = int(info.get("generation", 0)) + 1
        info["submitted_ms"] = min(
            float(info.get("submitted_ms", now)), now - ENTRY_ANSWER_TIMEOUT_MS,
        )
        info.pop("next_ms", None)
        self._unanswered_failures.pop(cid, None)
        self._service_unanswered_entries(self._signed_now_ms())

    def end_entry_query(self, client_order_id: Any) -> None:
        """Stop asking one order and drop its callback (terminal proof ended)."""
        cid = _cid_text(client_order_id)
        if not cid:
            return
        info = self._unanswered_entries.get(cid)
        if isinstance(info, dict):
            info.pop("callback", None)
        order = self._own_open_order(cid)
        if (
            order is None
            or getattr(order, "is_closed", False)
            or getattr(order, "is_reduce_only", False)
        ):
            self._unanswered_entries.pop(cid, None)
            self._unanswered_failures.pop(cid, None)

    def _age_now_ms(self) -> float:
        """Ages of orders and retry pauses; see binance_exec_client.age_ms."""
        clock = getattr(self._client, "_clock", None)
        return self._exchange_now_ms() if clock is None else age_ms(clock)

    def _signed_now_ms(self) -> float:
        """Exchange time on the clock the client stamps its deadlines with."""
        clock = getattr(self._client, "_clock", None)
        if clock is None:
            return self._exchange_now_ms()
        offset = getattr(self._client, "_rtb_clock_offset_ms", None)
        return float(clock.timestamp_ms()) - float(offset or 0.0)

    def request_close_confirmation_read(self) -> None:
        """Schedule one venue read at the exposure cadence after a close.

        A venue-initiated or trailing close can leave a lost manual add at the
        venue that the session never saw.  The read and its confirmation run
        at the exposure interval instead of the idle cadence (S24/T24).
        """
        now = self._exchange_now_ms()
        if now <= 0.0:
            return
        due = now + self._exposure_interval_ms
        if self._next_due_ms is None or due < self._next_due_ms - 1e-9:
            self._next_due_ms = due

    # ── activity hooks ────────────────────────────────────────────────────
    def _exchange_now_ms(self) -> float:
        try:
            value = float(self._strategy._intrabar_event_now_ms())
            if value > 0:
                return value
        except Exception:
            pass
        return float(self._last_now_ms or 0.0)

    def _note_activity(
        self, cid: Any = None, ts_ms: Optional[float] = None, *,
        material: bool = True,
    ) -> None:
        if material:
            self._activity_seq += 1
        cid_text = _cid_text(cid)
        if cid_text is None:
            return
        self._order_activity_ms[cid_text] = self._age_now_ms()
        when = ts_ms if ts_ms is not None else self._exchange_now_ms()
        if when > 0:
            if self._session_first_activity_ms is None:
                self._session_first_activity_ms = float(when)

    _REFUSAL_EVENTS = (
        "OrderDenied", "OrderRejected", "OrderCancelRejected", "OrderModifyRejected",
    )
    _LOCAL_EVENTS = (
        "OrderInitialized", "OrderSubmitted", "OrderEmulated", "OrderReleased",
        "OrderPendingUpdate", "OrderPendingCancel",
    )

    def _event_material(self, event: Any) -> bool:
        name = type(event).__name__
        if name in self._REFUSAL_EVENTS:
            return False
        if name in self._LOCAL_EVENTS:
            return False
        return True

    _POSITION_EVENTS = (
        "OrderFilled", "PositionOpened", "PositionChanged", "PositionClosed",
    )

    def _event_changes_position(self, event: Any) -> bool:
        return type(event).__name__ in self._POSITION_EVENTS

    def _note_event(self, event: Any) -> None:
        instrument_id = getattr(event, "instrument_id", None)
        if instrument_id is not None and str(instrument_id) != str(self._instrument_id):
            return
        strategy_id = getattr(event, "strategy_id", None)
        if strategy_id is not None and str(strategy_id) == "EXTERNAL":
            return
        ts_ms = _ms_from_ts(getattr(event, "ts_event", None))
        if ts_ms is not None:
            self._last_now_ms = max(self._last_now_ms, ts_ms)
        name = type(event).__name__
        cid = getattr(event, "client_order_id", None)
        cid_text = _cid_text(cid)
        if name == "OrderSubmitted" and cid_text:
            self._note_entry_submitted(cid_text)
            return
        if cid_text and name in (
            "OrderAccepted", "OrderUpdated", "OrderFilled", "OrderRejected",
            "OrderDenied", "OrderCanceled", "OrderExpired",
        ):
            self._unanswered_entries.pop(cid_text, None)
            self._unanswered_failures.pop(cid_text, None)
        if name in self._REFUSAL_EVENTS:
            # A refused request does not change an order or the position: it
            # neither invalidates a read nor extends the in-flight settle.
            if cid_text:
                self._order_activity_ms.pop(cid_text, None)
            return
        if not self._event_material(event):
            return
        # A trailing move is an accepted/canceled stop that changes no
        # position: it stays tracked as recent order activity (in flight for
        # its settle window) but never discards a comparison read (S23/S19).
        self._note_activity(
            cid, ts_ms, material=self._event_changes_position(event),
        )

    def _order_apply_lock(self, cid: str) -> asyncio.Lock:
        lock = self._order_apply_locks.get(cid)
        if lock is None:
            lock = asyncio.Lock()
            self._order_apply_locks[cid] = lock
        return lock

    def _note_entry_submitted(self, cid: str) -> None:
        """Track an own entry sent and waiting for its venue answer."""
        info: dict[str, Any] = {}
        cache = getattr(self._strategy, "cache", None)
        order = None
        if cache is not None:
            try:
                order = cache.order(ClientOrderId(cid))
            except Exception:
                order = None
        tags = {str(t) for t in (getattr(order, "tags", None) or ())}
        pending = getattr(self._strategy, "_pending_native_entry", None)
        pending_cid = None
        if isinstance(pending, dict):
            pending_cid = str(pending.get("client_order_id") or "")
        if (
            "RTB-LEG:entry" not in tags and pending_cid != cid
            and not getattr(order, "is_reduce_only", False)
        ):
            return
        info["submitted_ms"] = self._age_now_ms()
        info["attempts"] = 0
        self._unanswered_entries[cid] = info
        self._unanswered_failures.pop(cid, None)

    def _is_bar_close_lane(self) -> bool:
        fn = getattr(type(self._strategy), "_live_intrabar_protection_active", None)
        if fn is None:
            return False
        try:
            return not bool(fn(self._strategy))
        except Exception:
            return False

    def _track_resting_entries(self) -> None:
        """S31 bar_close: keep asking an accepted resting entry by client id."""
        if not self._is_bar_close_lane():
            return
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return
        getter = getattr(cache, "orders_open", None)
        if not callable(getter):
            return
        try:
            orders = list(getter(instrument_id=self._instrument_id) or [])
        except Exception:
            try:
                orders = list(getter() or [])
            except Exception:
                return
        age_now = self._age_now_ms()
        for order in orders:
            if order is None or getattr(order, "is_closed", False):
                continue
            if getattr(order, "is_reduce_only", False):
                continue
            if "RTB-LEG:entry" not in {
                str(t) for t in (getattr(order, "tags", None) or ())
            }:
                continue
            cid = _cid_text(getattr(order, "client_order_id", None))
            if not cid or cid in self._unanswered_entries:
                continue
            self._unanswered_entries[cid] = {
                "submitted_ms": age_now - ENTRY_ANSWER_TIMEOUT_MS,
                "attempts": 0,
                "next_ms": age_now + ENTRY_ANSWER_TIMEOUT_MS,
            }

    def _service_unanswered_entries(self, now_ms: float) -> None:
        """Ask REST for every entry whose answer is overdue (1 to 2 s)."""
        if not self._unanswered_entries:
            return
        age_now = self._age_now_ms()
        for cid, info in list(self._unanswered_entries.items()):
            if age_now - info["submitted_ms"] >= (
                REDUCE_ONLY_PROOF_BOUND_MS - 1e-9
            ):
                self._note_doubtful(cid)
            if cid in self._unanswered_inflight:
                continue
            backoff = self._unanswered_failures.get(cid)
            if backoff is not None and age_now < float(backoff.get("next_ms", 0.0)):
                continue
            next_ms = info.get("next_ms")
            if next_ms is not None and age_now < float(next_ms):
                continue
            if age_now - info["submitted_ms"] < ENTRY_ANSWER_TIMEOUT_MS - 1e-9:
                continue
            self._unanswered_inflight.add(cid)
            try:
                task = self._loop.create_task(
                    self._answer_unanswered_entry(cid, info, now_ms),
                )
            except Exception:
                self._unanswered_inflight.discard(cid)
                continue
            self._unanswered_tasks.add(task)
            task.add_done_callback(self._unanswered_tasks.discard)

    def _note_doubtful(self, cid: str) -> None:
        """Report one order without proof of life, never faster than its bound.

        Whatever the caller: the order must be as old as the answer timeout, and
        a further order of the same type waits a full timeout after the last one.
        """
        info = self._unanswered_entries.get(cid)
        cache = getattr(self._strategy, "cache", None)
        order = cache.order(ClientOrderId(cid)) if cache is not None else None
        note = getattr(self._strategy, "_note_doubtful_order", None)
        if info is None or order is None or cid in self._doubt_reported:
            return
        now = self._age_now_ms()
        kind = order.order_type
        last = self._doubt_reported_ms.get(kind)
        if now - info["submitted_ms"] < ENTRY_ANSWER_TIMEOUT_MS - 1e-9 or (
            last is not None and now - last < ENTRY_ANSWER_TIMEOUT_MS - 1e-9
        ):
            return
        if order.is_reduce_only:
            self._doubt_reported.add(cid)
            self._doubt_reported_ms[kind] = now
        if callable(note):
            try:
                note(cid)
            except Exception as exc:
                logger.warning(
                    "[live] doubtful order %s not replaced: %s: %s",
                    cid, type(exc).__name__, exc,
                )

    def _note_watcher_rest_status(self, cid: str, report: Any) -> None:
        watcher = getattr(self._strategy, "_live_user_stream_watcher", None)
        if watcher is None or report is None:
            return
        note = getattr(watcher, "note_rest_order_status", None)
        if callable(note):
            try:
                note(cid, getattr(report, "order_status", None))
            except Exception:
                pass

    async def _answer_unanswered_entry(
        self, cid: str, info: dict[str, Any], now_ms: float,
    ) -> None:
        generation = int(info.get("generation", 0)) if isinstance(info, dict) else 0
        try:
            async with self._lock:
                async with self._order_apply_lock(cid):
                    report, status = await self._single_order_report(
                        cid, None, now_ms,
                    )
                    current_info = self._unanswered_entries.get(cid)
                    if (
                        not isinstance(info, dict)
                        or current_info is not info
                        or int(info.get("generation", 0)) != generation
                    ):
                        # This lookup left before a newer query (for example a
                        # terminal-proof notice): its answer proves nothing.
                        if isinstance(current_info, dict):
                            current_info["next_ms"] = self._age_now_ms()
                        return
                    cache = getattr(self._strategy, "cache", None)
                    order = None
                    if cache is not None:
                        try:
                            order = cache.order(ClientOrderId(cid))
                        except Exception:
                            order = None
                    if report is not None:
                        self._note_watcher_rest_status(cid, report)
                    callback = info.get("callback") if isinstance(info, dict) else None
                    if report is None:
                        if status == "not_found":
                            if order is not None:
                                synthetic = self._synthetic_missing_report(
                                    order, cid, now_ms,
                                )
                                if synthetic is not None:
                                    await self._apply_order_report(
                                        cid, order, synthetic, now_ms,
                                    )
                            self._unanswered_entries.pop(cid, None)
                            self._unanswered_failures.pop(cid, None)
                            if callable(callback):
                                try: callback(order, "absent", None)
                                except Exception: pass
                            return
                        # Not proved alive: a reduce-only order is replaced.
                        self._note_doubtful(cid)
                        failures = self._unanswered_failures.get(cid, {})
                        attempts = int(failures.get("attempts", 0) or 0) + 1
                        delay_s = min(
                            ENTRY_LOOKUP_RETRY_MAX_S,
                            ENTRY_ANSWER_TIMEOUT_S * (2 ** min(attempts - 1, 4)),
                        )
                        state = getattr(self._client, "_rtb_lookup_state", {}).get("c:" + cid, {})
                        deadline = getattr(self._client, "_rtb_submit_deadlines", {}).get(cid)
                        if deadline is not None and state.get("last_error") == "submit window open":
                            # Recheck at the actual cutoff if it is sooner than the
                            # ordinary transient-failure backoff.
                            delay_s = min(
                                delay_s,
                                max(0.1, (deadline - self._age_now_ms()) / 1000.0),
                            )
                        self._unanswered_failures[cid] = {
                            "attempts": attempts,
                            "next_ms": self._age_now_ms() + delay_s * 1000.0,
                        }
                        logger.warning(
                            "[live] unanswered entry %s lookup failed (%s); "
                            "retrying in %.1f s",
                            cid, status, delay_s,
                        )
                        return
                    ok = await self._apply_order_report(
                        cid, order, report, now_ms,
                    )
                    if ok:
                        keep_open = bool(getattr(report, "is_open", False)) and (
                            callable(callback)
                            or (
                                not getattr(report, "reduce_only", False)
                                and self._is_bar_close_lane()
                            )
                        )
                        if keep_open:
                            info["next_ms"] = (
                                self._age_now_ms() + ENTRY_ANSWER_TIMEOUT_MS
                            )
                            info["submitted_ms"] = self._age_now_ms()
                            self._unanswered_failures.pop(cid, None)
                        else:
                            self._unanswered_entries.pop(cid, None)
                            self._unanswered_failures.pop(cid, None)
                            if isinstance(info, dict):
                                info.pop("callback", None)
                        if callable(callback):
                            try: callback(order, "open" if getattr(report, "is_open", False) else "terminal", report)
                            except Exception: pass
                    else:
                        failures = self._unanswered_failures.get(cid, {})
                        attempts = int(failures.get("attempts", 0) or 0) + 1
                        delay_s = min(
                            ENTRY_LOOKUP_RETRY_MAX_S,
                            ENTRY_ANSWER_TIMEOUT_S * (2 ** min(attempts - 1, 4)),
                        )
                        self._unanswered_failures[cid] = {
                            "attempts": attempts,
                            "next_ms": self._age_now_ms() + delay_s * 1000.0,
                        }
        except Exception as exc:
            logger.warning(
                "[live] unanswered entry %s lookup error: %s: %s",
                cid, type(exc).__name__, exc,
            )
        finally:
            self._unanswered_inflight.discard(cid)
            if cid in self._unanswered_entries:
                try:
                    self._service_unanswered_entries(self._signed_now_ms())
                except Exception:
                    pass

    async def _apply_order_report(
        self, cid: str, cache_order: Any, report: Any, now_ms: float,
    ) -> bool:
        """Apply one authoritative REST report (open or terminal) to the engine."""
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return False
        if cache_order is None:
            try:
                cache_order = cache.order(ClientOrderId(cid))
            except Exception:
                cache_order = None
        if cache_order is None:
            return False
        if (cid in self._final_absence_cids
                and str(report.venue_order_id).startswith("RTB-MISSING-")):
            # Keep the actual venue-order id unbound until Binance supplies it.
            from nautilus_trader.live.reconciliation import create_order_canceled_event
            if not cache_order.is_closed:
                cfg = getattr(self._strategy, "_pending_native_entry", None)
                if isinstance(cfg, dict) and _cid_text(cfg.get("client_order_id")) == cid:
                    position = (getattr(self._strategy, "_current_position", None)
                                or getattr(self._strategy, "_shutdown_late_position", None))
                    owner = self._provisional_owner()
                    if position is not None and owner is not None:
                        owner._remember_episode_stop(
                            cid, position.current_sl, position.entry_price, position.direction,
                        )
                self._engine._handle_event_with_tracking(create_order_canceled_event(
                    cache_order, int(now_ms * 1_000_000),
                ))
            return bool(cache_order.is_closed)
        try:
            current_filled = cache_order.filled_qty
            report_filled = report.filled_qty
        except Exception:
            return False
        if _quantity_float(current_filled) > _quantity_float(report_filled) + 1e-9:
            return True
        fills: list[Any] = []
        if (
            _quantity_float(report_filled) > _quantity_float(current_filled) + 1e-9
        ):
            fills, raw_trades, trade_status = await self._collect_order_trades(
                report, cache_order, now_ms,
            )
            if trade_status == "fills_excess" and fills:
                # The order snapshot is older than the venue trades (another
                # slice filled meanwhile).  Ask the order report again at once
                # (no pace), reusing the fetched trades, at most 3 times in a
                # row; then fall back to the present pace.
                total_trades = math.fsum(
                    _quantity_float(fill.last_qty) for fill in fills
                )
                for _attempt in range(3):
                    retry_now = self._exchange_now_ms() or now_ms
                    fresh, _fresh_status = await self._single_order_report(
                        cid, cache_order, retry_now,
                    )
                    if fresh is None:
                        break
                    self._note_watcher_rest_status(cid, fresh)
                    report = fresh
                    report_filled = fresh.filled_qty
                    if abs(_quantity_float(report_filled) - total_trades) <= 1e-9:
                        trade_status = "ok"
                        break
                    if _quantity_float(report_filled) < total_trades - 1e-9:
                        continue
                    trade_status = "fills_incomplete"
                    break
                if trade_status == "ok":
                    self._record_venue_trades(list(raw_trades.values()))
                else:
                    logger.debug(
                        "[live] order report %s trades unavailable: %s",
                        cid, trade_status,
                    )
                    return False
            elif trade_status == "ok":
                self._record_venue_trades(list(raw_trades.values()))
            else:
                logger.debug(
                    "[live] order report %s trades unavailable: %s", cid, trade_status,
                )
                return False
        # A reduce-only order cannot fill more than the open position: a fill
        # the cache has no position for was already booked by a position repair.
        if fills and getattr(cache_order, "is_reduce_only", False):
            net = self._cache_net()
            sign = 1.0 if cache_order.side == OrderSide.SELL else -1.0
            delta = _quantity_float(report_filled) - _quantity_float(current_filled)
            if net is None or sign * net + 1e-9 < delta:
                return False
        venue_order_id = report.venue_order_id
        if venue_order_id is not None:
            try:
                cache.add_venue_order_id(
                    cache_order.client_order_id, venue_order_id, overwrite=True,
                )
            except Exception:
                pass
        intermediate = self._with_filled(report, current_filled)
        try:
            order_status = getattr(cache_order, "status", None)
            if getattr(report, "is_open", False):
                if order_status in (
                    OrderStatus.INITIALIZED, OrderStatus.SUBMITTED,
                    OrderStatus.ACCEPTED,
                ):
                    intermediate.order_status = OrderStatus.PARTIALLY_FILLED if (
                        _quantity_float(current_filled) > 1e-12
                    ) else OrderStatus.ACCEPTED
            elif order_status in (
                OrderStatus.INITIALIZED, OrderStatus.SUBMITTED, OrderStatus.ACCEPTED,
            ):
                intermediate.order_status = OrderStatus.ACCEPTED
            else:
                intermediate.order_status = OrderStatus.PARTIALLY_FILLED
            self._engine.reconcile_execution_report(intermediate)
        except Exception as exc:
            logger.debug(
                "[live] order report intermediate reconcile failed for %s: %s",
                cid, exc,
            )
            return False
        for fill in fills:
            try:
                fill.client_order_id = cache_order.client_order_id
                comm = getattr(fill, "commission", None)
                cur = getattr(getattr(comm, "currency", None), "code", None)
                if comm is not None:
                    self._record_repair_commission(
                        cache_order.client_order_id,
                        getattr(fill, "last_qty", None),
                        getattr(fill, "last_px", None),
                        comm, cur,
                    )
                self._engine.reconcile_execution_report(fill)
            except Exception as exc:
                logger.debug(
                    "[live] order report fill reconcile failed for %s: %s", cid, exc,
                )
                return False
        if not getattr(report, "is_open", False):
            try:
                cache_order = cache.order(ClientOrderId(cid))
                if cache_order is None:
                    return False
                terminal = self._with_filled(report, cache_order.filled_qty)
                self._engine.reconcile_execution_report(terminal)
            except Exception as exc:
                logger.debug(
                    "[live] order report terminal reconcile failed for %s: %s",
                    cid, exc,
                )
                return False
        return True

    def _install_activity_hooks(self) -> None:
        if self._engine is not None:
            method = "_handle_event_with_tracking"
            original = getattr(self._engine, method, None)
            if callable(original):
                def make_event_wrapper(orig: Any):
                    def wrapped_event(event: Any, *a: Any, **k: Any) -> Any:
                        try:
                            self._note_event(event)
                        except Exception:
                            pass
                        return orig(event, *a, **k)
                    return wrapped_event
                wrapped_event = make_event_wrapper(original)
                try:
                    setattr(self._engine, method, wrapped_event)
                    self._restore_hooks.append((self._engine, method, original))
                except Exception:
                    pass
        for method in (
            "submit_order", "cancel_order", "cancel_all_orders", "modify_order",
            "close_all_positions",
        ):
            original = getattr(self._strategy, method, None)
            if not callable(original):
                continue

            def make_wrapper(orig: Any):
                def wrapped(*args: Any, **kwargs: Any) -> Any:
                    try:
                        self._note_activity(
                            _extract_cid(args, kwargs), material=False,
                        )
                    except Exception:
                        pass
                    return orig(*args, **kwargs)
                return wrapped

            try:
                setattr(self._strategy, method, make_wrapper(original))
                self._restore_hooks.append((self._strategy, method, original))
            except Exception:
                pass

    def _restore_activity_hooks(self) -> None:
        for target, name, original in reversed(self._restore_hooks):
            try:
                setattr(target, name, original)
            except Exception:
                pass
        self._restore_hooks = []

    # ── cadence (exchange event time) ─────────────────────────────────────
    def interval_ms(self, exposed: bool) -> float:
        return self._exposure_interval_ms if exposed else self._interval_ms

    def _has_unresolved_own_order(self) -> bool:
        if self._unanswered_entries:
            return True
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return False
        for method in ("orders_open", "orders_inflight"):
            getter = getattr(cache, method, None)
            if not callable(getter):
                continue
            try:
                orders = getter(instrument_id=self._instrument_id) or []
            except Exception:
                try:
                    orders = getter() or []
                except Exception:
                    continue
            for order in orders:
                if order is None:
                    continue
                if str(getattr(order, "strategy_id", "")) == "EXTERNAL":
                    continue
                return True
        return False

    def _ask_for_leftover_protection(self, now: float) -> None:
        """bar_close: flat with a reduce-only order still open asks the venue.

        A lost end-of-order report (expired MARKET remainder) would otherwise
        refuse entries until the user stream happens to drop.
        """
        intrabar = getattr(type(self._strategy), "_live_intrabar_protection_active", None)
        has_open = getattr(self._strategy, "has_open_protective_orders", None)
        if (
            intrabar is None or intrabar(self._strategy) or not callable(has_open)
            or getattr(self._strategy, "_current_position", None) is not None
            or not has_open()
        ):
            self._leftover_since_ms = None
        elif self._leftover_since_ms is None:
            self._leftover_since_ms = now
        elif now - self._leftover_since_ms >= self._exposure_interval_ms:
            self._leftover_since_ms = now
            self.request_read()

    def poll(self, now_ms: float, *, exposed: bool = False) -> None:
        """Schedule a read when the exchange clock reaches the next cadence."""
        try:
            now = float(now_ms)
        except (TypeError, ValueError):
            return
        if not math.isfinite(now) or now <= 0.0:
            return
        self._last_now_ms = max(self._last_now_ms, now)
        if self._session_first_activity_ms is None:
            self._session_first_activity_ms = now
        self._track_resting_entries()
        self._service_trade_lite_pending()
        self._service_unanswered_entries(now)
        if (
            self._prior_unresolved and not self._prior_inflight
            and self._age_now_ms() >= self._prior_next_ms
        ):
            self._prior_inflight = True
            task = self._loop.create_task(self._ask_prior_unresolved(now))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        if self._in_flight:
            return
        watcher = getattr(self._strategy, "_live_user_stream_watcher", None)
        stream_down = False
        if watcher is not None:
            try:
                stream_down = not watcher.is_alive()
            except Exception:
                stream_down = False
        down_fast = stream_down and (
            exposed or self._has_unresolved_own_order()
        )
        fast_due = self._fast_confirmation_due
        self._ask_for_leftover_protection(now)
        requested = self._read_requested
        # A flat, quiet bar_close session with a healthy stream keeps its
        # behaviour; an exposed one reads at the exposure cadence.
        intrabar = getattr(
            type(self._strategy), "_live_intrabar_protection_active", None,
        )
        if (
            intrabar is not None and not intrabar(self._strategy)
            and not exposed
            and not (
                stream_down or requested or fast_due
                or self._final_absence_cids
                or self._pending_difference is not None
                or bool(getattr(self._strategy, "_bar_close_trade_waiting", False))
            )
        ):
            return
        if fast_due:
            pass  # one immediate confirmation for the accepted reconnect
        elif requested:
            # A reconnect read starts at once unless the previous read started
            # less than the normal retry interval ago; reconnects in a row can
            # never turn into a zero-spacing read loop.
            if self._last_attempt_ms is not None and self._last_result is not None:
                min_start = self._last_attempt_ms + self._retry_interval_ms
                if now < min_start - 1e-9:
                    return
        elif self._last_attempt_ms is None:
            self._last_attempt_ms = now
            return
        elif self._next_due_ms is not None:
            due = self._next_due_ms
            if exposed:
                # A read scheduled while flat never delays an exposed session.
                due = min(due, self._last_attempt_ms + self._exposure_interval_ms)
            if down_fast:
                due = min(
                    due,
                    self._last_attempt_ms + USER_STREAM_DOWN_READ_INTERVAL_MS,
                )
            if now < due - 1e-9:
                return
        elif now - self._last_attempt_ms < self.interval_ms(exposed) - 1e-9:
            if not down_fast:
                return
            if now - self._last_attempt_ms < USER_STREAM_DOWN_READ_INTERVAL_MS - 1e-9:
                return
        if self._lock.locked():
            # The adapter's own reconnect reconciliation is running.
            self._last_attempt_ms = now
            self._next_due_ms = now + self.interval_ms(exposed)
            self._busy_skips += 1
            return
        self._refresh_clock(now)
        self._last_attempt_ms = now
        started_fast = fast_due
        started_requested = requested and not fast_due
        if started_fast:
            self._fast_confirmation_due = False
        elif started_requested:
            self._read_requested = False
            self._fast_confirmation_available = True
        self._in_flight = True
        try:
            task = self._loop.create_task(
                self._run_pass(now, exposed, requested=started_requested),
            )
        except Exception:
            self._in_flight = False
            if started_fast:
                self._fast_confirmation_due = True
            if started_requested:
                self._read_requested = True
                self._fast_confirmation_available = False
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _refresh_clock(self, now_ms: float) -> None:
        last = self._last_clock_refresh_ms
        refresh = getattr(self._client, "rtb_refresh_clock_offset", None)
        if not callable(refresh) or (
            last is not None and now_ms - last < CLOCK_REFRESH_INTERVAL_MS
        ):
            return
        self._last_clock_refresh_ms = now_ms
        try:
            task = self._loop.create_task(refresh())
        except Exception:
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ── cache helpers ─────────────────────────────────────────────────────
    def _session_orders(self) -> dict[str, Any]:
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return {}
        strategy_id = str(getattr(self._strategy, "id", "") or "")
        orders: dict[str, Any] = {}
        try:
            all_orders = cache.orders(instrument_id=self._instrument_id) or []
        except Exception:
            return {}
        for order in all_orders:
            sid = str(getattr(order, "strategy_id", "") or "")
            if sid == "EXTERNAL":
                continue
            if strategy_id and sid and sid != strategy_id:
                continue
            try:
                if bool(getattr(order, "is_closed", False)):
                    continue
            except Exception:
                continue
            cid = _cid_text(getattr(order, "client_order_id", None))
            if cid:
                orders[cid] = order
        return orders

    def _session_cache_orders_all(self) -> list[Any]:
        """All cache orders of this strategy (closed included, for deficits)."""
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return []
        strategy_id = str(getattr(self._strategy, "id", "") or "")
        try:
            all_orders = cache.orders(instrument_id=self._instrument_id) or []
        except Exception:
            return []
        out: list[Any] = []
        for order in all_orders:
            sid = str(getattr(order, "strategy_id", "") or "")
            if sid == "EXTERNAL":
                continue
            if strategy_id and sid and sid != strategy_id:
                continue
            out.append(order)
        return out

    def _unresolved_own_orders(
        self, side: str, required_qty: float, *,
        maps: Optional[dict[str, Any]] = None,
        trades: Optional[list[Any]] = None,
        used: Optional[dict[str, float]] = None,
    ) -> list[tuple[str, float]]:
        """Own entry orders whose venue outcome could explain a venue trade.

        A non-closed entry qualifies with its remaining quantity.  A locally
        terminal order qualifies only when a complete venue trade answer shows
        an execution deficit on its own venue order id.  Capacity already
        reserved for another unknown venue order is never reused.
        """
        required = float(required_qty)
        if required <= 1e-12:
            return []
        wanted = str(side).upper()
        venue_exec_by_cid: dict[str, float] = {}
        if maps is not None and trades is not None:
            vid_to_cid = maps.get("vid_to_cid") or {}
            for trade in trades:
                key = str(getattr(trade, "orderId", None))
                cid = vid_to_cid.get(key)
                if not cid:
                    continue
                try:
                    qty = float(getattr(trade, "qty", 0.0) or 0.0)
                except (TypeError, ValueError):
                    continue
                if qty > 0.0:
                    venue_exec_by_cid[str(cid)] = (
                        venue_exec_by_cid.get(str(cid), 0.0) + qty
                    )
        out: list[tuple[str, float]] = []
        seen: set[str] = set()
        for order in self._session_cache_orders_all():
            cid = _cid_text(getattr(order, "client_order_id", None))
            if not cid:
                continue
            order_side = getattr(order, "side", None)
            order_side = str(getattr(order_side, "name", order_side)).upper()
            if order_side != wanted:
                continue
            if bool(getattr(order, "is_reduce_only", False)):
                continue
            filled = _quantity_float(getattr(order, "filled_qty", None))
            total = _quantity_float(getattr(order, "quantity", None))
            leaves = max(total - filled, 0.0)
            closed = bool(getattr(order, "is_closed", False))
            if not closed:
                available = leaves
            else:
                if maps is None or trades is None:
                    continue
                executed = venue_exec_by_cid.get(cid, 0.0)
                cache_filled = _quantity_float((maps.get("filled_by_cid") or {}).get(cid, filled))
                available = max(executed - cache_filled, 0.0)
                if available <= 1e-9:
                    continue
            if used:
                available -= float(used.get(cid, 0.0))
            if available + 1e-9 >= required:
                out.append((cid, available))
                seen.add(cid)
        # A pending native entry not yet in cache (submitted in this loop turn).
        pending = getattr(self._strategy, "_pending_native_entry", None)
        if isinstance(pending, dict):
            cid = _cid_text(pending.get("client_order_id"))
            if cid and cid not in seen:
                pos = getattr(self._strategy, "_current_position", None)
                direction = getattr(pos, "direction", None)
                p_side = "BUY" if direction == "LONG" else (
                    "SELL" if direction == "SHORT" else None
                )
                if p_side is None:
                    sig = str(pending.get("signal_type") or "").upper()
                    p_side = "BUY" if sig == "LONG" else ("SELL" if sig == "SHORT" else None)
                if p_side == wanted:
                    qty = _quantity_float(pending.get("intended_quantity"))
                    if qty + 1e-9 >= required:
                        out.append((cid, qty))
        return out

    def _cache_net(self) -> Optional[float]:
        portfolio = getattr(self._strategy, "portfolio", None)
        if portfolio is not None:
            try:
                value = float(portfolio.net_position(self._instrument_id))
                if math.isfinite(value):
                    return value
            except Exception:
                pass
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return None
        total = Decimal(0)
        try:
            for position in cache.positions_open(instrument_id=self._instrument_id) or []:
                total += Decimal(str(position.signed_decimal_qty))
        except Exception:
            return None
        return float(total)

    # ── one read (venue only, writes nothing) ─────────────────────────────
    async def _read_venue(self, now_ms: float) -> dict[str, Any]:
        seq_before = self._activity_seq
        account = _futures_account(self._client)
        symbol = self._instrument_id.symbol.value
        if account is None:
            return {"discarded": True, "reason": "no_account"}
        calls = []
        for name in (
            "query_futures_position_risk", "query_open_orders",
            "query_open_algo_orders",
        ):
            method = getattr(account, name, None)
            if not callable(method):
                return {"discarded": True, "reason": "missing_query"}
            calls.append(method(symbol=symbol))
        results = await asyncio.gather(*calls, return_exceptions=True)
        seq_after = self._activity_seq
        failures = [result for result in results if isinstance(result, BaseException)]
        if failures or any(result is None for result in results):
            return {
                "discarded": True,
                "reason": "incomplete",
                "error": repr(failures[0])[:160] if failures else "empty answer",
            }
        if seq_after != seq_before:
            return {"discarded": True, "reason": "order_activity"}
        positions, open_orders, open_algo = results
        if not (
            isinstance(positions, list)
            and isinstance(open_orders, list)
            and isinstance(open_algo, list)
        ):
            return {"discarded": True, "reason": "incomplete"}
        self._note_rest_open_orders(open_orders, open_algo, positions)
        net = getattr(self._strategy, "_live_position_net", None)
        if net is not None:
            net.on_venue_read(open_algo, abs(self._net_from_position_rows(positions)) <= 1e-9)
        return {
            "discarded": False,
            "positions": positions,
            "open_orders": open_orders,
            "open_algo": open_algo,
        }

    def _cancel_shown_after_absence(
        self, open_orders: Any, open_algo: Any, positions: Any = None,
    ) -> None:
        """An order declared absent that a read shows open is cancelled."""
        if not self._writes_allowed():
            return
        for rows, key, method, param in (
            (open_orders, "clientOrderId", "cancel_order", "orig_client_order_id"),
            (open_algo, "clientAlgoId", "cancel_algo_order", "client_algo_id"),
        ):
            for row in list(rows or []):
                cid = str(getattr(row, key, "") or "")
                if cid not in self._final_absence_cids:
                    continue
                if method == "cancel_algo_order" and not self._other_stops_cover(
                    cid, open_algo, positions,
                ):
                    continue  # it is what protects the position: keep it
                kwargs = {param: cid}
                if method == "cancel_order":
                    kwargs["symbol"] = self._instrument_id.symbol.value
                logger.warning(
                    "[live] order %s declared absent is open at the venue; "
                    "cancelling it", cid,
                )
                task = self._loop.create_task(
                    getattr(_futures_account(self._client), method)(**kwargs),
                )
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    def _other_stops_cover(self, cid: str, open_algo: Any, positions: Any) -> bool:
        """Same rule as every stop cancel, on what this read shows."""
        net = self._net_from_position_rows(positions)
        owner = self._provisional_owner()
        hand = getattr(owner, "_foreign_position_untouched", None)
        if abs(net) <= 1e-9 or (callable(hand) and hand()):
            return True  # flat, or a hand position: not ours to protect
        side = "SELL" if net > 0 else "BUY"
        cover = 0.0
        for row in open_algo or []:
            other = str(getattr(row, "clientAlgoId", "") or "")
            if other == cid or other in self._final_absence_cids or is_net_cid(other):
                continue  # the net is never counted as the cover of a stop
            kind, status, row_side = (
                str(getattr(value, "value", value)).upper() for value in (
                    getattr(row, name, "")
                    for name in ("orderType", "algoStatus", "side")
                )
            )
            if (kind, status, row_side) != ("STOP_MARKET", "NEW", side):
                continue
            if getattr(row, "closePosition", False):
                return True
            if getattr(row, "reduceOnly", False):
                cover += float(getattr(row, "quantity", 0.0) or 0.0)
        return cover + 1e-9 >= abs(net)

    def _note_rest_open_orders(
        self, open_orders: Any, open_algo: Any, positions: Any = None,
    ) -> None:
        self._cancel_shown_after_absence(open_orders, open_algo, positions)
        watcher = getattr(self._strategy, "_live_user_stream_watcher", None)
        if watcher is None:
            return
        session = set(self._session_orders() or {})
        if not session:
            return
        note = getattr(watcher, "note_rest_order_status", None)
        if not callable(note):
            return
        for report in list(open_orders or []):
            cid = str(getattr(report, "clientOrderId", "") or "")
            if cid and cid in session:
                try:
                    note(cid, "open_order")
                except Exception:
                    pass
        for report in list(open_algo or []):
            cid = str(getattr(report, "clientAlgoId", "") or "")
            if cid and cid in session:
                try:
                    note(cid, "open_algo")
                except Exception:
                    pass

    @staticmethod
    def _net_from_position_rows(rows: Any) -> float:
        total = Decimal(0)
        for row in rows or []:
            amount = getattr(row, "positionAmt", None)
            if amount is None:
                continue
            try:
                total += Decimal(str(amount))
            except (InvalidOperation, TypeError, ValueError):
                continue
        return float(total)

    def _venue_net(self, snapshot: dict[str, Any]) -> float:
        return self._net_from_position_rows(snapshot["positions"])

    @staticmethod
    def _venue_live_ids(snapshot: dict[str, Any]) -> set[str]:
        ids: set[str] = set()
        for report in snapshot["open_orders"]:
            cid = getattr(report, "clientOrderId", None)
            if cid:
                ids.add(str(cid))
        for report in snapshot["open_algo"]:
            cid = getattr(report, "clientAlgoId", None)
            if cid:
                ids.add(str(cid))
        return ids

    def _in_flight_explains_position(
        self, in_flight: set[str], session_orders: dict[str, Any],
        raw_diff: float, now_ms: float,
    ) -> bool:
        # ``now_ms`` is on the age clock, like the recorded order activity.
        """Only an in-flight order whose possible fills match the difference.

        An order explains a venue-cache position difference only when its
        side is the direction of that difference, its remaining quantity can
        account for it, and its report is still inside the settle window that
        a report normally takes.  An accepted resting stop (waiting at the
        venue, trigger not reached) is excluded by the caller.
        """
        wanted = "BUY" if raw_diff > 0.0 else "SELL"
        for cid in in_flight:
            order = session_orders.get(cid)
            if order is None:
                continue
            last = self._order_activity_ms.get(cid)
            if last is None or now_ms - float(last) >= self._in_flight_ms:
                continue
            order_type = getattr(order, "order_type", None)
            type_name = str(
                getattr(order_type, "name", order_type) or "",
            ).upper()
            if "STOP" in type_name:
                # A stop order whose trigger the price has not reached (an
                # accepted or just submitted replacement) cannot fill.
                continue
            tags = {
                str(tag) for tag in (getattr(order, "tags", None) or ())
            }
            if "RTB-LEG:truth_close" in tags:
                # A truth close is the session trying to repair an uncovered
                # cache quantity; a refused retry must never explain away the
                # very difference it is trying to close.
                continue
            side = getattr(order, "side", None)
            side_name = str(
                getattr(side, "name", side) or "",
            ).upper()
            if side_name != wanted:
                continue
            leaves = _quantity_float(getattr(order, "leaves_qty", None))
            if leaves <= 0.0:
                total = _quantity_float(getattr(order, "quantity", None))
                filled = _quantity_float(getattr(order, "filled_qty", None))
                leaves = max(total - filled, 0.0)
            if leaves <= 0.0:
                continue
            if leaves + 1e-9 >= abs(raw_diff):
                return True
        return False

    def _compare_snapshot(
        self, snapshot: dict[str, Any], now_ms: float,
    ) -> dict[str, Any]:
        session_orders = self._session_orders()
        venue_ids = self._venue_live_ids(snapshot)
        held: set[str] = set()
        try:
            getter = getattr(self._client, "rtb_held_finished_ids", None)
            if callable(getter):
                held = {str(x) for x in getter()}
        except Exception:
            held = set()
        cutoff = self._requested_detection_cutoff_ms
        in_flight: set[str] = set()
        for cid, order in session_orders.items():
            if cid in held:
                in_flight.add(cid)
                continue
            last = self._order_activity_ms.get(cid)
            if last is not None and self._age_now_ms() - last < self._in_flight_ms:
                if not (cutoff is not None and last < cutoff):
                    in_flight.add(cid)
                    continue
            try:
                status = getattr(order, "status", None)
                name = getattr(status, "name", str(status or "")).upper()
            except Exception:
                name = ""
            if name in ("PENDING_UPDATE", "PENDING_CANCEL") and last is None:
                in_flight.add(cid)
        missing = sorted(
            cid for cid in session_orders
            if cid not in venue_ids and cid not in in_flight
        )
        venue_net = self._venue_net(snapshot)
        cache_net = self._cache_net()
        # A stop that the venue still lists as waiting has not filled: its
        # recent activity (a trailing move) cannot explain a difference.
        waiting_stops = {
            str(getattr(report, "clientAlgoId", None))
            for report in snapshot["open_algo"]
        }
        unsettled = in_flight - waiting_stops
        pos_diff = 0.0
        raw_pos_diff = 0.0
        if cache_net is not None:
            raw_diff = round(venue_net - cache_net, 9)
            raw_pos_diff = raw_diff
            if abs(raw_diff) > 1e-9:
                if self._in_flight_explains_position(
                    unsettled, session_orders, raw_diff, self._age_now_ms(),
                ):
                    pos_diff = 0.0  # explained by an order in flight
                else:
                    pos_diff = raw_diff
        anchor_eligible = bool(
            cache_net is not None
            and abs(raw_pos_diff) <= 1e-9
            and not missing
            and not unsettled
        )
        return {
            "missing": missing,
            "position_diff": pos_diff,
            "venue_net": venue_net,
            "cache_net": cache_net,
            "raw_position_diff": raw_pos_diff,
            # Confirmation compares the underlying difference, not whether a
            # transient retry order happened to explain the position half on
            # one read and not the other (same missing orders).  A real
            # position difference is confirmed on its own signature even while
            # trailing replacements make a missing order appear between reads.
            "signature": (
                () if abs(raw_pos_diff) > 1e-9 else tuple(missing),
                raw_pos_diff,
            ),
            "in_flight": sorted(in_flight),
            "difference": bool(missing) or abs(pos_diff) > 1e-9,
            "anchor_eligible": anchor_eligible,
        }

    def _compute_difference(
        self, snapshot: dict[str, Any], now_ms: float,
    ) -> Optional[dict[str, Any]]:
        context = self._compare_snapshot(snapshot, now_ms)
        if not context["difference"]:
            return None
        return context

    @staticmethod
    def _order_trade_ids(order: Any) -> set[str]:
        ids: set[str] = set()
        try:
            for tid in getattr(order, "trade_ids", None) or []:
                if tid is not None:
                    ids.add(str(tid))
        except Exception:
            pass
        if not ids:
            try:
                for event in getattr(order, "events", None) or []:
                    tid = getattr(event, "trade_id", None)
                    if tid is not None:
                        ids.add(str(tid))
            except Exception:
                pass
        return ids

    def _capture_anchor(self, now_ms: float, snapshot: dict[str, Any]) -> None:
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return
        filled: dict[str, float] = {}
        booked_ids: set[str] = set()
        synthetic_repair_net = 0.0
        try:
            orders = cache.orders(instrument_id=self._instrument_id) or []
        except Exception:
            orders = []
        for order in orders:
            if order is None:
                continue
            cid = _cid_text(getattr(order, "client_order_id", None))
            if cid:
                filled[cid] = _quantity_float(getattr(order, "filled_qty", 0.0))
                if cid.startswith("RTB-RECON-POS-"):
                    side = getattr(order, "side", None)
                    side_name = str(
                        getattr(side, "name", side) or "",
                    ).upper()
                    qty = filled[cid]
                    if side_name == "BUY":
                        synthetic_repair_net += qty
                    elif side_name == "SELL":
                        synthetic_repair_net -= qty
            booked_ids.update(self._order_trade_ids(order))
        previous = self._anchor
        if previous is not None and now_ms - previous["ms"] >= ANCHOR_MATURITY_MS:
            self._mature_anchor = previous
        anchor = {
            "ms": float(now_ms),
            "net": float(self._venue_net(snapshot)),
            "filled": filled,
            "booked_trade_ids": booked_ids,
            "synthetic_repair_net": synthetic_repair_net,
        }
        self._anchor = anchor
        cutoff = float(now_ms) - PROOF_ANCHOR_HISTORY_MS
        history = [
            a for a in self._anchor_history
            if isinstance(a, dict) and float(a.get("ms", 0.0)) >= cutoff
        ]
        history.append(anchor)
        self._anchor_history = history[-PROOF_ANCHOR_HISTORY_MAX:]

    # ── single-order report/trades and per-report repair ──────────────────
    async def _single_order_report(
        self, cid: str, order: Any, now_ms: float,
    ) -> tuple[Optional[OrderStatusReport], str]:
        command = GenerateOrderStatusReport(
            instrument_id=self._instrument_id,
            client_order_id=ClientOrderId(cid),
            venue_order_id=None,
            command_id=UUID4(),
            ts_init=int(now_ms * 1_000_000),
        )
        failures: list[BaseException] = []
        report = None
        with _record_query_failures(self._client) as failures:
            try:
                report = await self._client.generate_order_status_report(command)
            except Exception as exc:
                failures.append(exc)
        real_failures = [exc for exc in failures if not _is_no_such_error(exc)]
        if real_failures:
            return None, "query_failed"
        if report is None:
            return None, "not_found"
        if report.client_order_id is None:
            report.client_order_id = ClientOrderId(cid)
        elif _cid_text(report.client_order_id) != cid:
            return None, "mismatched_order"
        return report, "ok"

    async def _single_order_trades(
        self, report: OrderStatusReport, order: Any, now_ms: float,
    ) -> tuple[Optional[list], str]:
        fills, raw_trades, status = await self._collect_order_trades(
            report, order, now_ms,
        )
        if status != "ok":
            return None, status
        self._record_venue_trades(list(raw_trades.values()))
        return fills, "ok"

    async def _collect_order_trades(
        self, report: OrderStatusReport, order: Any, now_ms: float,
    ) -> tuple[Optional[list], dict[str, Any], str]:
        needed = _quantity_float(report.filled_qty)
        if needed <= 1e-12:
            return [], {}, "ok"
        account = _futures_account(self._client)
        if account is None:
            return None, {}, "no_account"
        symbol = self._instrument_id.symbol.value
        order_id: Optional[int] = None
        if report.venue_order_id is not None:
            try:
                order_id = int(str(report.venue_order_id.value))
            except (TypeError, ValueError):
                order_id = None
        kwargs: dict[str, Any] = {"symbol": symbol}
        if order_id is not None:
            kwargs["order_id"] = order_id
        try:
            if order_id is not None and "order_id" not in kwargs:
                trades = await account.query_user_trades(symbol=symbol)
            else:
                try:
                    trades = await account.query_user_trades(**kwargs)
                except TypeError:
                    trades = await account.query_user_trades(symbol=symbol)
        except Exception:
            return None, {}, "query_failed"
        if trades is None:
            return None, {}, "incomplete"
        by_id: dict[str, Any] = {}
        for trade in trades:
            trade_order_id = getattr(trade, "orderId", None)
            if order_id is not None and trade_order_id is not None:
                try:
                    if int(trade_order_id) != order_id:
                        continue
                except (TypeError, ValueError):
                    continue
            trade_key = str(getattr(trade, "id", None) or id(trade))
            by_id.setdefault(trade_key, trade)
        fills = []
        total = 0.0
        try:
            use_position_ids = bool(getattr(self._client, "use_position_ids", False))
        except Exception:
            use_position_ids = False
        for key in sorted(by_id, key=lambda x: (len(x), x)):
            trade = by_id[key]
            try:
                fill = trade.parse_to_fill_report(
                    account_id=self._client.account_id,
                    instrument_id=self._instrument_id,
                    report_id=UUID4(),
                    ts_init=int(now_ms * 1_000_000),
                    use_position_ids=use_position_ids,
                )
            except Exception:
                return None, {}, "trade_parse_failed"
            fills.append(fill)
            total += _quantity_float(fill.last_qty)
        if total + 1e-9 < needed:
            return fills, by_id, "fills_incomplete"
        if total > needed + 1e-9:
            return fills, by_id, "fills_excess"
        return fills, by_id, "ok"

    def _synthetic_missing_report(
        self, cache_order: Any, cid: str, now_ms: float,
    ) -> Optional[OrderStatusReport]:
        try:
            status = getattr(cache_order, "status", None)
            # A proven absence is not a venue rejection. CANCELED allows a
            # later proven fill to enter the Nautilus FSM; REJECTED cannot.
            if cid in getattr(self._client, "_rtb_submit_deadlines", {}):
                self._final_absence_cids.add(cid)
                terminal = OrderStatus.CANCELED
            else:
                terminal = (
                    OrderStatus.REJECTED
                    if status in (OrderStatus.INITIALIZED, OrderStatus.SUBMITTED)
                    else OrderStatus.CANCELED
                )
            quantity = cache_order.quantity
            filled = cache_order.filled_qty
            ts_ns = int(now_ms * 1_000_000)
            venue_order_id = getattr(cache_order, "venue_order_id", None) or VenueOrderId(
                f"RTB-MISSING-{UUID4().value[:13]}",
            )
            price = getattr(cache_order, "price", None)
            has_price = getattr(cache_order, "has_price", False)
            trigger_price = getattr(cache_order, "trigger_price", None)
            has_trigger = getattr(cache_order, "has_trigger_price", False)
            return OrderStatusReport(
                account_id=self._client.account_id,
                instrument_id=self._instrument_id,
                venue_order_id=venue_order_id,
                order_side=cache_order.side,
                order_type=cache_order.order_type,
                time_in_force=cache_order.time_in_force,
                order_status=terminal,
                quantity=quantity,
                filled_qty=filled,
                report_id=UUID4(),
                ts_accepted=ts_ns,
                ts_last=ts_ns,
                ts_init=ts_ns,
                client_order_id=ClientOrderId(cid),
                price=price if has_price else None,
                trigger_price=trigger_price if has_trigger else None,
                trigger_type=(
                    getattr(cache_order, "trigger_type", None)
                    if has_trigger else TriggerType.NO_TRIGGER
                ),
                reduce_only=bool(getattr(cache_order, "is_reduce_only", False)),
            )
        except Exception:
            return None

    def _with_filled(self, report: OrderStatusReport, filled: Any) -> OrderStatusReport:
        clone = OrderStatusReport.__new__(OrderStatusReport)
        clone.__dict__.update(report.__dict__)
        clone.filled_qty = filled
        clone.leaves_qty = clone.quantity.saturating_sub(clone.filled_qty)
        return clone

    async def _resolve_missing_order(
        self, cid: str, order: Any, now_ms: float,
    ) -> bool:
        async with self._order_apply_lock(cid):
            return await self._resolve_missing_order_unlocked(cid, order, now_ms)

    async def _resolve_missing_order_unlocked(
        self, cid: str, order: Any, now_ms: float,
    ) -> bool:
        report, status = await self._single_order_report(cid, order, now_ms)
        if report is not None:
            self._note_watcher_rest_status(cid, report)
        if report is None and status == "not_found":
            report = self._synthetic_missing_report(order, cid, now_ms)
            if report is not None and cid in self._final_absence_cids:
                return await self._apply_order_report(cid, order, report, now_ms)
        if report is None:
            logger.debug(
                "[live] periodic mass status could not resolve %s: %s", cid, status,
            )
            return False
        if getattr(report, "is_open", False):
            return False
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return False
        cache_order = cache.order(ClientOrderId(cid))
        if cache_order is None:
            return False
        current_filled = cache_order.filled_qty
        report_filled = report.filled_qty
        if _quantity_float(current_filled) > _quantity_float(report_filled) + 1e-9:
            logger.debug(
                "[live] periodic mass status stale report for %s: cache filled %s > venue %s",
                cid, current_filled, report_filled,
            )
            return False
        fills, trade_status = await self._single_order_trades(report, cache_order, now_ms)
        if fills is None:
            logger.debug(
                "[live] periodic mass status could not resolve %s trades: %s",
                cid, trade_status,
            )
            return False
        venue_order_id = report.venue_order_id
        if venue_order_id is not None:
            try:
                cache.add_venue_order_id(
                    cache_order.client_order_id, venue_order_id, overwrite=True,
                )
            except Exception:
                pass
        # 1) Non-terminal report at the current cache filled qty: maps the
        #    venue order id and applies quantity/price updates without an
        #    inferred fill.
        intermediate = self._with_filled(report, current_filled)
        try:
            order_status = getattr(cache_order, "status", None)
            if order_status in (
                OrderStatus.INITIALIZED, OrderStatus.SUBMITTED, OrderStatus.ACCEPTED,
            ):
                intermediate.order_status = OrderStatus.ACCEPTED
            else:
                intermediate.order_status = OrderStatus.PARTIALLY_FILLED
            self._engine.reconcile_execution_report(intermediate)
        except Exception as exc:
            logger.debug(
                "[live] periodic mass status intermediate reconcile failed for %s: %s",
                cid, exc,
            )
            return False
        # 2) Each trade once, through the public per-report reconciliation.
        for fill in fills:
            try:
                fill.client_order_id = cache_order.client_order_id
                comm = getattr(fill, "commission", None)
                cur = getattr(getattr(comm, "currency", None), "code", None)
                if comm is not None:
                    self._record_repair_commission(
                        cache_order.client_order_id,
                        getattr(fill, "last_qty", None),
                        getattr(fill, "last_px", None),
                        comm, cur,
                    )
                self._engine.reconcile_execution_report(fill)
            except Exception as exc:
                logger.debug(
                    "[live] periodic mass status fill reconcile failed for %s: %s",
                    cid, exc,
                )
                return False
        cache_order = cache.order(ClientOrderId(cid))
        if cache_order is None:
            return False
        if _quantity_float(cache_order.filled_qty) + 1e-9 < _quantity_float(report_filled):
            return False
        # 3) Terminal report at the now-booked filled qty (never an inferred fill).
        terminal = self._with_filled(report, cache_order.filled_qty)
        try:
            self._engine.reconcile_execution_report(terminal)
        except Exception as exc:
            logger.debug(
                "[live] periodic mass status terminal reconcile failed for %s: %s",
                cid, exc,
            )
            return False
        return True

    def _record_repair_commission(
        self, cid: Any, qty: Any, price: Any, commission: Any,
        currency: Any = None,
    ) -> None:
        record = getattr(self._strategy, "_record_live_repair_commission", None)
        if callable(record):
            try:
                record(cid, qty, price, commission, currency)
            except Exception:
                pass

    def _record_venue_trades(self, trades: Any) -> None:
        """Forward real venue trades to the session's episode ledger (S24)."""
        if self._suppress_trade_recording:
            return
        record = getattr(self._strategy, "record_live_venue_trades", None)
        if callable(record) and isinstance(trades, (list, tuple)) and trades:
            try:
                record(list(trades))
            except Exception:
                pass


    def _lookup_delay_ms(self, failures: int) -> float:
        return min(30_000.0, 1_000.0 * (2 ** min(max(int(failures), 1) - 1, 5)))

    def _note_lookup_failure(self, key: str, now_ms: float) -> None:
        rec = self._lookup_backoff.get(key) or {"failures": 0}
        rec["failures"] = int(rec.get("failures", 0)) + 1
        rec["next_ms"] = float(now_ms) + self._lookup_delay_ms(rec["failures"])
        self._lookup_backoff[key] = rec

    async def _order_cid_at_venue(
        self, order_id: int, now_ms: float,
    ) -> tuple[Optional[str], str]:
        """Client order id of a venue order with its answer authority.

        Authority is ``ok`` (real order report), ``absent`` (authoritative
        -2013/-2011) or ``unknown`` (a transient failure or an active backoff;
        proves nothing).  A failed lookup is never cached as an identity.
        """
        key = str(order_id)
        if key in self._hand_order_cids:
            return self._hand_order_cids[key], "ok"
        backoff_key = "venue_order:" + key
        bo = self._lookup_backoff.get(backoff_key)
        if bo is not None and now_ms < float(bo.get("next_ms") or 0.0):
            return None, "unknown"
        account = _futures_account(self._client)
        symbol = self._instrument_id.symbol.value
        if account is not None:
            query = getattr(account, "query_order", None)
            if callable(query):
                try:
                    report = await query(symbol=symbol, order_id=order_id)
                    cid = getattr(report, "clientOrderId", None)
                    if cid is None:
                        cid = getattr(report, "client_order_id", None)
                    if cid is not None:
                        text = str(getattr(cid, "value", cid))
                        if text and text != "None":
                            self._hand_order_cids[key] = text
                            self._lookup_backoff.pop(backoff_key, None)
                            return text, "ok"
                    self._note_lookup_failure(backoff_key, now_ms)
                    return None, "unknown"
                except Exception as exc:
                    if _is_no_such_error(exc):
                        self._lookup_backoff.pop(backoff_key, None)
                        return None, "absent"
                    self._note_lookup_failure(backoff_key, now_ms)
                    return None, "unknown"
        try:
            from nautilus_trader.execution.messages import GenerateOrderStatusReport
            from nautilus_trader.model.identifiers import VenueOrderId, UUID4 as _NsUUID4
            command = GenerateOrderStatusReport(
                instrument_id=self._instrument_id,
                client_order_id=None,
                venue_order_id=VenueOrderId(str(order_id)),
                command_id=_NsUUID4(),
                ts_init=int(now_ms * 1_000_000),
            )
        except Exception:
            return None, "unknown"
        with _record_query_failures(self._client):
            try:
                report = await self._client.generate_order_status_report(command)
            except Exception as exc:
                if _is_no_such_error(exc):
                    return None, "absent"
                self._note_lookup_failure(backoff_key, now_ms)
                return None, "unknown"
        if report is None:
            authority = "unknown"
            lookup = getattr(self._client, "rtb_lookup_authority", None)
            if callable(lookup):
                try:
                    authority = str(lookup("v:" + key) or "unknown")
                except Exception:
                    authority = "unknown"
            if authority == "absent":
                self._lookup_backoff.pop(backoff_key, None)
                return None, "absent"
            if authority == "unknown":
                self._note_lookup_failure(backoff_key, now_ms)
            return None, "unknown"
        cid = getattr(report, "client_order_id", None)
        if cid is None:
            return None, "unknown"
        text = str(getattr(cid, "value", cid))
        if not text or text == "None":
            return None, "unknown"
        self._hand_order_cids[key] = text
        self._lookup_backoff.pop(backoff_key, None)
        return text, "ok"

    @staticmethod
    def _open_stretch_has_session_trade(
        venue_net: float, trades: list[Any], vid_to_cid: dict[str, str],
    ) -> bool:
        """True when the open stretch since the venue's last flat moment
        includes a trade of a session order.

        The walk goes backwards from the open quantity and stops at the last
        flat moment, which may sit inside a trade that crossed zero.  A
        session trade inside that stretch means the venue was never flat when
        the hand order joined (S24): the rest is the intervened episode and
        must be protected.
        """
        running = float(venue_net)
        ordered = sorted(
            trades,
            key=lambda t: (
                int(getattr(t, "time", 0) or 0),
                int(getattr(t, "id", 0) or 0),
            ),
            reverse=True,
        )
        for trade in ordered:
            if abs(running) <= 1e-9:
                return False
            if str(getattr(trade, "orderId", None)) in vid_to_cid:
                return True
            try:
                qty = float(getattr(trade, "qty", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if qty <= 0.0:
                continue
            signed = qty if bool(getattr(trade, "buyer", False)) else -qty
            before = running
            running = before - signed
            if abs(running) <= 1e-9 or before * running < 0.0:
                # The last flat moment is at or inside this foreign trade.
                return False
        return False

    async def _foreign_hand_trades(
        self, pos_diff: float, trades: list[Any], maps: dict[str, Any],
        now_ms: float,
    ) -> Optional[tuple[float, list[dict[str, Any]]]]:
        """The difference is a hand position the venue knows by its own orders.

        Only when the session cache is flat: every proving unknown trade must
        belong to a venue order with a client order id that is not a session
        order, or no compatible own entry with an unresolved outcome may
        explain it (then it is ambiguous, not hand).  A lookup failure alone
        never classifies a trade as foreign while an own entry could explain
        it, and every await is followed by a fresh activity/net check before
        anything is written.
        """
        self._proof_stale = False
        cache_net = self._cache_net()
        if cache_net is None or abs(cache_net) > 1e-9:
            return None
        vid_to_cid = maps.get("vid_to_cid") or {}
        session_cids = {str(v) for v in vid_to_cid.values() if v} | self._final_absence_cids
        want_buy = pos_diff > 0
        left = abs(float(pos_diff))
        selected: list[tuple[Any, float]] = []
        for trade in sorted(
            trades,
            key=lambda t: (
                int(getattr(t, "time", 0) or 0),
                int(getattr(t, "id", 0) or 0),
            ),
        ):
            oid = str(getattr(trade, "orderId", None))
            if oid in vid_to_cid:
                continue
            if bool(getattr(trade, "buyer", False)) != want_buy:
                continue
            try:
                qty = float(trade.qty)
            except (TypeError, ValueError):
                continue
            if qty <= 0.0:
                continue
            take = min(left, qty)
            selected.append((trade, take))
            left -= take
            if left <= 1e-9:
                break
        if not selected or left > 1e-9:
            return None
        if self._open_stretch_has_session_trade(
            float(cache_net) + float(pos_diff), trades, vid_to_cid,
        ):
            # The hand order joined a position of the bot and the bot closed
            # its own part before the read: the venue was never flat, so the
            # rest is still the intervened episode (S24) and must be protected.
            return None
        groups: dict[str, list[tuple[Any, float]]] = {}
        for trade, take in selected:
            oid = str(getattr(trade, "orderId", None))
            groups.setdefault(oid, []).append((trade, take))
        used_own: dict[str, float] = {}
        foreign_by_oid: dict[str, str] = {}
        guard_seq = self._activity_seq
        guard_net = self._cache_net()
        for oid, items in groups.items():
            if oid in vid_to_cid:
                continue
            try:
                order_id = int(oid)
            except (TypeError, ValueError):
                return None
            seq_before = self._activity_seq
            net_before = self._cache_net()
            cid, authority = await self._order_cid_at_venue(order_id, now_ms)
            latest_net = self._cache_net()
            if (
                self._activity_seq != seq_before
                or latest_net is None
                or net_before is None
                or abs(latest_net - net_before) > 1e-9
            ):
                self._proof_stale = True
                return None
            buyer = bool(getattr(items[0][0], "buyer", False))
            side = "BUY" if buyer else "SELL"
            group_qty = sum(float(take) for _trade, take in items)
            if cid:
                if is_net_cid(cid):
                    return None  # our net fired: not a hand position
                if cid in session_cids:
                    # A real venue answer links this trade to an own session
                    # order: identity is confirmed (not foreign).
                    try:
                        cache_obj = getattr(self._strategy, "cache", None)
                        if cache_obj is not None:
                            cache_obj.add_venue_order_id(
                                ClientOrderId(cid), VenueOrderId(oid),
                                overwrite=True,
                            )
                    except Exception:
                        pass
                    if cid in self._final_absence_cids:
                        self._late_absence_venue_to_cid[oid] = cid
                    self._own_trade_identity_cid = cid
                    return None
                foreign_by_oid[oid] = cid
                continue
            own = self._unresolved_own_orders(
                side, group_qty, maps=maps, trades=trades, used=used_own,
            )
            if own:
                chosen_cid = own[0][0]
                self._ambiguous_entry_cid = chosen_cid
                used_own[chosen_cid] = used_own.get(chosen_cid, 0.0) + group_qty
                self._ownership_identity_unconfirmed = True
                return None
            if authority == "absent":
                # Authoritative -2013 with no foreign identity: leave the
                # unknown trade to the established net position proof.
                return None
            foreign_by_oid[oid] = f"FOREIGN-VENUE-{oid}"
        if (
            self._activity_seq != guard_seq
            or self._cache_net() is None
            or guard_net is None
            or abs(self._cache_net() - guard_net) > 1e-9
        ):
            self._proof_stale = True
            return None
        records: list[dict[str, Any]] = []
        for trade, take in selected:
            oid = str(getattr(trade, "orderId", None))
            cid = foreign_by_oid.get(oid)
            if not cid:
                return None
            try:
                order_id = int(getattr(trade, "orderId", 0) or 0)
                qty = float(getattr(trade, "qty", 0.0) or 0.0)
                px = float(getattr(trade, "price", 0.0) or 0.0)
            except (TypeError, ValueError):
                return None
            if qty <= 0.0 or px <= 0.0:
                return None
            comm = getattr(trade, "commission", 0.0)
            ccy = getattr(trade, "commissionAsset", None)
            ts = int(getattr(trade, "time", 0) or 0)
            if 0 < ts < 10 ** 14:
                ts *= 1_000_000
            buyer = bool(getattr(trade, "buyer", False))
            records.append({
                "trade_id": str(getattr(trade, "id", "") or ""),
                "order_id": str(order_id),
                "cid": cid,
                "qty": take if take < qty - 1e-12 else qty,
                "price": px,
                "side": "BUY" if buyer else "SELL",
                "commission": float(comm or 0.0),
                "commission_currency": str(ccy).upper() if ccy else None,
                "ts": ts,
                "own": False,
                "synthetic": False,
            })
        return float(pos_diff), records

    def _record_foreign_hand(self, pos_diff: float, records: list[dict[str, Any]]) -> None:
        record = getattr(self._strategy, "record_live_foreign_hand", None)
        if callable(record):
            try:
                record(pos_diff, records)
            except Exception:
                pass
    def _unbooked_trade_price(
        self, pos_diff: float, trades: list[Any],
    ) -> Optional[Decimal]:
        """Volume-weighted price of the venue trades that prove the difference."""
        maps = self._order_maps()
        if maps is None:
            return None
        vid_to_cid = maps["vid_to_cid"]
        want_buy = pos_diff > 0
        left = abs(float(pos_diff))
        qty_sum = 0.0
        notional = 0.0
        for trade in sorted(
            trades,
            key=lambda t: (int(getattr(t, "time", 0) or 0), int(getattr(t, "id", 0) or 0)),
        ):
            key = str(getattr(trade, "orderId", None))
            cid = vid_to_cid.get(key)
            if cid is not None:
                # A session order's own trades are booked on that order.
                continue
            buyer = bool(getattr(trade, "buyer", False))
            if buyer != want_buy:
                continue
            try:
                qty = float(trade.qty)
                px = float(trade.price)
            except (TypeError, ValueError):
                continue
            if qty <= 0.0 or px <= 0.0 or not math.isfinite(px):
                continue
            take = min(left, qty)
            qty_sum += take
            notional += take * px
            left -= take
            if left <= 1e-9:
                break
        if qty_sum <= 1e-12 or left > 1e-9:
            return None
        price = notional / qty_sum
        return Decimal(str(price))

    async def _resolve_position_diff(
        self, pos_diff: float, snapshot: dict[str, Any], now_ms: float,
        *, proven_price: Optional[Decimal] = None,
        trades: Optional[list[Any]] = None,
    ) -> bool:
        """Resolve a remaining position difference in the direction of venue.

        The reconciliation fill is attached to the session's existing position
        id (venue_position_id of the open position), never a fresh EXTERNAL
        position id.  The synthetic order uses a reserved client id prefix so
        the strategy does not mistake it for a stale trade and trade back.
        """
        if abs(pos_diff) <= 1e-9:
            return True
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return False
        instrument = cache.instrument(self._instrument_id)
        if instrument is None:
            return False
        open_positions = cache.positions_open(
            instrument_id=self._instrument_id,
        ) or []
        existing_id = None
        avg_px = None
        for position in open_positions:
            existing_id = getattr(position, "id", None)
            avg_px = getattr(position, "avg_px_open", None)
            if existing_id is not None:
                break
        if existing_id is None:
            existing_id = PositionId(f"{self._instrument_id}-BOTH")
        if avg_px is None:
            last = getattr(self._strategy, "_last_trade_price", None)
            if last is not None:
                try:
                    avg_px = Decimal(str(last))
                except Exception:
                    avg_px = None
        if proven_price is not None:
            avg_px = proven_price
        if avg_px is None:
            avg_px = Decimal("0")
        qty = instrument.make_qty(abs(pos_diff))
        side = OrderSide.BUY if pos_diff > 0 else OrderSide.SELL
        suffix = UUID4().value
        report = OrderStatusReport(
            account_id=self._client.account_id,
            instrument_id=self._instrument_id,
            venue_order_id=VenueOrderId(f"RTB-RECON-{suffix[:13]}"),
            order_side=side,
            order_type=OrderType.MARKET,
            time_in_force=TimeInForce.GTC,
            order_status=OrderStatus.FILLED,
            quantity=qty,
            filled_qty=qty,
            report_id=UUID4(),
            ts_accepted=int(now_ms * 1_000_000),
            ts_last=int(now_ms * 1_000_000),
            ts_init=int(now_ms * 1_000_000),
            client_order_id=ClientOrderId(f"RTB-RECON-POS-{suffix[:13]}"),
            venue_position_id=existing_id,
            price=instrument.make_price(avg_px),
            avg_px=avg_px,
        )
        engine = self._engine
        existing_claim = None
        try:
            existing_claim = engine.get_external_order_claim(self._instrument_id)
        except Exception:
            existing_claim = None
        claims = getattr(self._strategy, "external_order_claims", None)
        added_claim = False
        if existing_claim is None and claims is not None:
            try:
                if self._instrument_id not in claims:
                    claims.append(self._instrument_id)
                    added_claim = True
                    register = getattr(engine, "register_external_order_claims", None)
                    if callable(register):
                        register(self._strategy)
            except Exception:
                added_claim = False
        if proven_price is not None and trades:
            commission = 0.0
            currency = None
            maps = self._order_maps() or {"vid_to_cid": {}}
            left = abs(float(pos_diff))
            want_buy = pos_diff > 0
            for trade in sorted(
                trades,
                key=lambda t: (
                    int(getattr(t, "time", 0) or 0),
                    int(getattr(t, "id", 0) or 0),
                ),
            ):
                key = str(getattr(trade, "orderId", None))
                if maps["vid_to_cid"].get(key) is not None:
                    continue
                if bool(getattr(trade, "buyer", False)) != want_buy:
                    continue
                try:
                    tqty = float(trade.qty)
                except (TypeError, ValueError):
                    continue
                if tqty <= 0.0:
                    continue
                take = min(left, tqty)
                try:
                    full_comm = float(getattr(trade, "commission", 0.0) or 0.0)
                except (TypeError, ValueError):
                    full_comm = 0.0
                commission += full_comm * (take / tqty)
                currency = getattr(trade, "commissionAsset", currency) or currency
                left -= take
                if left <= 1e-9:
                    break
            if commission > 0.0:
                self._record_repair_commission(
                    report.client_order_id, qty, avg_px, commission, currency,
                )
        if self._suppress_trade_recording or self._discard_hand_stop_cids:
            self._discard_hand_stop_fills()
        try:
            engine.reconcile_execution_report(report)
        except Exception as exc:
            logger.debug("[live] periodic mass status position reconcile failed: %s", exc)
            return False
        finally:
            if added_claim:
                try:
                    if self._instrument_id in claims:
                        claims.remove(self._instrument_id)
                except Exception:
                    pass
                try:
                    mapping = getattr(engine, "_external_order_claims", None)
                    if (
                        isinstance(mapping, dict)
                        and mapping.get(self._instrument_id) == self._strategy.id
                    ):
                        mapping.pop(self._instrument_id, None)
                except Exception:
                    pass
        self._anchor_history = []
        self._mature_anchor = None
        self._anchor = None
        return True

    async def _session_trades_since_anchor(
        self, now_ms: float, anchor: Optional[dict[str, Any]] = None,
    ) -> Optional[list]:
        """Venue trades in the rolling-anchor window, paged; None if partial."""
        anchor = self._anchor if anchor is None else anchor
        if not isinstance(anchor, dict):
            return None
        anchor_ms = anchor.get("ms")
        if anchor_ms is None or not math.isfinite(float(anchor_ms)):
            return None
        account = _futures_account(self._client)
        method = getattr(account, "query_user_trades", None)
        if not callable(method):
            return None
        symbol = self._instrument_id.symbol.value
        end_ms = float(now_ms) if math.isfinite(float(now_ms)) else float(anchor_ms)
        if end_ms < float(anchor_ms):
            end_ms = float(anchor_ms)
        window_start = max(0.0, float(anchor_ms) - USER_TRADES_OVERLAP_MS)
        limit = USER_TRADES_PAGE_LIMIT
        trades: list[Any] = []
        seen: set[str] = set()
        queries_used = 0
        chunk_start = float(window_start)
        while chunk_start <= end_ms and queries_used < MAX_USER_TRADES_PAGES:
            chunk_end = min(end_ms, chunk_start + float(USER_TRADES_MAX_WINDOW_MS))
            chunk_start_i = int(math.floor(chunk_start))
            chunk_end_i = int(math.ceil(chunk_end))
            from_id: Optional[int] = None
            previous_max_id: Optional[int] = None
            chunk_done = False
            while not chunk_done:
                if queries_used >= MAX_USER_TRADES_PAGES:
                    return None
                if from_id is None:
                    kwargs = {
                        "symbol": symbol,
                        "start_time": chunk_start_i,
                        "end_time": chunk_end_i,
                        "limit": limit,
                    }
                else:
                    kwargs = {
                        "symbol": symbol,
                        "from_id": int(from_id),
                        "limit": limit,
                    }
                queries_used += 1
                try:
                    page = await method(**kwargs)
                except Exception:
                    return None
                if page is None or not isinstance(page, (list, tuple)):
                    return None
                raw = list(page)
                max_id: Optional[int] = None
                new_count = 0
                has_after_chunk = False
                for trade in raw:
                    tid = getattr(trade, "id", None)
                    try:
                        tid_int = int(tid) if tid is not None else None
                    except (TypeError, ValueError):
                        tid_int = None
                    if tid_int is not None:
                        if previous_max_id is not None and tid_int <= previous_max_id:
                            continue
                        if max_id is None or tid_int > max_id:
                            max_id = tid_int
                    ttime = getattr(trade, "time", None)
                    if ttime is not None:
                        try:
                            tval = int(ttime)
                        except (TypeError, ValueError):
                            tval = None
                        if tval is not None:
                            if tval > chunk_end_i:
                                has_after_chunk = True
                                continue
                            if tval < int(math.floor(window_start)):
                                continue
                    key = (
                        str(tid_int) if tid_int is not None else
                        "|".join(str(getattr(trade, f, None)) for f in (
                            "orderId", "time", "qty", "price",
                        ))
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    trades.append(trade)
                    new_count += 1
                if len(raw) < limit:
                    chunk_done = True
                    break
                if (
                    new_count <= 0
                    or max_id is None
                    or (previous_max_id is not None and max_id <= previous_max_id)
                ):
                    if from_id is None and len(raw) > limit:
                        # Non-conforming server returned more than one page in
                        # one complete answer.
                        self._record_venue_trades(trades)
                        return trades
                    return None  # truncated / no paging progress
                if has_after_chunk:
                    chunk_done = True
                    break
                previous_max_id = max_id
                from_id = max_id + 1
            if chunk_end >= end_ms:
                break
            chunk_start = chunk_end + 1.0
        if chunk_start <= end_ms and queries_used >= MAX_USER_TRADES_PAGES:
            return None
        self._record_venue_trades(trades)
        return trades

    def _order_maps(self) -> Optional[dict[str, Any]]:
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return None
        filled_by_cid: dict[str, float] = {}
        vid_to_cid: dict[str, str] = {}
        trade_ids_by_cid: dict[str, set[str]] = {}
        synthetic_cids: set[str] = set()
        synthetic_repair_net = 0.0
        try:
            orders = cache.orders(instrument_id=self._instrument_id) or []
        except Exception:
            return None
        client_synthetic: set[str] = set()
        getter = getattr(self._client, "rtb_synthetic_algo_booked_ids", None)
        if callable(getter):
            try:
                client_synthetic = {str(x) for x in getter()}
            except Exception:
                client_synthetic = set()
        else:
            raw = getattr(self._client, "_rtb_algo_synthetic_booked", None)
            if raw:
                client_synthetic = {str(x) for x in raw}
        for order in orders:
            if order is None:
                continue
            cid = _cid_text(getattr(order, "client_order_id", None))
            if not cid:
                continue
            filled_by_cid[cid] = _quantity_float(getattr(order, "filled_qty", 0.0))
            tids = self._order_trade_ids(order)
            trade_ids_by_cid[cid] = tids
            if cid in client_synthetic or any(
                str(tid).upper().startswith("ALGO-") for tid in tids
            ):
                synthetic_cids.add(cid)
            vids = {str(v) for v in (getattr(order, "venue_order_ids", None) or [])}
            vid = getattr(order, "venue_order_id", None)
            if vid is not None:
                vids.add(str(vid))
            for key in vids:
                vid_to_cid[key] = cid
            if cid.startswith("RTB-RECON-POS-"):
                # A position repair already booked part of the unknown trades:
                # never count those quantities twice in the net proof.
                side = getattr(order, "side", None)
                side_name = str(
                    getattr(side, "name", side) or "",
                ).upper()
                qty = filled_by_cid.get(cid, 0.0)
                if side_name == "BUY":
                    synthetic_repair_net += qty
                elif side_name == "SELL":
                    synthetic_repair_net -= qty
        vid_to_cid.update(self._late_absence_venue_to_cid)
        return {
            "filled_by_cid": filled_by_cid,
            "vid_to_cid": vid_to_cid,
            "trade_ids_by_cid": trade_ids_by_cid,
            "synthetic_cids": synthetic_cids,
            "synthetic_repair_net": synthetic_repair_net,
        }

    def _unbooked_from_trades(
        self, anchor: dict[str, Any], trades: list[Any],
        filled_by_cid: dict[str, float], vid_to_cid: dict[str, str],
        synthetic_repair_net: float = 0.0,
    ) -> float:
        anchor_ms = float(anchor.get("ms", 0.0))
        window_start_ms = anchor_ms - USER_TRADES_OVERLAP_MS
        booked_at_anchor = anchor.get("booked_trade_ids") or set()
        anchor_filled = anchor.get("filled") or {}
        per_order: dict[str, float] = {}
        for trade in trades:
            tid = getattr(trade, "id", None)
            if tid is not None and str(tid) in booked_at_anchor:
                continue
            ttime = getattr(trade, "time", None)
            if ttime is not None:
                try:
                    if int(ttime) < int(math.floor(window_start_ms)):
                        continue
                except (TypeError, ValueError):
                    pass
            sign = 1.0 if getattr(trade, "buyer", False) else -1.0
            key = str(getattr(trade, "orderId", None))
            per_order[key] = per_order.get(key, 0.0) + sign * float(trade.qty)
        total = 0.0
        for key, qty in per_order.items():
            booked_since = 0.0
            cid = vid_to_cid.get(key)
            if cid is not None:
                current = filled_by_cid.get(cid, 0.0)
                base = _quantity_float(anchor_filled.get(cid, 0.0))
                booked_since = max(current - base, 0.0)
            missing = abs(qty) - booked_since
            if missing > 1e-9:
                total += missing if qty > 0 else -missing
        drift = float(synthetic_repair_net) - float(
            anchor.get("synthetic_repair_net", 0.0) or 0.0
        )
        total -= drift
        return round(total, 9)

    async def _unbooked_venue_qty(
        self, now_ms: Optional[float] = None,
        anchor: Optional[dict[str, Any]] = None,
    ) -> Optional[float]:
        """Signed venue quantity since the rolling anchor not booked by cache.

        Used by the unknown-order net proof and by direct probes; the primary
        repair path also books every missing trade of a session order by its
        own trade id.
        """
        anchor = self._anchor if anchor is None else anchor
        if not isinstance(anchor, dict):
            return None
        if now_ms is None:
            now_ms = self._last_now_ms or self._exchange_now_ms()
        trades = await self._session_trades_since_anchor(float(now_ms), anchor)
        if trades is None:
            return None
        maps = self._order_maps()
        if maps is None:
            return None
        return self._unbooked_from_trades(
            anchor, trades, maps["filled_by_cid"], maps["vid_to_cid"],
            maps.get("synthetic_repair_net", 0.0),
        )

    def _proof_anchors(self) -> list[dict[str, Any]]:
        seen: set[int] = set()
        anchors: list[dict[str, Any]] = []
        candidates: list[Any] = []
        candidates.extend(reversed(self._anchor_history))
        candidates.append(self._anchor)
        candidates.append(self._mature_anchor)
        for anchor in candidates:
            if not isinstance(anchor, dict) or id(anchor) in seen:
                continue
            seen.add(id(anchor))
            ms = anchor.get("ms")
            try:
                if ms is None or not math.isfinite(float(ms)):
                    continue
            except (TypeError, ValueError):
                continue
            anchors.append(anchor)
        anchors.sort(key=lambda a: float(a.get("ms", 0.0)), reverse=True)
        if not anchors and self._session_first_activity_ms is not None:
            # No clean read ever anchored the session (a foreign position was
            # there from the start): prove over the session's own window.
            anchors = [{
                "ms": max(0.0, float(self._session_first_activity_ms) - 1000.0),
            }]
        return anchors

    async def _fetch_proof_trades(
        self, now_ms: float,
    ) -> Optional[list[Any]]:
        anchors = self._proof_anchors()
        if not anchors:
            # No clean read ever anchored the session (a foreign position was
            # there from the first read): prove over the session's own window.
            first = self._session_first_activity_ms
            if first is None:
                first = float(now_ms) - float(PROOF_ANCHOR_HISTORY_MS)
            anchors = [{"ms": max(0.0, float(first) - 1000.0)}]
        oldest = min(anchors, key=lambda a: float(a.get("ms", 0.0))) if anchors else None
        tried: set[int] = set()
        for anchor in (oldest, anchors[0]):
            if anchor is None or id(anchor) in tried:
                continue
            tried.add(id(anchor))
            trades = await self._session_trades_since_anchor(float(now_ms), anchor)
            if trades is not None:
                return trades
        return None

    def _book_missing_session_trades(
        self, trades: list[Any], now_ms: float,
    ) -> int:
        """Book every venue trade of a session order whose trade id cache lacks.

        This is the primary proof path: each venue trade carries its order id
        and trade id, so it is booked on that order itself (never as a separate
        position fill).  Orders with a synthetic ALGO fill already booked the
        quantity under another trade id and are left untouched.
        """
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return 0
        maps = self._order_maps()
        if maps is None:
            return 0
        vid_to_cid = maps["vid_to_cid"]
        booked_ids = {k: set(v) for k, v in maps["trade_ids_by_cid"].items()}
        synthetic = set(maps["synthetic_cids"])
        def sort_key(trade: Any) -> tuple:
            ttime = getattr(trade, "time", 0) or 0
            tid = getattr(trade, "id", 0) or 0
            try:
                ttime = int(ttime)
            except (TypeError, ValueError):
                ttime = 0
            try:
                tid = int(tid)
            except (TypeError, ValueError):
                tid = 0
            return (ttime, tid)
        booked = 0
        for trade in sorted(trades, key=sort_key):
            tid = getattr(trade, "id", None)
            tid_text = str(tid) if tid is not None else None
            key = str(getattr(trade, "orderId", None))
            cid = vid_to_cid.get(key)
            if cid is None or cid in synthetic:
                continue
            if tid_text is None:
                continue
            if tid_text in booked_ids.get(cid, set()):
                continue
            order = cache.order(ClientOrderId(cid))
            if order is None:
                continue
            if (
                str(getattr(order, "strategy_id", "")) == "EXTERNAL"
                or tid_text in self._order_trade_ids(order)
                or any(
                    str(t).upper().startswith("ALGO-")
                    for t in self._order_trade_ids(order)
                )
            ):
                continue
            try:
                fill = trade.parse_to_fill_report(
                    account_id=self._client.account_id,
                    instrument_id=self._instrument_id,
                    report_id=UUID4(),
                    ts_init=int(now_ms * 1_000_000),
                    use_position_ids=bool(
                        getattr(self._client, "use_position_ids", False),
                    ),
                )
                fill.client_order_id = order.client_order_id
                comm = getattr(fill, "commission", None)
                cur = getattr(getattr(comm, "currency", None), "code", None)
                if comm is not None:
                    self._record_repair_commission(
                        order.client_order_id,
                        getattr(trade, "qty", None),
                        getattr(trade, "price", None),
                        comm, cur or getattr(trade, "commissionAsset", None),
                    )
                self._engine.reconcile_execution_report(fill)
                booked_ids.setdefault(cid, set()).add(tid_text)
                booked += 1
            except Exception as exc:
                logger.debug(
                    "[live] periodic mass status trade %s of %s not booked: %s",
                    tid, cid, exc,
                )
        return booked

    def _prove_unknown_trades(
        self, remaining: float, trades: list[Any],
        filled_by_cid: dict[str, float], vid_to_cid: dict[str, str],
        synthetic_repair_net: float = 0.0,
    ) -> bool:
        for anchor in self._proof_anchors():
            unbooked = self._unbooked_from_trades(
                anchor, trades, filled_by_cid, vid_to_cid,
                synthetic_repair_net,
            )
            if abs(unbooked - remaining) <= 1e-9:
                return True
        return False

    def _provisional_owner(self) -> Any:
        getter = getattr(self._strategy, "_protection_owner", None)
        if callable(getter):
            try:
                return getter()
            except Exception:
                return None
        return None

    def _provisional_status(self) -> Optional[dict[str, Any]]:
        owner = self._provisional_owner()
        getter = getattr(owner, "provisional_stop_status", None)
        if callable(getter):
            try:
                value = getter()
                if isinstance(value, dict):
                    return value
            except Exception:
                pass
        return None

    def _clear_identity_state(self, outcome: str, now_ms: float) -> None:
        was = bool(self._ownership_identity_unconfirmed)
        self._ownership_identity_unconfirmed = False
        if outcome == "flat":
            self._hand_position_expected = False
        self._provisional_identity_cid = None
        self._ambiguous_entry_cid = None
        self._identity_unconfirmed_since_ms = None
        self._identity_unconfirmed_attempts = 0
        self._identity_last_log_ms = None
        if was:
            logger.warning(
                "[live] venue order identity resolved (%s); provisional "
                "protection ends and entries may resume (S6/S19/S24)",
                outcome,
            )

    def _capture_hand_stop_cids(self) -> None:
        state = self._prov_owner_state()
        if not isinstance(state, dict) or not state.get("fill_seen"):
            return
        for key in ("cid", "pending_cid", "last_cid"):
            cid = _cid_text(state.get(key))
            if cid:
                self._discard_hand_stop_cids.add(cid)
        for cid in state.get("retiring") or []:
            text = _cid_text(cid)
            if text:
                self._discard_hand_stop_cids.add(text)

    def _discard_hand_stop_fills(self) -> None:
        """Hand/flat resolution: the provisional stop fill is not counted (S24).

        A hand position opened while the bot is flat is not adopted and not
        counted.  The provisional stop that happened to fill during doubt must
        not become a strategy episode trade in the cache/journal.
        """
        if not self._discard_hand_stop_cids:
            return
        strategy = self._strategy
        cache = getattr(strategy, "cache", None)
        events = getattr(strategy, "native_order_events", None)
        for cid in list(self._discard_hand_stop_cids):
            order = None
            if cache is not None:
                try:
                    order = cache.order(ClientOrderId(cid))
                except Exception:
                    order = None
            filled = _quantity_float(getattr(order, "filled_qty", None)) if order is not None else 0.0
            if order is not None and filled > 1e-12 and not getattr(order, "is_open", False):
                try:
                    cache.purge_order(ClientOrderId(cid))
                except Exception:
                    pass
            if isinstance(events, list):
                events[:] = [
                    item for item in events
                    if _cid_text((item or {}).get("client_order_id")) != cid
                ]
            self._discard_hand_stop_cids.discard(cid)

    def resolve_order_identity(
        self, outcome: str, now_ms: Optional[float] = None,
    ) -> None:
        """Resolve the ambiguous own-entry/provisional-stop episode."""
        now = float(now_ms if now_ms is not None else (self._last_now_ms or 0.0))
        owner = self._provisional_owner()
        if outcome in ("foreign", "flat"):
            self._capture_hand_stop_cids()
        if outcome == "confirmed":
            adopt = getattr(owner, "adopt_provisional_stop", None)
            if callable(adopt):
                try:
                    adopt(now, notify=False)
                except Exception:
                    pass
        elif outcome in ("foreign", "flat"):
            cancel = getattr(owner, "cancel_provisional_stop", None)
            if callable(cancel):
                try:
                    cancel(now, reason=outcome)
                except Exception:
                    pass
        self._clear_identity_state(outcome, now)

    def _identity_confirmed_by_own_fill(self) -> bool:
        """An own entry is confirmed only once the strategy tracks its fill.

        A cache order filled_qty updated by a repair is not yet a booked trade
        (its OrderFilled event may still be queued); resolving then would let
        protection see an untracked venue net and send an extra truth close.
        """
        trade = getattr(self._strategy, "_native_open_trade", None)
        cid = self._ambiguous_entry_cid
        if cid:
            if (
                isinstance(trade, dict)
                and _cid_text(trade.get("entry_client_order_id")) == cid
                and getattr(self._strategy, "_current_position", None) is not None
            ):
                return True
            return False
        if isinstance(trade, dict) and trade.get("status", "OPEN") == "OPEN":
            entry_cid = _cid_text(trade.get("entry_client_order_id"))
            if entry_cid:
                for order in self._session_cache_orders_all():
                    if _cid_text(getattr(order, "client_order_id", None)) != entry_cid:
                        continue
                    if bool(getattr(order, "is_reduce_only", False)):
                        continue
                    if _quantity_float(getattr(order, "filled_qty", None)) > 1e-9:
                        return True
        return False

    def _ambiguous_candidate_filled(self) -> bool:
        cid = self._ambiguous_entry_cid
        if not cid:
            return False
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return False
        try:
            order = cache.order(ClientOrderId(cid))
        except Exception:
            order = None
        return bool(
            order is not None
            and not bool(getattr(order, "is_reduce_only", False))
            and _quantity_float(getattr(order, "filled_qty", None)) > 1e-9
        )

    def _candidate_has_no_fill(self, cid: str) -> bool:
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return False
        try:
            order = cache.order(ClientOrderId(cid))
        except Exception:
            order = None
        if order is None:
            return True
        if bool(getattr(order, "is_reduce_only", False)):
            return False
        return _quantity_float(getattr(order, "filled_qty", None)) <= 1e-12

    def _candidate_report_overdue(self, cid: str, now_ms: float) -> bool:
        """Only protect early on a first read when a report is really late.

        A freshly submitted order/event (age below this) can still reach the
        strategy normally; issuing a provisional stop then would race the
        normal report and change a healthy session's order flow.
        """
        last = self._order_activity_ms.get(str(cid))
        if last is None:
            return True
        try:
            age = self._age_now_ms() - float(last)
        except (TypeError, ValueError):
            return True
        return age >= 2_000.0

    def _note_identity_wait(self, now_ms: float) -> None:
        self._identity_unconfirmed_attempts += 1
        critical = self._identity_unconfirmed_attempts >= UNPROVED_CRITICAL_ATTEMPTS
        last = self._identity_last_log_ms
        if critical and (last is None or now_ms - last >= UNPROVED_CRITICAL_INTERVAL_MS):
            self._identity_last_log_ms = now_ms
            prov = self._provisional_status() or {}
            logger.critical(
                "[live] venue order identity still unresolved after %d attempts "
                "(entries held: mass_status_order_identity_unproved; provisional "
                "stop %s side=%s qty=%s trigger=%s). Operator: verify the venue "
                "position and provisional stop by hand; do not assume it is flat.",
                self._identity_unconfirmed_attempts,
                prov.get("client_order_id"),
                prov.get("side"),
                prov.get("quantity"),
                prov.get("trigger_price"),
            )
        attempts = max(1, int(self._identity_unconfirmed_attempts))
        delay = min(16_000.0, 1_000.0 * (2 ** min(attempts - 1, 4)))
        self._repair_not_before_ms = float(now_ms) + delay

    def _prov_owner_apply(self, event: str, **payload: Any) -> list[dict[str, Any]]:
        owner = self._provisional_owner()
        dispatch = getattr(owner, "_prov_dispatch", None)
        if not callable(dispatch):
            return []
        try:
            result = dispatch(event, **payload)
            return result if isinstance(result, list) else []
        except Exception as exc:
            logger.debug("[live] provisional state event %s failed: %s", event, exc)
            return []

    def _prov_owner_state(self) -> Optional[dict[str, Any]]:
        owner = self._provisional_owner()
        state = getattr(owner, "_prov_state", None)
        return state if isinstance(state, dict) else None

    def _flat_answer_may_strip(self, snapshot: dict[str, Any]) -> bool:
        """With a stop resting and an own entry in doubt, one flat read is not
        enough: a second one, sent FLAT_CONFIRM_GAP_MS after it with no local
        activity between, is.  Two stale answers can be a few ms apart."""
        doubt = self._ownership_identity_unconfirmed or any(
            not getattr(order, "is_reduce_only", False)
            for cid, order in self._session_orders().items()
            if cid in self._unanswered_entries
        )
        if not doubt or not self._snapshot_has_protective_order(snapshot):
            return True
        now = self._age_now_ms()
        first = self._doubt_flat
        if first is None or first[0] != self._activity_seq:
            self._doubt_flat = (self._activity_seq, now)
            return False
        return now - first[1] >= FLAT_CONFIRM_GAP_MS - 1e-9

    def _note_owner_venue_net(self, now_ms: float, venue_net: float) -> None:
        owner = self._provisional_owner()
        note = getattr(owner, "note_venue_net", None)
        if not callable(note):
            return
        try:
            note(float(venue_net), now_ms)
        except Exception as exc:
            logger.debug("[live] note_venue_net failed: %s", exc)

    @staticmethod
    def _snapshot_has_protective_order(snapshot: dict[str, Any]) -> bool:
        if snapshot.get("open_algo"):
            return True
        for report in snapshot.get("open_orders") or []:
            if bool(getattr(report, "reduceOnly", False)):
                return True
        return False

    def _cache_has_booked_fills(self) -> bool:
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return False
        try:
            orders = cache.orders(instrument_id=self._instrument_id) or []
        except Exception:
            return False
        for order in orders:
            if order is None:
                continue
            if _quantity_float(getattr(order, "filled_qty", 0.0)) > 1e-12:
                return True
        return False

    def _booked_net_since(self, anchor: dict[str, Any]) -> Optional[float]:
        cache = getattr(self._strategy, "cache", None)
        if cache is None:
            return None
        try:
            orders = cache.orders(instrument_id=self._instrument_id) or []
        except Exception:
            return None
        anchor_filled = anchor.get("filled") or {}
        total = 0.0
        for order in orders:
            if order is None:
                continue
            cid = _cid_text(getattr(order, "client_order_id", None))
            if not cid:
                continue
            side = getattr(order, "side", None)
            side_name = str(getattr(side, "name", side) or "").upper()
            sign = 1.0 if side_name == "BUY" else (-1.0 if side_name == "SELL" else 0.0)
            if sign == 0.0:
                continue
            current = _quantity_float(getattr(order, "filled_qty", 0.0))
            base = _quantity_float(anchor_filled.get(cid, 0.0))
            if current > base + 1e-12:
                total += sign * (current - base)
        return round(total, 9)

    async def _position_answer_evidence(
        self, now_ms: float, context: dict[str, Any], venue_answer: float,
    ) -> tuple[Optional[bool], Optional[float]]:
        """Whether the venue trades corroborate one position answer.

        Returns (True, venue_answer) when an anchor proves the answer,
        (False, expected_net) when the trades contradict it and derive the
        expected venue net, or (None, None) when the trades cannot be checked.
        """
        cache_net = context.get("cache_net")
        if cache_net is None:
            return None, None
        cash = float(cache_net)
        anchor = self._anchor
        if isinstance(anchor, dict):
            booked_delta = self._booked_net_since(anchor)
            if booked_delta is not None:
                try:
                    anchor_net = float(anchor.get("net", 0.0) or 0.0)
                except (TypeError, ValueError):
                    anchor_net = cash
                if abs((anchor_net + booked_delta) - cash) > 1e-9:
                    return None, None
        seq = self._activity_seq
        prev_suppress = self._suppress_trade_recording
        self._suppress_trade_recording = True
        try:
            trades = await self._fetch_proof_trades(now_ms)
        finally:
            self._suppress_trade_recording = prev_suppress
        if not trades or self._activity_seq != seq:
            return None, None
        latest = self._cache_net()
        if latest is None or abs(latest - cash) > 1e-9:
            return None, None
        maps = self._order_maps()
        if maps is None:
            return None, None
        remaining = round(float(venue_answer) - cash, 9)
        if self._prove_unknown_trades(
            remaining, trades, maps["filled_by_cid"], maps["vid_to_cid"],
            maps.get("synthetic_repair_net", 0.0),
        ):
            return True, float(venue_answer)
        anchors = self._proof_anchors()
        expected = None
        for proof_anchor in anchors:
            unbooked = self._unbooked_from_trades(
                proof_anchor, trades, maps["filled_by_cid"],
                maps["vid_to_cid"], maps.get("synthetic_repair_net", 0.0),
            )
            expected = round(cash + unbooked, 9)
            break
        return False, expected

    def _prov_sync_venue(
        self, now_ms: float, venue_net: float, *,
        entry_cid: Optional[str] = None,
    ) -> None:
        """Feed the authoritative venue net to the provisional stop state."""
        if not self._ownership_identity_unconfirmed:
            return
        state = self._prov_owner_state()
        if state is None or not state.get("doubt"):
            if abs(venue_net) > 1e-9:
                self._enter_provisional_ambiguity(
                    now_ms, venue_net, entry_cid=entry_cid,
                )
            return
        if abs(venue_net) <= 1e-9:
            self._prov_owner_apply("venue_zero", now_ms=now_ms)
        else:
            event = provisional.classify_venue_event(state, venue_net)
            owner = self._provisional_owner()
            trigger = state.get("trigger")
            get_trigger = getattr(owner, "_stop_trigger_for", None)
            direction = "LONG" if venue_net > 0 else "SHORT"
            if callable(get_trigger):
                try:
                    value = get_trigger(direction)
                    if value is not None:
                        trigger = value
                except Exception:
                    pass
            self._prov_owner_apply(
                event, net=float(venue_net), trigger=trigger, now_ms=now_ms,
            )
        prov = self._provisional_status() or {}
        self._provisional_identity_cid = (
            _cid_text(prov.get("client_order_id"))
            or _cid_text(prov.get("pending_client_order_id"))
        )
        self._last_difference = {
            **(self._last_difference or {}),
            "order_identity_unconfirmed": True,
            "provisional_stop": prov or None,
        }

    def _ambiguous_order(self) -> Any:
        cid = self._ambiguous_entry_cid
        cache = getattr(self._strategy, "cache", None)
        if not cid or cache is None:
            return None
        try:
            return cache.order(ClientOrderId(cid))
        except Exception:
            return None

    def _ambiguous_entry_resolved_without_fills(self) -> bool:
        order = self._ambiguous_order()
        if order is None:
            return False
        if bool(getattr(order, "is_closed", False)) is False:
            return False
        if bool(getattr(order, "is_reduce_only", False)):
            return False
        return _quantity_float(getattr(order, "filled_qty", None)) <= 1e-12

    def _all_own_orders_resolved(self) -> bool:
        if getattr(self._strategy, "_pending_native_entry", None) is not None:
            return False
        return not self._session_orders()

    def _enter_provisional_ambiguity(
        self, now_ms: float, remaining: float, *, entry_cid: Optional[str] = None,
    ) -> Optional[str]:
        """One place for both ambiguous paths: hold, protect, no booking/close."""
        self._ownership_identity_unconfirmed = True
        if self._identity_unconfirmed_since_ms is None:
            self._identity_unconfirmed_since_ms = float(now_ms)
            logger.warning(
                "[live] a venue position of %.6f cannot be attributed to an own "
                "entry yet (order outcome unresolved); holding new entries, no "
                "booking or close, placing one provisional reduce-only stop",
                abs(float(remaining)),
            )
        if entry_cid:
            self._ambiguous_entry_cid = _cid_text(entry_cid)
        owner = self._provisional_owner()
        direction = "LONG" if float(remaining) > 0 else "SHORT"
        qty = abs(float(remaining))
        stop_cid = None
        trigger = None
        if owner is not None:
            get_trigger = getattr(owner, "_stop_trigger_for", None)
            if callable(get_trigger):
                try:
                    trigger = get_trigger(direction)
                except Exception:
                    trigger = None
            ensure = getattr(owner, "ensure_provisional_stop", None)
            if callable(ensure) and trigger is not None and qty > 1e-12:
                try:
                    stop_cid = ensure(
                        direction=direction, quantity=qty,
                        trigger=trigger, now_ms=now_ms,
                        entry_cid=self._ambiguous_entry_cid,
                    )
                except Exception as exc:
                    logger.critical(
                        "[live] provisional stop submit failed: %s: %s",
                        type(exc).__name__, exc,
                    )
            elif callable(ensure):
                if qty > 1e-12:
                    logger.critical(
                        "[live] no entry stop level available to place the "
                        "provisional stop for %.6f %s", qty, direction,
                    )
                else:
                    # Rule 1: a flat venue never gets a stop, whatever the
                    # cache says.
                    self._prov_owner_apply("venue_zero", now_ms=now_ms)
        prov = self._provisional_status() or {}
        self._provisional_identity_cid = (
            _cid_text(stop_cid) or _cid_text(prov.get("client_order_id"))
            or _cid_text(prov.get("pending_client_order_id"))
        )
        self._note_identity_wait(now_ms)
        self._last_difference = {
            **(self._last_difference or {}),
            "order_identity_unconfirmed": True,
            "provisional_stop": prov or None,
        }
        return self._provisional_identity_cid

    async def _handle_ambiguity_no_difference(
        self, now_ms: float, snapshot: dict[str, Any], context: dict[str, Any],
        *, flat_answer_ok: bool = True,
    ) -> str:
        """Resolve or keep an ambiguous episode when venue and cache agree."""
        if self._identity_confirmed_by_own_fill():
            self.resolve_order_identity("confirmed", now_ms)
            return "confirmed"
        prov = self._provisional_status() or {}
        venue_net = float(context.get("venue_net") or 0.0)
        cache_net = float(context.get("cache_net") or 0.0)
        if abs(venue_net) <= 1e-9:
            if not flat_answer_ok:
                self._note_identity_wait(now_ms)
                return "waiting"
            self._prov_sync_venue(now_ms, 0.0)
            if self._ambiguous_entry_resolved_without_fills() or (
                self._all_own_orders_resolved()
                and not self._ambiguous_candidate_filled()
            ):
                self._suppress_trade_recording = True
                self._capture_hand_stop_cids()
                self._prov_owner_apply(
                    "own_entry_resolved_without_fills", now_ms=now_ms,
                )
                self.resolve_order_identity("flat", now_ms)
                return "flat"
            if prov.get("fill_seen") or float(prov.get("filled_qty") or 0.0) > 1e-9:
                self._note_identity_wait(now_ms)
                return "waiting"
            if abs(cache_net) <= 1e-9:
                self.resolve_order_identity("flat", now_ms)
                return "flat"
        if abs(venue_net) > 1e-9 and self._ambiguous_entry_resolved_without_fills():
            self._suppress_trade_recording = True
            self._capture_hand_stop_cids()
            self._prov_owner_apply(
                "own_entry_resolved_without_fills", now_ms=now_ms,
            )
            self.resolve_order_identity("foreign", now_ms)
            return "foreign"
        side = "BUY" if venue_net > 0 else "SELL"
        if abs(venue_net) > 1e-9 and not self._unresolved_own_orders(side, abs(venue_net)):
            if self._ambiguous_candidate_filled():
                # The cache order is filled by reconciliation but its
                # OrderFilled event has not reached the strategy yet: wait for
                # it instead of declaring a foreign position or closing truth.
                self._note_identity_wait(now_ms)
                return "waiting"
            self.resolve_order_identity("foreign", now_ms)
            return "foreign"
        self._note_identity_wait(now_ms)
        return "waiting"

    async def _repair(
        self, difference: dict[str, Any], snapshot: dict[str, Any], now_ms: float,
    ) -> bool:
        before = self._state_signature()
        seq_before = self._activity_seq
        ok = True
        missing = list(difference["missing"])
        for cid in missing[:MAX_MISSING_ORDERS_PER_REPAIR]:
            order = self._session_orders().get(cid)
            if order is None:
                continue
            if not await self._resolve_missing_order(cid, order, now_ms):
                ok = False
        if self._ownership_identity_unconfirmed and self._identity_confirmed_by_own_fill():
            self.resolve_order_identity("confirmed", now_ms)
        remaining = 0.0
        cache_net = self._cache_net()
        if cache_net is not None:
            remaining = round(difference["venue_net"] - cache_net, 9)
        position_unproved = False
        venue_net = float(difference.get("venue_net") or 0.0)
        if self._ownership_identity_unconfirmed:
            self._prov_sync_venue(
                now_ms, venue_net, entry_cid=self._ambiguous_entry_cid,
            )
            if abs(venue_net) <= 1e-9 and self._ambiguous_entry_resolved_without_fills():
                self._suppress_trade_recording = True
                self._capture_hand_stop_cids()
                self._prov_owner_apply(
                    "own_entry_resolved_without_fills", now_ms=now_ms,
                )
                self.resolve_order_identity("flat", now_ms)
            elif abs(venue_net) > 1e-9 and self._ambiguous_entry_resolved_without_fills():
                self._suppress_trade_recording = True
                self._hand_position_expected = True
                self._capture_hand_stop_cids()
                self._prov_owner_apply(
                    "own_entry_resolved_without_fills", now_ms=now_ms,
                )
                self.resolve_order_identity("foreign", now_ms)
                cache_now = self._cache_net()
                if cache_now is not None and abs(cache_now) > 1e-9:
                    # The hand position is not adopted: cancel only the
                    # provisional stop phantom in the cache and stay flat.
                    self._discard_hand_stop_fills()
                    await self._resolve_position_diff(
                        -float(cache_now), snapshot, now_ms,
                        proven_price=None, trades=None,
                    )
                    self._last_difference = {
                        **difference.get("summary", {}),
                        "missing": list(difference["missing"]),
                        "position_diff": difference["position_diff"],
                        "remaining_position_diff": round(
                            venue_net - float(self._cache_net() or 0.0), 9,
                        ),
                        "changed": True,
                        "position_unproved": False,
                    }
                    return True
        # Both ambiguous paths share the same provisional-stop life:
        # (1) a missing order lookup failed while an own entry could explain
        #     the venue position;
        if (
            abs(remaining) > 1e-9
            and not ok
            and cache_net is not None
            and abs(cache_net) < 1e-9
        ):
            wanted = "BUY" if remaining > 0 else "SELL"
            candidates = self._unresolved_own_orders(wanted, abs(remaining))
            if candidates:
                candidate_cid = candidates[0][0]
                proof_seq = self._activity_seq
                prev_suppress = self._suppress_trade_recording
                self._suppress_trade_recording = True
                try:
                    rows = await self._fetch_proof_trades(now_ms)
                finally:
                    self._suppress_trade_recording = prev_suppress
                maps = self._order_maps()
                latest_net = self._cache_net()
                if (
                    rows is not None
                    and maps is not None
                    and self._activity_seq == proof_seq
                    and latest_net is not None
                    and abs(latest_net - cache_net) <= 1e-9
                    and self._prove_unknown_trades(
                        remaining, rows,
                        maps["filled_by_cid"], maps["vid_to_cid"],
                        maps.get("synthetic_repair_net", 0.0),
                    )
                ):
                    self._enter_provisional_ambiguity(
                        now_ms, venue_net if abs(venue_net) > 1e-9 else remaining,
                        entry_cid=candidate_cid,
                    )
                    return False
        if abs(remaining) > 1e-9 and ok:
            # A prior final absence can be overturned only by an exact own
            # order report and its actual trades, never by position size alone.
            for cid in sorted(self._final_absence_cids, reverse=True)[:MAX_MISSING_ORDERS_PER_REPAIR]:
                order = self._strategy.cache.order(ClientOrderId(cid))
                if order is None or order.is_reduce_only or _quantity_float(order.filled_qty) > 0:
                    continue
                if (order.side == OrderSide.BUY) != (remaining > 0):
                    continue
                seq_before = self._activity_seq
                report, _ = await self._single_order_report(cid, order, now_ms)
                if self._activity_seq != seq_before:
                    return False
                if (report is None or _quantity_float(report.filled_qty) <= 0
                        or report.venue_order_id is None):
                    continue
                if (await self._apply_order_report(cid, order, report, now_ms)
                        and _quantity_float(order.filled_qty) >= _quantity_float(report.filled_qty)):
                    self._late_absence_venue_to_cid[str(report.venue_order_id)] = cid
                    self._final_absence_cids.discard(cid)
                    cache_net = self._cache_net()
                    if cache_net is None:
                        return False
                    remaining = round(difference["venue_net"] - cache_net, 9)
                    if abs(remaining) <= 1e-9:
                        break
        if abs(remaining) > 1e-9 and ok:
            seq_before = self._activity_seq
            fetch_suppressed = bool(
                self._ownership_identity_unconfirmed
                or self._suppress_trade_recording
            )
            if not fetch_suppressed:
                wanted = "BUY" if remaining > 0 else "SELL"
                fetch_suppressed = bool(
                    self._unresolved_own_orders(wanted, abs(remaining))
                )
            prev_suppress = self._suppress_trade_recording
            if fetch_suppressed:
                self._suppress_trade_recording = True
            try:
                trades = await self._fetch_proof_trades(now_ms)
            finally:
                self._suppress_trade_recording = prev_suppress
            if trades is None or self._activity_seq != seq_before:
                return False  # stale or partial position/trades answer
            if not self._ownership_identity_unconfirmed:
                self._book_missing_session_trades(trades, now_ms)
            maps = self._order_maps()
            cache_net = self._cache_net()
            if maps is None or cache_net is None:
                return False
            remaining = round(difference["venue_net"] - cache_net, 9)
            if abs(float(venue_net)) <= 1e-9:
                self._hand_position_expected = False
            if (
                self._hand_position_expected
                and abs(float(venue_net)) > 1e-9
                and abs(float(cache_net)) <= 1e-9
                and abs(remaining) > 1e-9
            ):
                hand = await self._foreign_hand_trades(
                    remaining, trades, maps, now_ms,
                )
                if hand is not None:
                    hand_diff, records = hand
                    self._record_foreign_hand(hand_diff, records)
                    self._hand_position_explained = True
                    return False
            if abs(remaining) > 1e-9:
                if not self._prove_unknown_trades(
                    remaining, trades,
                    maps["filled_by_cid"], maps["vid_to_cid"],
                    maps.get("synthetic_repair_net", 0.0),
                ):
                    position_unproved = True
                    ok = False
                else:
                    # (2) a compatible own order is still live but the unknown
                    # venue trade cannot be identified yet.
                    proof_seq = self._activity_seq
                    proof_net = cache_net
                    was_ambiguous = bool(self._ownership_identity_unconfirmed)
                    self._proof_stale = False
                    self._own_trade_identity_cid = None
                    self._ownership_identity_unconfirmed = False
                    hand = await self._foreign_hand_trades(
                        remaining, trades, maps, now_ms,
                    )
                    latest_net = self._cache_net()
                    if (
                        self._proof_stale
                        or self._activity_seq != proof_seq
                        or latest_net is None
                        or abs(latest_net - proof_net) > 1e-9
                    ):
                        self._ownership_identity_unconfirmed = was_ambiguous
                        return False
                    if self._ownership_identity_unconfirmed:
                        if abs(venue_net) <= 1e-9:
                            self._prov_sync_venue(
                                now_ms, 0.0,
                                entry_cid=self._ambiguous_entry_cid,
                            )
                        else:
                            self._enter_provisional_ambiguity(
                                now_ms, venue_net,
                                entry_cid=self._ambiguous_entry_cid,
                            )
                        return False
                    if self._own_trade_identity_cid:
                        if was_ambiguous:
                            self._ownership_identity_unconfirmed = True
                        self.resolve_order_identity("confirmed", now_ms)
                        self._book_missing_session_trades(trades, now_ms)
                        new_cache = self._cache_net()
                        if new_cache is not None:
                            remaining = round(difference["venue_net"] - new_cache, 9)
                        hand = None
                        ok = False
                    elif hand is not None:
                        if was_ambiguous:
                            self._ownership_identity_unconfirmed = True
                            self.resolve_order_identity("foreign", now_ms)
                        hand_diff, records = hand
                        self._record_foreign_hand(hand_diff, records)
                        self._hand_position_explained = True
                        return False
                    elif was_ambiguous:
                        self._ownership_identity_unconfirmed = True
                        if abs(venue_net) <= 1e-9:
                            self._prov_sync_venue(
                                now_ms, 0.0,
                                entry_cid=self._ambiguous_entry_cid,
                            )
                        else:
                            self._enter_provisional_ambiguity(
                                now_ms, venue_net,
                                entry_cid=self._ambiguous_entry_cid,
                            )
                        return False
                    if hand is None and not self._own_trade_identity_cid:
                        proven_price = self._unbooked_trade_price(remaining, trades)
                        if not await self._resolve_position_diff(
                            remaining, snapshot, now_ms,
                            proven_price=proven_price,
                            trades=trades,
                        ):
                            position_unproved = True
                            ok = False
            if (
                fetch_suppressed
                and trades is not None
                and not self._ownership_identity_unconfirmed
                and not self._suppress_trade_recording
            ):
                self._record_venue_trades(trades)
        if (
            self._ownership_identity_unconfirmed
            and abs(float(venue_net)) <= 1e-9
        ):
            self._prov_sync_venue(
                now_ms, 0.0, entry_cid=self._ambiguous_entry_cid,
            )
            if self._ambiguous_entry_resolved_without_fills() or (
                self._all_own_orders_resolved()
                and not self._ambiguous_candidate_filled()
            ):
                self._suppress_trade_recording = True
                self._capture_hand_stop_cids()
                self._prov_owner_apply(
                    "own_entry_resolved_without_fills", now_ms=now_ms,
                )
                self.resolve_order_identity("flat", now_ms)
            else:
                self._note_identity_wait(now_ms)
        if self._discard_hand_stop_cids and not self._ownership_identity_unconfirmed:
            self._discard_hand_stop_fills()
        after = self._state_signature()
        changed = before is not None and after is not None and before != after
        self._last_difference = {
            **difference.get("summary", {}),
            "missing": list(difference["missing"]),
            "position_diff": difference["position_diff"],
            "remaining_position_diff": remaining,
            "changed": changed,
            "position_unproved": position_unproved,
            **(
                {
                    "order_identity_unconfirmed": True,
                    "provisional_stop": self._provisional_status() or None,
                }
                if self._ownership_identity_unconfirmed else {}
            ),
        }
        if position_unproved:
            return False
        if not changed:
            return False
        return True

    FOREIGN_POSITION_OPERATOR_ACTION = (
        "Close/flatten the position by hand at the venue (the bot does not "
        "adopt, protect or count it); entries stay held while it exists."
    )

    def _unexplained_foreign_position(
        self, summary: Any,
    ) -> Optional[dict[str, Any]]:
        """A venue position the bot's flat cache and closed orders cannot own."""
        if not isinstance(summary, dict):
            return None
        try:
            venue = float(summary.get("venue_net"))
            cache = float(summary.get("cache_net"))
        except (TypeError, ValueError):
            return None
        if abs(cache) > 1e-9 or abs(venue) <= 1e-9:
            return None
        if summary.get("missing"):
            return None
        if self._session_orders():
            return None
        if getattr(self._strategy, "_current_position", None) is not None:
            return None
        if getattr(self._strategy, "_native_open_trade", None) is not None:
            return None
        if getattr(self._strategy, "_pending_native_entry", None) is not None:
            return None
        return {
            "side": "BUY" if venue > 0.0 else "SELL",
            "qty": abs(venue),
            "venue_net": venue,
            "cache_net": cache,
            "source": "unproved_venue_read",
            "operator_action": self.FOREIGN_POSITION_OPERATOR_ACTION,
        }

    def _note_unproved(self, summary: dict[str, Any], now_ms: float) -> None:
        self._unproved_in_a_row += 1
        last = self._last_unproved_log_ms
        if self._unproved_in_a_row < UNPROVED_CRITICAL_ATTEMPTS or (
            last is not None and now_ms - last < UNPROVED_CRITICAL_INTERVAL_MS
        ):
            return
        self._last_unproved_log_ms = now_ms
        foreign = self._unexplained_foreign_position(summary)
        if foreign is not None:
            logger.critical(
                "[live] venue position %.6f %s is a FOREIGN/HAND position, not "
                "of the bot (venue_net=%s cache_net=%s, difference unproved "
                "after %d repair attempts, missing=%s): not adopted, not "
                "protected, not counted. Operator: %s",
                foreign["qty"], foreign["side"], summary["venue_net"],
                summary["cache_net"], self._unproved_in_a_row,
                summary["missing"], self.FOREIGN_POSITION_OPERATOR_ACTION,
            )
            return
        logger.critical(
            "[live] venue and session still differ after %d repair attempts and "
            "the difference cannot be proved: venue_net=%s cache_net=%s "
            "missing=%s; check the position and its stop by hand",
            self._unproved_in_a_row, summary["venue_net"], summary["cache_net"],
            summary["missing"],
        )

    def entry_hold_reason(self) -> Optional[str]:
        """Hold new entries while a confirmed difference stays unproved."""
        if getattr(self, "_ownership_identity_unconfirmed", False):
            return "mass_status_order_identity_unproved"
        if self._unproved_in_a_row > 0:
            return "mass_status_unproved"
        if any(not r["reduce_only"] for r in self._prior_unresolved.values()):
            return "entry_outcome_unresolved"
        orders = self._session_orders()
        if any(
            cid in orders and not getattr(orders[cid], "is_reduce_only", False)
            for cid in self._unanswered_failures
        ):
            return "entry_outcome_unresolved"
        return None

    # ── one pass ──────────────────────────────────────────────────────────
    async def _run_pass(
        self, now_ms: float, exposed: bool, *, requested: bool = False,
    ) -> None:
        result = "failed"
        retry_soon = False
        retry_fast = False
        retry_floor_ms: Optional[float] = None
        retry_override_ms: Optional[float] = None
        read_started = False
        try:
            if self._lock.locked():
                result = "busy"
                self._busy_skips += 1
                return
            await self._lock.acquire()
            try:
                self._last_ts_ms = now_ms
                self._last_now_ms = max(self._last_now_ms, now_ms)
                read_started = True
                snapshot = await self._read_venue(now_ms)
                if snapshot["discarded"]:
                    reason = snapshot.get("reason", "incomplete")
                    self._discarded_reads += 1
                    self._discarded_reasons[reason] += 1
                    self._last_discarded_reason = reason
                    self._pending_difference = None
                    result = "incomplete" if reason == "incomplete" else "stale"
                    retry_soon = True
                    logger.debug(
                        "[live] periodic mass status read discarded (%s); nothing reconciled",
                        reason,
                    )
                    return
                self._reads += 1
                self._counted_reads += 1
                self._last_read_ts_ms = now_ms
                context = self._compare_snapshot(snapshot, now_ms)
                read_hook = getattr(
                    self._strategy, "_bar_close_on_complete_read", None,
                )
                if callable(read_hook):
                    try:
                        read_hook(snapshot, now_ms)
                    except Exception as exc:
                        logger.warning(
                            "[live] complete-read stop hook failed: %s: %s",
                            type(exc).__name__, exc,
                        )
                flat_answer_ok = True
                positions = snapshot.get("positions") or []
                if any(
                    getattr(row, "positionAmt", None) is not None
                    for row in positions
                ):
                    venue_net = float(context.get("venue_net") or 0.0)
                    cache_net = context.get("cache_net")
                    differs = (
                        cache_net is not None
                        and abs(venue_net - float(cache_net)) > 1e-9
                    )
                    live_own_entry = any(
                        not bool(getattr(report, "reduceOnly", False))
                        for report in snapshot.get("open_orders") or []
                    )
                    flat_confirmed = (
                        self._flat_answer_seq is not None
                        and self._flat_answer_seq == self._activity_seq
                    )
                    trust_flat_direct = (
                        abs(venue_net) <= 1e-9
                        and cache_net is not None
                        and abs(float(cache_net)) <= 1e-9
                        and not live_own_entry
                        and (
                            flat_confirmed
                            or not self._cache_has_booked_fills()
                        )
                    )
                    flat_missing = (
                        abs(venue_net) <= 1e-9
                        and bool(context.get("missing"))
                    )
                    needs_evidence = (
                        not trust_flat_direct
                        and not flat_missing
                        and (
                            abs(venue_net) <= 1e-9
                            or differs
                            or self._ownership_identity_unconfirmed
                        )
                    )
                    corroborated: Optional[bool] = (
                        True if trust_flat_direct else None
                    )
                    if needs_evidence:
                        corroborated, expected_net = await self._position_answer_evidence(
                            now_ms, context, venue_net,
                        )
                        if corroborated is False:
                            if expected_net is not None:
                                venue_net = float(expected_net)
                                snapshot["positions"] = [
                                    SimpleNamespace(
                                        positionAmt="%.3f" % venue_net,
                                    ),
                                ]
                                context = self._compare_snapshot(snapshot, now_ms)
                                cache_net = context.get("cache_net")
                                corroborated = True
                            else:
                                self._discarded_reads += 1
                                self._discarded_reasons["stale_position"] += 1
                                self._last_discarded_reason = "stale_position"
                                result = "stale"
                                retry_soon = True
                                last_fast = getattr(self, "_stale_fast_retry_ms", None)
                                fast = last_fast is None or now_ms - last_fast > 1000.0
                                if fast:
                                    self._stale_fast_retry_ms = now_ms
                                retry_override_ms = now_ms + (50.0 if fast else 1000.0)
                                logger.debug(
                                    "[live] periodic mass status read discarded (stale_position)"
                                )
                                return
                    if abs(venue_net) > 1e-9:
                        self._doubt_flat = None
                        flat_answer_ok = True
                        self._note_owner_venue_net(now_ms, venue_net)
                    elif not self._flat_answer_may_strip(snapshot):
                        result = "stale"
                        retry_soon = True
                        retry_override_ms = now_ms + FLAT_CONFIRM_GAP_MS
                        return
                    else:
                        flat_answer_ok = corroborated is True
                        if flat_answer_ok:
                            self._flat_answer_seq = self._activity_seq
                            owner = self._provisional_owner()
                            already_flat = bool(
                                getattr(owner, "_venue_flat_confirmed", False)
                            )
                            if (
                                not already_flat
                                or self._snapshot_has_protective_order(snapshot)
                            ):
                                self._note_owner_venue_net(now_ms, 0.0)
                if context["anchor_eligible"]:
                    self._capture_anchor(now_ms, snapshot)
                if not context["difference"]:
                    raw_diff = float(context.get("raw_position_diff") or 0.0)
                    cache_now = context.get("cache_net")
                    if (
                        abs(raw_diff) > 1e-9
                        and cache_now is not None
                        and abs(float(cache_now)) <= 1e-9
                        and not self._ownership_identity_unconfirmed
                    ):
                        # The venue has a flat-bot exposure the cache does not,
                        # and an own unresolved entry could explain it (late
                        # report or ambiguous hand trade).  Decide nothing and
                        # book nothing, but protect it provisionally at once;
                        # the normal confirmation reads still decide the repair.
                        wanted = "BUY" if raw_diff > 0 else "SELL"
                        candidates = [
                            item for item in self._unresolved_own_orders(
                                wanted, abs(raw_diff),
                            )
                            if (
                                self._candidate_has_no_fill(item[0])
                                and self._candidate_report_overdue(item[0], now_ms)
                            )
                        ]
                        if not candidates:
                            # A terminal local entry order can still explain the
                            # venue exposure only when a complete venue trades
                            # answer shows an execution deficit on its own order.
                            proof_seq = self._activity_seq
                            proof_net = self._cache_net()
                            rows = await self._fetch_proof_trades(now_ms)
                            maps = self._order_maps()
                            if (
                                rows is not None
                                and maps is not None
                                and self._activity_seq == proof_seq
                                and self._cache_net() is not None
                                and proof_net is not None
                                and abs(self._cache_net() - proof_net) <= 1e-9
                            ):
                                candidates = [
                                    item for item in self._unresolved_own_orders(
                                        wanted, abs(raw_diff),
                                        maps=maps, trades=rows,
                                    )
                                    if self._candidate_report_overdue(
                                        item[0], now_ms,
                                    )
                                ]
                        if candidates:
                            self._enter_provisional_ambiguity(
                                now_ms, raw_diff,
                                entry_cid=candidates[0][0],
                            )
                            self._pending_difference = context["signature"]
                            self._last_difference = {
                                "order_identity_unconfirmed": True,
                                "provisional_stop": self._provisional_status() or None,
                            }
                            self._unproved_in_a_row = 0
                            result = "difference_pending"
                            retry_soon = True
                            return
                    if self._ownership_identity_unconfirmed:
                        outcome = await self._handle_ambiguity_no_difference(
                            now_ms, snapshot, context,
                            flat_answer_ok=flat_answer_ok,
                        )
                        if outcome == "waiting":
                            self._pending_difference = None
                            self._last_difference = {
                                "order_identity_unconfirmed": True,
                                "provisional_stop": self._provisional_status() or None,
                            }
                            self._unproved_in_a_row = 0
                            result = "unchanged"
                            return
                    self._pending_difference = None
                    self._last_difference = None
                    self._unproved_in_a_row = 0
                    self._requested_detection_cutoff_ms = None
                    self._fast_confirmation_available = False
                    self._fast_confirmation_due = False
                    clear_foreign = getattr(self._strategy, "clear_live_foreign_position", None)
                    if callable(clear_foreign):
                        try:
                            clear_foreign()
                        except Exception:
                            pass
                    result = "unchanged"
                    # S24/X3: an incomplete result (a commission or fill the
                    # venue knows) clears when the venue trades explain it.
                    try:
                        sync = getattr(self._strategy, "_sync_live_episode_state", None)
                        episode_state = sync() if callable(sync) else None
                        status = getattr(self._strategy, "live_episode_status", None)
                        status = status() if callable(status) else None
                        incomplete = bool(
                            (isinstance(episode_state, dict) and episode_state.get("incomplete_reason"))
                            or (isinstance(status, dict) and (status.get("incomplete") or status.get("result_incomplete_reason")))
                        )
                        if incomplete:
                            first = self._session_first_activity_ms
                            if first is None:
                                first = now_ms - PROOF_ANCHOR_HISTORY_MS
                            anchor = {"ms": max(0.0, float(first) - 1000.0)}
                            trades = await self._session_trades_since_anchor(
                                float(now_ms), anchor,
                            )
                            if trades is None:
                                trades = await self._fetch_proof_trades(now_ms)
                            if trades is not None:
                                self._record_venue_trades(trades)
                        note = getattr(
                            self._strategy, "_bar_close_note_trade_read", None,
                        )
                        if callable(note) and note():
                            retry_soon = True
                    except Exception:
                        pass
                    return
                difference = context
                self._differences += 1
                summary = {
                    "missing": list(difference["missing"]),
                    "position_diff": difference["position_diff"],
                    "venue_net": difference["venue_net"],
                    "cache_net": difference["cache_net"],
                }
                difference["summary"] = summary
                self._last_difference = summary
                if self._pending_difference == difference["signature"]:
                    if (
                        self._repair_not_before_ms is not None
                        and now_ms < self._repair_not_before_ms - 1e-9
                    ):
                        result = "repair_deferred"
                        retry_soon = True
                        retry_floor_ms = self._repair_not_before_ms
                    else:
                        self._confirmed_differences += 1
                        self._pending_difference = None
                        self._repair_not_before_ms = (
                            now_ms + REPAIR_RETRY_INTERVAL_S * 1000.0
                        )
                        self._hand_position_explained = False
                        repaired = await self._repair(
                            difference, snapshot, now_ms,
                        )
                        if not repaired and self._hand_position_explained:
                            self._hand_position_explained = False
                            self._pending_difference = None
                            self._last_difference = None
                            self._unproved_in_a_row = 0
                            result = "unchanged"
                            return
                        if repaired:
                            self._repairs += 1
                            self._unproved_in_a_row = 0
                            self._repaired_count += 1
                            self._last_repaired_ts_ms = now_ms
                            sync = getattr(self._strategy, "_sync_live_episode_state", None)
                            if callable(sync):
                                try:
                                    sync(force=True)
                                except Exception:
                                    pass
                            if abs(float(context.get("venue_net") or 0.0)) <= 1e-9:
                                repaired_net = self._cache_net()
                                if repaired_net is not None and abs(repaired_net) <= 1e-9:
                                    self._flat_answer_seq = self._activity_seq
                            result = "repaired"
                            logger.warning(
                                "[live] periodic mass status repaired execution state: "
                                "missing=%s position_diff=%.9f",
                                list(difference["missing"]), difference["position_diff"],
                            )
                        else:
                            self._repair_failures += 1
                            if self._ownership_identity_unconfirmed:
                                self._unproved_in_a_row = 0
                            else:
                                self._note_unproved(summary, now_ms)
                            result = "repair_deferred"
                            retry_soon = True
                else:
                    self._pending_difference = difference["signature"]
                    result = "difference_pending"
                    retry_soon = True
                    if (
                        self._fast_confirmation_available
                        and self._requested_detection_cutoff_ms is not None
                    ):
                        self._fast_confirmation_available = False
                        retry_fast = True
            finally:
                self._lock.release()
        except Exception as exc:
            result = "failed"
            logger.error(
                "[live] periodic mass status pass failed: %s: %s",
                type(exc).__name__, exc,
            )
        finally:
            self._count += 1
            self._last_result = result
            self._in_flight = False
            self._last_attempt_ms = now_ms
            self._suppress_trade_recording = False
            if retry_fast:
                # One fast confirmation for the accepted reconnect; poll gates
                # every other read at least retry_interval apart.
                self._fast_confirmation_due = True
                self._next_due_ms = now_ms
            else:
                next_due = now_ms + (
                    self._retry_interval_ms if retry_soon
                    else self.interval_ms(exposed)
                )
                if retry_floor_ms is not None:
                    next_due = max(next_due, retry_floor_ms)
                if retry_override_ms is not None:
                    next_due = retry_override_ms
                self._next_due_ms = next_due

    # ── repair detection signature ────────────────────────────────────────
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
            # Detection observability (T11 / S19)
            "reads": self._reads,
            "counted_reads": self._counted_reads,
            "discarded_reads": self._discarded_reads,
            "discarded_by_reason": dict(self._discarded_reasons),
            "last_discarded_reason": self._last_discarded_reason,
            "differences": self._differences,
            "confirmed_differences": self._confirmed_differences,
            "repairs": self._repairs,
            "repair_failures": self._repair_failures,
            "unproved_in_a_row": self._unproved_in_a_row,
            "unproved_difference": self._unproved_in_a_row > 0,
            "order_identity_unconfirmed": bool(self._ownership_identity_unconfirmed),
            "order_identity_hold_reason": (
                "mass_status_order_identity_unproved"
                if self._ownership_identity_unconfirmed else None
            ),
            "provisional_stop": self._provisional_status(),
            "entries_held": (
                self._ownership_identity_unconfirmed
                or self._unproved_in_a_row > 0
            ),
            "entries_hold_reason": self.entry_hold_reason(),
            "anchor_history": len(self._anchor_history),
            "proof_anchor_history_ms": PROOF_ANCHOR_HISTORY_MS,
            "visible_repair_bound_ms": VISIBLE_REPAIR_BOUND_MS,
            "stale_proof_bound_ms": STALE_PROOF_BOUND_MS,
            "last_difference": self._last_difference,
            "foreign_position": self._unexplained_foreign_position(
                self._last_difference,
            ) if self._unproved_in_a_row > 0 else None,
            "operator_action": (
                self.FOREIGN_POSITION_OPERATOR_ACTION
                if self._unproved_in_a_row > 0
                and self._unexplained_foreign_position(self._last_difference)
                else None
            ),
            "last_read_ts": self._last_read_ts_ms,
            "next_due_ts": self._next_due_ms,
            "read_weight": COMPARISON_READ_WEIGHT,
            "retry_interval_s": self._retry_interval_ms / 1000.0,
            "in_flight_settle_s": self._in_flight_ms / 1000.0,
            "user_trades_query_weight": USER_TRADES_QUERY_WEIGHT,
            "user_trades_page_limit": USER_TRADES_PAGE_LIMIT,
            "max_user_trades_pages": MAX_USER_TRADES_PAGES,
            "anchor_ts": (
                self._anchor.get("ms") if isinstance(self._anchor, dict) else None
            ),
            "anchor_net": (
                self._anchor.get("net") if isinstance(self._anchor, dict) else None
            ),
            "repair_interval_s": REPAIR_RETRY_INTERVAL_S,
            "max_missing_orders_per_repair": MAX_MISSING_ORDERS_PER_REPAIR,
            "entry_answer_timeout_s": ENTRY_ANSWER_TIMEOUT_S,
            "unanswered_entries": sorted(self._unanswered_entries),
            "stream_down_read_interval_s": USER_STREAM_DOWN_READ_INTERVAL_S,
            "stream_down_read_weight_per_min": USER_STREAM_DOWN_READ_WEIGHT_PER_MIN,
        }

    def close(self) -> None:
        """Restore the adapter/hooks and cancel any pass still in flight."""
        self._restore_generate()
        self._restore_activity_hooks()
        try:
            self._restore_lookup_guard()
        except Exception:
            pass
        for task in list(self._tasks):
            if not task.done():
                task.cancel()


def _install_lookup_authority_guard(engine: Any, client: Any):
    """Stop Nautilus in-flight checks from rejecting on an unanswered lookup."""
    authority_fn = getattr(client, "rtb_lookup_authority", None)
    if not callable(authority_fn) or engine is None:
        return lambda: None
    if getattr(engine, "_rtb_lookup_authority_guard", False):
        return lambda: None
    restores: list[tuple[str, Any]] = []

    def _authority(order: Any) -> str | None:
        cid = getattr(order, "client_order_id", None)
        try:
            return authority_fn(cid)
        except Exception:
            return None

    def _reset_retries(engine_obj: Any, order: Any) -> None:
        retries = getattr(engine_obj, "_recon_check_retries", None)
        if retries is not None:
            try:
                retries[order.client_order_id] = 0
            except Exception:
                pass

    def _defer_tracked_absence(order: Any) -> bool:
        cid = getattr(order, "client_order_id", None)
        note = getattr(client, "rtb_answer_unknown_submit", None)
        if _cid_text(cid) in getattr(client, "_rtb_submit_deadlines", {}) and callable(note):
            # Keep Nautilus' stock maintenance from generating an irreversible
            # REJECTED immediately after the authoritative absence proof.
            note(cid)
            return True
        return False

    original_inflight = getattr(engine, "_resolve_inflight_order", None)
    if callable(original_inflight):
        def guarded_inflight(order: Any):
            if _authority(order) == "absent" and not _defer_tracked_absence(order):
                return original_inflight(order)
            _reset_retries(engine, order)
            return None
        try:
            setattr(engine, "_resolve_inflight_order", guarded_inflight)
            restores.append(("_resolve_inflight_order", original_inflight))
        except Exception:
            pass
    original_missing = getattr(engine, "_resolve_order_not_found_at_venue", None)
    if callable(original_missing):
        async def guarded_missing(order: Any):
            if _authority(order) == "absent" and not _defer_tracked_absence(order):
                return await original_missing(order)
            _reset_retries(engine, order)
            return None
        try:
            setattr(engine, "_resolve_order_not_found_at_venue", guarded_missing)
            restores.append(("_resolve_order_not_found_at_venue", original_missing))
        except Exception:
            pass
    try:
        setattr(engine, "_rtb_lookup_authority_guard", True)
    except Exception:
        pass

    def restore() -> None:
        for name, original in restores:
            try:
                setattr(engine, name, original)
            except Exception:
                pass
        try:
            delattr(engine, "_rtb_lookup_authority_guard")
        except Exception:
            pass

    return restore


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
    """Attach detection-first periodic reconciliation to an intrabar session."""
    reconciler = PeriodicMassStatusReconciler(
        strategy, engine, client,
        loop=loop, instrument_id=instrument_id,
        interval_s=interval_s, exposure_interval_s=exposure_interval_s,
    )
    reconciler._restore_lookup_guard = _install_lookup_authority_guard(engine, client)
    setattr(strategy, "_live_mass_status_reconciler", reconciler)
    return reconciler
