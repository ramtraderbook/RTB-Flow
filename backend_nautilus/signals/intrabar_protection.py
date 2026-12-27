"""Single owner of live-intrabar protection decisions (T5j).

Every order/position event and every exchange-time tick of a live ``interval``
or ``on_change`` position is routed here.  This object is the only place that
decides to submit, replace, cancel or retry the protective stop, the take
profit legs or a market close.  The strategy keeps the public/ledger state and
performs the primitive Nautilus calls (order factory, submit/cancel/modify).

All schedules use exchange event time (milliseconds), never the wall clock.
"""
from __future__ import annotations

import math
from decimal import Decimal, ROUND_DOWN
from typing import Any, Optional

from nautilus_trader.model.enums import OrderSide, OrderType, TriggerType
from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.live import provisional_stop as provisional
from backend_nautilus.utils.logger import get_logger

logger = get_logger("signals.yaml_signal_strategy")

_MAX_STOP_RETRIES = 3
_STOP_RETRY_SPACING_MS = 1000.0
# T25: let an in-flight normal report arrive before the provisional stop is sent.
_PROVISIONAL_SUBMIT_DELAY_MS = 250.0
_CLOSE_RETRY_BASE_MS = 1000.0
_CLOSE_RETRY_MAX_MS = 30000.0
_CLOSE_UNCOVERED_MAX_MS = 2000.0
_MAX_CLOSES_PER_SECOND = 3
_MAX_EXIT_REJECTION_RETRIES = 3
_MAX_RECORDED_FAULTS = 10
# T9: hard cap on outbound protection requests (submit/modify/cancel) in any
# rolling second, and per-second cap on cancels alone.
# Retries and discretionary requests stop at the normal cap; the first attempt
# of a protective action may use the higher ceiling so it is never delayed.
_NORMAL_AREA_REQUESTS_PER_SECOND = 5
_MAX_AREA_REQUESTS_PER_SECOND = 12
_MAX_CANCELS_PER_SECOND = 4
# An order younger than this may still be on its way to the venue.
_YOUNG_ORDER_MS = 5_000.0
_CANCEL_RETRY_BASE_MS = 1000.0
_CANCEL_RETRY_MAX_MS = 8000.0
_VENUE_THROTTLE_BASE_MS = 1000.0
_VENUE_THROTTLE_MAX_MS = 5000.0
# Risk-engine ceiling on submitted (new) orders per rolling second. Targets and
# entries may spend at most _NON_PROTECTIVE_NEW_ORDERS_PER_SECOND of them so a
# protective stop, corrective stop or close always finds a free slot.
_RISK_MAX_NEW_ORDERS_PER_SECOND = 5
_PROTECTIVE_NEW_ORDER_RESERVE = 3
_NON_PROTECTIVE_NEW_ORDERS_PER_SECOND = (
    _RISK_MAX_NEW_ORDERS_PER_SECOND - _PROTECTIVE_NEW_ORDER_RESERVE
)
_MAX_EPISODE_STOPS = 16


def _cid(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, ClientOrderId):
        value = value.value
    elif hasattr(value, "value") and not isinstance(value, (str, int)):
        value = value.value
    text = str(value)
    if text.startswith("ClientOrderId('") and text.endswith("')"):
        return text[len("ClientOrderId('"):-2]
    return text or None


def _side(value: Any) -> Optional[str]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, OrderSide):
        return value.name
    name = getattr(value, "name", None)
    if name is not None and not callable(name):
        text = str(name).upper()
        if text in ("BUY", "SELL"):
            return text
    raw = getattr(value, "value", value)
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return {1: "BUY", 2: "SELL"}.get(raw)
    text = str(raw).strip().upper()
    if text.startswith("ORDERSIDE."):
        text = text.rsplit(".", 1)[-1]
    if text in ("1", "BUY", "LONG"):
        return "BUY"
    if text in ("2", "SELL", "SHORT"):
        return "SELL"
    return None


def _order_type(value: Any) -> str:
    if value is None:
        return ""
    name = getattr(value, "name", None)
    if name is not None and not callable(name):
        return str(name).upper()
    raw = getattr(value, "value", value)
    if isinstance(raw, int) and not isinstance(raw, bool):
        try:
            return OrderType(raw).name.upper()
        except Exception:
            return ""
    text = str(raw).strip().upper()
    if text.startswith("ORDERTYPE."):
        text = text.rsplit(".", 1)[-1]
    if text.isdigit():
        try:
            return OrderType(int(text)).name.upper()
        except Exception:
            return ""
    return text


def _f(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        as_double = getattr(value, "as_double", None)
        if callable(as_double):
            value = as_double()
        out = float(value)
    except (TypeError, ValueError):
        try:
            out = float(str(value).split()[0])
        except (TypeError, ValueError, IndexError):
            return default
    return out if math.isfinite(out) else default


def _order_is_closed(order: Any) -> bool:
    if order is None:
        return True
    try:
        if bool(getattr(order, "is_closed", False)):
            return True
    except Exception:
        pass
    status = getattr(order, "status", None)
    name = getattr(status, "name", str(status or "")).upper()
    return name in {"DENIED", "REJECTED", "CANCELED", "EXPIRED", "FILLED", "VOIDED"}


def _normalise_fill(fill: Any) -> dict[str, Any]:
    out = dict(fill or {})
    if "client_order_id" in out:
        out["client_order_id"] = _cid(out.get("client_order_id"))
    if "order_side" in out:
        side = _side(out.get("order_side"))
        out["order_side"] = side if side is not None else out.get("order_side")
    if "side" in out:
        side = _side(out.get("side"))
        out["side"] = side if side is not None else out.get("side")
    if "order_type" in out:
        out["order_type"] = _order_type(out.get("order_type"))
    for key in (
        "quantity", "last_qty", "price", "last_px", "commission",
        "filled_qty", "leaves_qty", "realized_pnl",
    ):
        if key in out and out[key] is not None:
            out[key] = _f(out[key])
    if "ts_event" in out and out["ts_event"] is not None:
        try:
            out["ts_event"] = int(out["ts_event"])
        except (TypeError, ValueError):
            pass
    return out


class _BoundedFaults(list):
    """Fault list bounded even when a caller appends directly."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self._limit = max(int(limit), 1)

    def append(self, item: Any) -> None:
        super().append(item)
        if len(self) > self._limit:
            del self[:len(self) - self._limit]


class IntrabarProtection:
    """Consolidated state machine for one live-intrabar strategy."""

    def __init__(self, strategy: Any) -> None:
        self.s = strategy
        # Protective stops (all live stop order ids of the current position).
        self.stop_ids: set[str] = set()
        self.expected_stop_cancels: set[str] = set()
        self.pending_protection: Optional[dict[str, Any]] = None
        self.stop_replacement: Optional[dict[str, Any]] = None
        self.stop_queued_target: Optional[float] = None
        self.stop_queued_trigger: Optional[float] = None
        self.stop_queued_trailing = False
        self.keep_stop_while_closing = False
        self.stop_retry_count = 0
        self.stop_retry_at_ms: Optional[float] = None
        self.stop_retry_logged = False
        # Scheduled stop-loss close and close-retry episode.
        self.pending_stop_exit: Optional[dict[str, Any]] = None
        self.close_retry_at_ms: Optional[float] = None
        self.close_retry_notified = False
        self.close_retry_reason: Optional[str] = None
        self.close_retry_count = 0
        self.close_in_flight = False
        self.active_close_ids: set[str] = set()
        self.queued_close: Optional[dict[str, Any]] = None
        self.close_next_allowed_ms: Optional[float] = None
        self.targets_armed = False
        self.last_shrink_submit_ms: Optional[float] = None
        self.stale_close_ids: set[str] = set()
        self.stop_submit_times: list[float] = []
        self.stop_bypass_used = False
        self.close_submit_times: list[float] = []
        # Expected target cancels / late-entry corrective state.
        self.expected_target_cancels: set[str] = set()
        self.corrective_row: Optional[dict[str, Any]] = None
        self.corrective_entry_cid: Optional[str] = None
        self.corrective_close_ids: set[str] = set()
        self.pending_flat_exit_fills: dict[str, list[dict[str, Any]]] = {}
        self.corrective_retry_at_ms: Optional[float] = None
        self.corrective_retry_count = 0
        self.corrective_notified = False
        self.corrective_close_submit_ms: Optional[float] = None
        self.corrective_close_unaccepted = False
        self.corrective_stop_ids: set[str] = set()
        self.corrective_stop_retry_at_ms: Optional[float] = None
        self.corrective_stop_beyond = False
        # T12: truth closes submitted for cached exposure without a cover.
        self.truth_close_ids: set[str] = set()
        self._truth_close_at_ms: Optional[float] = None
        # T12: periodic safety net observability (one CRITICAL per episode).
        self.safety_net_count = 0
        self.safety_net_last: Optional[dict[str, Any]] = None
        self._safety_net_start_ms: Optional[float] = None
        self._safety_net_logged = False
        # Episode stop levels (entry order cid -> stop distance) so a late
        # entry slice can carry the stop distance of its own episode (S18).
        self.episode_stops: dict[str, dict[str, Any]] = {}
        # Episode identity: protection state belongs to one entry order.
        self.episode_entry_cid: Optional[str] = None
        self.episode_intended_qty = 0.0
        self.stop_beyond_rejected = False
        self.close_rejection_base_ms: Optional[float] = None
        # T9 rate / cancellation / reconciliation schedules (exchange time).
        self.request_times: list[float] = []
        self.cancel_request_times: list[float] = []
        self.protective_new_order_times: list[float] = []
        self.non_protective_new_order_times: list[float] = []
        self.cancel_attempts: dict[str, dict[str, Any]] = {}
        self.pending_cancels: dict[str, dict[str, Any]] = {}
        self.venue_throttle_at_ms: Optional[float] = None
        self.venue_throttle_step = 0
        self.reconciled_missing_ids: set[str] = set()
        # S25: reduce-only orders that once had no proof of life.  Kept across
        # episodes: the venue can still execute or show one of them later.
        self.doubted_ids: set[str] = set()
        self.handled_terminal_ids: set[str] = set()
        self.processed_stop_accepts: set[str] = set()
        self.uncovered_attempted = False
        # T25/S6,S24: one provisional reduce-only stop while the owner of a
        # venue position is still being verified (attempted own entry).
        self.provisional_stop: Optional[dict[str, Any]] = None
        self._prov_state: Optional[dict[str, Any]] = None
        # T28/S24: a counted venue read proved the venue flat; no stop may be
        # placed (or re-armed) until a new fill or a non-flat read arrives.
        self._venue_flat_confirmed = False
        self.deferred_target_totals: dict[str, float] = {}
        self.deferred_target_creation = False
        self.target_retry_at_ms: Optional[float] = None
        self.target_intended_leaves: dict[int, float] = {}
        # T14/S21: live non-closed order index (rebuilt on set-size changes or
        # an order-event counter move; full scan is the fallback on any doubt).
        self._live_orders_index: Optional[tuple[tuple[int, int, int], list[Any]]] = None
        # Exchange-time schedules never move backwards (silence timer -> data return).
        self._last_now_ms: Optional[float] = None
        self._last_service_now: Optional[float] = None
        self._last_service_source: Optional[str] = None
        self._order_revision = 0
        # Fault guard: report once per position without hiding defects.
        self.fault_logged = False
        self.faults: list[BaseException] = _BoundedFaults(_MAX_RECORDED_FAULTS)
        self.fault_count = 0
        self.last_fault: Optional[dict[str, Any]] = None
        self._handling_fault = False
        self._dispatching_close = False

    # ── small adapters to the strategy ────────────────────────────────────
    def _cache(self):
        return getattr(self.s, "cache", None)

    def note_order_event(self) -> None:
        """Bump the order-event revision so the live order index rebuilds."""
        self._order_revision = int(getattr(self, "_order_revision", 0) or 0) + 1

    def _full_cache_orders(self, cache: Any = None, iid: Any = None) -> list[Any]:
        cache = self._cache() if cache is None else cache
        if iid is None:
            iid = getattr(self.s, "_instrument_id", None)
        if cache is None:
            return []
        try:
            orders = cache.orders(instrument_id=iid) or []
        except Exception:
            try:
                orders = cache.orders() or []
            except Exception:
                return []
        return [o for o in orders if o is not None and not _order_is_closed(o)]

    def _all_cache_orders(self) -> list[Any]:
        """Non-closed cache orders of this instrument, indexed on the hot path.

        Rebuilds when the sizes of ``client_order_ids()`` /
        ``client_order_ids_closed()`` change or an order-event counter moves;
        any exception or unexpected cached order falls back to the full scan.
        """
        cache = self._cache()
        iid = getattr(self.s, "_instrument_id", None)
        if cache is None:
            return []
        try:
            all_ids = cache.client_order_ids()
            closed_ids = cache.client_order_ids_closed()
            signature = (
                len(all_ids),
                len(closed_ids),
                int(getattr(self, "_order_revision", 0) or 0),
            )
        except Exception:
            return self._full_cache_orders(cache, iid)
        state = self._live_orders_index
        if state is not None and state[0] == signature:
            orders = state[1]
            for order in orders:
                if order is None or _order_is_closed(order):
                    state = None
                    break
                if iid is not None and getattr(order, "instrument_id", None) != iid:
                    state = None
                    break
            if state is not None:
                return list(orders)
        # Rebuild from the full scan (closed orders excluded).  The full scan is
        # authoritative and also sees an order reopened after being canceled.
        try:
            orders = self._full_cache_orders(cache, iid)
        except Exception:
            return []
        self._live_orders_index = (signature, list(orders))
        return list(orders)

    def _order(self, cid: Any):
        try:
            return self.s._cached_order(cid)
        except Exception:
            return None

    def _order_text(self, order: Any) -> Optional[str]:
        return _cid(getattr(order, "client_order_id", None)) if order is not None else None

    def _row_entry_side(self, row: Optional[dict]) -> Optional[str]:
        if not isinstance(row, dict):
            return None
        cid = _cid(row.get("entry_client_order_id"))
        if cid:
            order = self._order(cid)
            side = _side(getattr(order, "side", None)) if order is not None else None
            if side is not None:
                return side
        return _side(row.get("entry_side"))

    def _row_direction(self, row: Optional[dict]) -> Optional[str]:
        side = self._row_entry_side(row)
        if side == "BUY":
            return "LONG"
        if side == "SELL":
            return "SHORT"
        if isinstance(row, dict) and row.get("direction") in ("LONG", "SHORT"):
            return row.get("direction")
        return None

    # ── shared request / cancel schedules (T9) ────────────────────────────
    def _prune_request_windows(self, now: float) -> None:
        now = float(now)
        # Keep future-stamped requests too: an event batch can be recorded
        # slightly out of timestamp order (ns truncation); dropping them would
        # forget an already-sent HTTP request and let the next burst exceed
        # the cap.
        self.request_times = [
            t for t in self.request_times if now - t < 1000.0
        ]
        self.cancel_request_times = [
            t for t in self.cancel_request_times if now - t < 1000.0
        ]

    def _prune_new_orders(self, now: float) -> None:
        now = float(now)
        self.protective_new_order_times = [
            t for t in self.protective_new_order_times if now - t < 1000.0
        ]
        self.non_protective_new_order_times = [
            t for t in self.non_protective_new_order_times if now - t < 1000.0
        ]

    def new_order_allowed(self, now: float, *, protective: bool) -> bool:
        """Risk-engine submit budget: keep slots free for protection."""
        now = float(now)
        self._prune_new_orders(now)
        total = (
            len(self.protective_new_order_times)
            + len(self.non_protective_new_order_times)
        )
        if total >= _RISK_MAX_NEW_ORDERS_PER_SECOND:
            return False
        if not protective and len(self.non_protective_new_order_times) >= (
            _NON_PROTECTIVE_NEW_ORDERS_PER_SECOND
        ):
            return False
        return True

    def next_new_order_slot(self, now: float, *, protective: bool) -> float:
        now = float(now)
        self._prune_new_orders(now)
        slots = [now]
        if self.new_order_allowed(now, protective=protective):
            return now
        if not protective and len(self.non_protective_new_order_times) >= (
            _NON_PROTECTIVE_NEW_ORDERS_PER_SECOND
        ):
            ordered = sorted(self.non_protective_new_order_times)
            slots.append(ordered[-_NON_PROTECTIVE_NEW_ORDERS_PER_SECOND] + 1000.0)
        total = sorted(
            self.protective_new_order_times + self.non_protective_new_order_times
        )
        if len(total) >= _RISK_MAX_NEW_ORDERS_PER_SECOND:
            slots.append(total[-_RISK_MAX_NEW_ORDERS_PER_SECOND] + 1000.0)
        return max(slots)

    def _record_new_order(self, now: float, *, protective: bool) -> None:
        now = float(now)
        bucket = (
            self.protective_new_order_times
            if protective else self.non_protective_new_order_times
        )
        bucket.append(now)
        if len(bucket) > 64:
            del bucket[:-64]

    def _next_request_slot(
        self, now: float, *, first_uncovered: bool = False, cancel: bool = False,
        essential: bool = False, new_order: Optional[bool] = None,
        bypass_venue_throttle: bool = False,
    ) -> float:
        now = float(now)
        self._prune_request_windows(now)
        slots = [now]
        cap = (
            _MAX_AREA_REQUESTS_PER_SECOND if essential
            else _NORMAL_AREA_REQUESTS_PER_SECOND
        )
        if len(self.request_times) >= cap:
            slots.append(sorted(self.request_times)[-cap] + 1000.0)
        if (
            not first_uncovered
            and not bypass_venue_throttle
            and self.venue_throttle_at_ms is not None
            and now < float(self.venue_throttle_at_ms) - 1e-9
        ):
            slots.append(float(self.venue_throttle_at_ms))
        if cancel and len(self.cancel_request_times) >= _MAX_CANCELS_PER_SECOND:
            slots.append(min(self.cancel_request_times) + 1000.0)
        if new_order is not None:
            slots.append(self.next_new_order_slot(now, protective=bool(new_order)))
        return max(slots)

    def _request_allowed(
        self, now: float, *, first_uncovered: bool = False, cancel: bool = False,
        essential: bool = False, new_order: Optional[bool] = None,
        bypass_venue_throttle: bool = False,
    ) -> bool:
        now = float(now)
        return self._next_request_slot(
            now, first_uncovered=first_uncovered, cancel=cancel,
            essential=essential or first_uncovered, new_order=new_order,
            bypass_venue_throttle=bypass_venue_throttle,
        ) <= now

    def _record_request(
        self, now: float, *, cancel: bool = False, new_order: Optional[bool] = None,
    ) -> None:
        now = float(now)
        self.request_times.append(now)
        if len(self.request_times) > 64:
            self.request_times = self.request_times[-64:]
        if cancel:
            self.cancel_request_times.append(now)
            if len(self.cancel_request_times) > 32:
                self.cancel_request_times = self.cancel_request_times[-32:]
        if new_order is not None:
            self._record_new_order(now, protective=bool(new_order))

    def _note_venue_error(self, now: float, reason: Any) -> bool:
        text = str(reason or "")
        lower = text.lower()
        if not (
            "-1008" in text or "-1015" in text
            or "too many new orders" in lower
            or "too many requests" in lower
            or ("overloaded" in lower and "code" in lower)
        ):
            return False
        self.venue_throttle_step = min(self.venue_throttle_step + 1, 4)
        wait = min(
            _VENUE_THROTTLE_MAX_MS,
            _VENUE_THROTTLE_BASE_MS * (2 ** (self.venue_throttle_step - 1)),
        )
        self.venue_throttle_at_ms = max(
            float(self.venue_throttle_at_ms or 0.0),
            float(now) + wait,
        )
        return True

    def _note_venue_ok(self) -> None:
        self.venue_throttle_step = 0

    def note_external_request(
        self, now_ms: Optional[float] = None, *, new_order: bool = True,
    ) -> None:
        """Include a live-intrabar entry HTTP request in the per-second budget."""
        if not self._live():
            return
        now = self._now_ms(now_ms)
        if now > 0:
            if new_order:
                self._record_request(now, new_order=False)
            else:
                self._record_request(now)

    def note_external_cancel(self, now_ms: Optional[float] = None) -> None:
        """Include a live-intrabar watchdog/entry cancel in the request budget."""
        if not self._live():
            return
        now = self._now_ms(now_ms)
        if now > 0:
            self._record_request(now)

    def _cancel_spacing_ms(self, count: int) -> float:
        exponent = max(0, min(int(count) - 1, 4))
        return min(_CANCEL_RETRY_MAX_MS, _CANCEL_RETRY_BASE_MS * (2 ** exponent))

    def _cancel_ready(self, now: float, cid: str) -> bool:
        if cid in self.reconciled_missing_ids:
            return False
        rec = self.cancel_attempts.get(cid)
        if rec is not None:
            if rec.get("done"):
                return False
            if float(now) < float(rec.get("next_ms") or 0.0) - 1e-9:
                return False
        return True

    def _schedule_pending_cancel(self, now: float, cid: str, *, is_stop: bool) -> None:
        text = _cid(cid)
        if not text or text in self.reconciled_missing_ids:
            return
        rec = self.cancel_attempts.get(text)
        next_ms = self._next_request_slot(
            now, cancel=True, essential=rec is None, first_uncovered=rec is None,
        )
        if rec is not None:
            next_ms = max(next_ms, float(rec.get("next_ms") or now))
        existing = self.pending_cancels.get(text)
        if existing is not None:
            next_ms = min(next_ms, float(existing.get("next_ms") or next_ms))
            is_stop = bool(is_stop or existing.get("is_stop"))
        self.pending_cancels[text] = {
            "next_ms": max(float(next_ms), float(now) + 1.0),
            "is_stop": bool(is_stop),
            "held_for_cover": bool(existing and existing.get("held_for_cover")),
        }

    def _clear_cancel_tracking(self, cid: str, *, terminal: bool = False) -> None:
        text = _cid(cid)
        if not text:
            return
        self.pending_cancels.pop(text, None)
        self.expected_stop_cancels.discard(text)
        self.expected_target_cancels.discard(text)
        rec = self.cancel_attempts.get(text)
        if rec is not None and terminal:
            rec["awaiting"] = False
            rec["done"] = True
        elif rec is not None:
            rec["awaiting"] = False

    def _cover_stays_without(self, cid: str) -> bool:
        """The rule for every stop cancel: the open position stays covered.

        Counted: executing stops and the other accepted stops whose own cancel
        has not left. A close on its way is not cover: it may never land.
        """
        if self._venue_flat_confirmed or self._foreign_position_untouched():
            return True
        state = self.classification()
        accepted = state["accepted_stops"]
        if state["open_qty"] <= 1e-12 or not any(
            item["client_order_id"] == cid for item in accepted
        ):
            return True
        cover = state["executing_qty"] + sum(
            item["leaves_qty"] for item in accepted
            if item["client_order_id"] != cid and not item["pending_cancel"]
        )
        return cover + 1e-9 >= state["open_qty"]

    def _cancel_order_cid(
        self, cid: Any, *, is_stop: bool, order: Any = None,
        force: bool = False,
    ) -> bool:
        text = _cid(cid)
        if not text or text in self.reconciled_missing_ids:
            return False
        order = order if order is not None else self._order(text)
        if order is None:
            return False
        if _order_is_closed(order):
            self._clear_cancel_tracking(text, terminal=True)
            if is_stop:
                self.stop_ids.discard(text)
            return False
        if text in self.corrective_stop_ids and self._executing(order):
            # An executing corrective stop is closing the corrective quantity.
            return False
        if (
            is_stop
            and self._executing(order)
            and getattr(self.s, "_current_position", None) is not None
        ):
            return False
        status_name = getattr(getattr(order, "status", None), "name", "").upper()
        now = self._now_ms(None)
        if is_stop and not self._cover_stays_without(text):
            self._schedule_pending_cancel(now, text, is_stop=True)
            if text in self.pending_cancels:  # released once flat
                self.pending_cancels[text]["held_for_cover"] = True
            return False
        if (
            not force
            and status_name == "SUBMITTED"
            and getattr(order, "venue_order_id", None) is None
        ):
            # Only an order still young enough may have its cancel overtake
            # the submission; an old one whose acceptance report was lost is
            # cancelled by client order id so it cannot stay as an orphan.
            age = self._order_age_ms(order, now)
            if age is None or age < _YOUNG_ORDER_MS:
                self._schedule_pending_cancel(now, text, is_stop=is_stop)
                return False
        if not force and not self._cancel_ready(now, text):
            rec = self.cancel_attempts.get(text)
            if rec is not None and rec.get("done"):
                return False
            self._schedule_pending_cancel(now, text, is_stop=is_stop)
            return False
        # The venue throttle delays retries only, never a first cancel (or a
        # forced young-order cancel once its acceptance arrives).
        if not self._request_allowed(
            now, cancel=True,
            first_uncovered=force or text not in self.cancel_attempts,
        ):
            self._schedule_pending_cancel(now, text, is_stop=is_stop)
            return False
        rec = self.cancel_attempts.get(text) or {"count": 0}
        rec["count"] = int(rec.get("count", 0)) + 1
        rec["last_ms"] = float(now)
        rec["awaiting"] = True
        rec["done"] = False
        # Known by the venue when this cancel left: "unknown order" then means gone.
        rec["accepted"] = getattr(order, "venue_order_id", None) is not None
        rec["next_ms"] = float(now) + self._cancel_spacing_ms(rec["count"])
        self.cancel_attempts[text] = rec
        self._record_request(now, cancel=True)
        if is_stop:
            self.expected_stop_cancels.add(text)
        else:
            self.expected_target_cancels.add(text)
        try:
            ok = self.s._cancel_routine_bracket_order(order)
        except Exception:
            ok = False
        if not ok:
            if is_stop:
                self.expected_stop_cancels.discard(text)
            else:
                self.expected_target_cancels.discard(text)
            rec["awaiting"] = False
            rec["next_ms"] = float(now) + self._cancel_spacing_ms(rec["count"])
            self._schedule_pending_cancel(now, text, is_stop=is_stop)
            return False
        self.pending_cancels.pop(text, None)
        return True

    def _service_pending_cancels(self, now: float) -> None:
        if not self.pending_cancels:
            return
        now = float(now)
        for cid, rec in list(self.pending_cancels.items()):
            if cid in self.reconciled_missing_ids:
                self.pending_cancels.pop(cid, None)
                continue
            if now < float(rec.get("next_ms") or 0.0) - 1e-9:
                continue
            order = self._order(cid)
            if order is None:
                continue
            if _order_is_closed(order):
                self._clear_cancel_tracking(cid, terminal=True)
                continue
            self.pending_cancels.pop(cid, None)
            self._cancel_order_cid(
                cid, is_stop=bool(rec.get("is_stop")), order=order,
            )

    def _live(self) -> bool:
        try:
            return bool(self.s._live_intrabar_protection_active())
        except Exception:
            return False

    def _venue_net(self) -> Optional[float]:
        iid = getattr(self.s, "_instrument_id", None)
        pf = getattr(self.s, "portfolio", None)
        if iid is None:
            return None
        if pf is not None:
            try:
                value = float(pf.net_position(iid))
                if math.isfinite(value):
                    return value
            except Exception:
                pass
        cache = self._cache()
        if cache is None:
            return None
        total = 0.0
        try:
            positions = cache.positions_open(instrument_id=iid) or []
        except Exception:
            try:
                positions = cache.positions_open() or []
            except Exception:
                return None
        for position in positions:
            if position is None:
                continue
            raw = getattr(position, "signed_decimal_qty", None)
            if raw is None:
                raw = getattr(position, "signed_qty", None)
            if raw is None:
                side = getattr(getattr(position, "side", None), "name", "")
                qty = _f(getattr(position, "quantity", 0.0))
                total += qty if str(side).upper() == "LONG" else (-qty if qty else 0.0)
                continue
            total += _f(raw)
        return total if math.isfinite(total) else None

    def _episode_state_now(self) -> Optional[dict[str, Any]]:
        cached = getattr(self, "_episode_state", None)
        sync = getattr(self.s, "_sync_live_episode_state", None)
        if callable(sync):
            try:
                fresh = sync()
                if isinstance(fresh, dict):
                    self._episode_state = fresh
                    return fresh
            except Exception:
                pass
        return cached if isinstance(cached, dict) else None

    def _cancel_wrong_side_stops(self, now: float) -> None:
        """S24: a hand reverse flips the venue side; the old stop is wrong side."""
        direction = self._stop_direction()
        if direction not in ("LONG", "SHORT"):
            return
        want = "SELL" if direction == "LONG" else "BUY"
        ids = {_cid(x) for x in self.stop_ids if _cid(x)}
        primary = _cid(getattr(self.s, "_bracket_sl_id", None))
        if primary:
            ids.add(primary)
        rep = self.stop_replacement
        rep_cid = _cid(rep.get("client_order_id")) if isinstance(rep, dict) else None
        if rep_cid:
            ids.add(rep_cid)
        for oid in sorted(ids):
            order = self._order(oid)
            if order is None or _order_is_closed(order):
                continue
            side = _side(getattr(order, "side", None))
            if side not in (None, want) and not getattr(order, "is_pending_cancel", False):
                self._cancel_stop(order)
                self.stop_ids.discard(oid)
                if isinstance(rep, dict) and oid == rep_cid:
                    self.stop_replacement = None
                if primary == oid:
                    self.s._bracket_sl_id = None

    def _stop_direction(self) -> Optional[str]:
        """Real side of the venue position when it disagrees with the belief."""
        net = self._venue_net()
        pos = getattr(self.s, "_current_position", None)
        belief = getattr(pos, "direction", None)
        if net is not None and abs(net) > 1e-9:
            real = "LONG" if net > 0 else "SHORT"
            if belief not in ("LONG", "SHORT") or belief != real:
                return real
            return belief
        return belief

    def _stop_trigger_for(self, direction: Optional[str]) -> Optional[float]:
        pos = getattr(self.s, "_current_position", None)
        belief = getattr(pos, "direction", None)
        sl = getattr(pos, "current_sl", None)
        if direction == belief and sl is not None:
            return self._trigger_price(sl)
        price = _f(self._safe_last_price_fallback())
        entry = _f((getattr(self.s, "_native_open_trade", None) or {}).get("entry_price"))
        distance = 0.0
        for candidate in reversed(list(self.episode_stops.values())):
            sl_rec = _f(candidate.get("sl"))
            ep_rec = _f(candidate.get("entry"))
            if sl_rec > 0 and ep_rec > 0:
                distance = abs(ep_rec - sl_rec)
                break
        if distance <= 1e-9 and sl is not None and entry > 0:
            distance = abs(entry - _f(sl))
        if price <= 0:
            return None
        if distance <= 1e-9:
            distance = price * 0.01
        trigger = price + distance if direction == "SHORT" else price - distance
        if trigger <= 0:
            return None
        try:
            return self.s._stop_trigger_price(trigger)
        except Exception:
            return trigger

    def _foreign_position_untouched(self) -> bool:
        state = self._episode_state_now()
        if not state:
            return False
        if state.get("intervened_active") or state.get("adopted_open"):
            return False
        foreign = state.get("foreign_open")
        if not foreign:
            return False
        # A hand order known by its own identity (user stream / external) is
        # not adopted. An unknown venue residue is left to the owner truth.
        return bool(foreign.get("cids"))

    # ── T12: cached truth (position + open/unknown entries, never a flag) ──
    def _session_order(self, order: Any) -> bool:
        sid = str(getattr(self.s, "id", "") or "")
        osid = str(getattr(order, "strategy_id", "") or "")
        if osid == "EXTERNAL":
            return False
        if sid and osid and osid != sid:
            return False
        return True

    def _order_leaves(self, order: Any) -> float:
        leaves = _f(getattr(order, "leaves_qty", 0.0))
        if leaves <= 1e-12:
            leaves = max(
                _f(getattr(order, "quantity", 0.0))
                - _f(getattr(order, "filled_qty", 0.0)),
                0.0,
            )
        return max(leaves, 0.0)

    def _order_age_ms(self, order: Any, now: float) -> Optional[float]:
        """Age on the node clock that stamped `ts_init`, never across clocks."""
        born = self._event_ms(getattr(order, "ts_init", None))
        if born <= 0:
            return None
        try:
            now = self.s.clock.timestamp_ns() / 1_000_000.0
        except Exception:
            pass
        return now - born

    def _unproven(self, cid: Any, order: Any) -> bool:
        """A doubted order the venue has still not shown (no venue order id)."""
        if _cid(cid) not in self.doubted_ids or order is None:
            return False
        if getattr(order, "venue_order_id", None) is not None:
            return False
        status = getattr(getattr(order, "status", None), "name", "")
        return status in ("INITIALIZED", "SUBMITTED", "PENDING_CANCEL")

    def note_doubtful(self, cid: Any, now_ms: Optional[float] = None) -> None:
        """S25: a reduce-only order without proof of life is not cover.

        It stays tracked (and asked by the reconciler).  A stop is replaced by
        a new one and a close is sent again: a second reduce-only order can
        never open the opposite side, time without a stop can lose money.
        """
        text = _cid(cid)
        if not text or not self._live() or text in self.doubted_ids:
            return
        order = self._order(text)
        if (
            order is None or _order_is_closed(order)
            or not getattr(order, "is_reduce_only", False)
            or getattr(order, "venue_order_id", None) is not None
            # A provisional stop has its own owner and replacement rules.
            or "RTB-LEG:provisional_stop" in (getattr(order, "tags", None) or ())
        ):
            return
        now = self._now_ms(now_ms)
        otype = _order_type(getattr(order, "order_type", None))
        if otype == "STOP_MARKET":
            self.doubted_ids.add(text)
            self.stop_ids.add(text)
            rep = self.stop_replacement
            if isinstance(rep, dict) and text == _cid(rep.get("client_order_id")):
                self.stop_replacement = None
                if rep.get("trailing") and _f(rep.get("target_trigger")) > 0:
                    self.stop_queued_trigger = _f(rep.get("target_trigger"))
                    self.stop_queued_trailing = True
            pending = self.pending_protection
            if isinstance(pending, dict) and pending.get("stage") == "stop_submitted":
                pending["stage"] = "waiting"
            self.stop_retry_at_ms = None
            logger.warning(
                "[native] stop %s has no proof of life; sending another "
                "reduce-only stop while it is asked", text,
            )
            self._ensure_stop_cover(now, resize_to_open=True, ignore_passed=True)
            return
        if otype == "LIMIT" and self._is_protection_target_cid(text):
            # Not cover: it stays where it is until its absence is final.
            self.doubted_ids.add(text)
            return
        if otype != "MARKET":
            return
        pending = getattr(self.s, "_pending_native_exit", None)
        is_pending = (
            isinstance(pending, dict)
            and _cid(pending.get("exit_client_order_id")) == text
        )
        self.doubted_ids.add(text)
        logger.warning(
            "[native] close %s has no proof of life; sending another "
            "reduce-only close while it is asked", text,
        )
        if self.classification()["close_in_flight"]:
            return
        if not (is_pending or text in self.active_close_ids):
            # A shutdown or corrective close: its own service sends the next
            # one; until then the position must have its stop.
            self.restore_stop_after_close_rejection(now)
            return
        if isinstance(pending, dict):
            pending["_dispatch_rejected"] = True
        self._close_terminal_schedule(
            now, "unanswered", "result unknown", restore_stop=True,
        )

    def _cancel_extra_stops(self) -> None:
        """Both a doubted stop and its substitute are alive: cancel the extra."""
        if not self.doubted_ids:
            return
        state = self.classification()
        open_qty = state["open_qty"]
        items = [i for i in state["accepted_stops"] if not i["pending_cancel"]]
        if open_qty <= 1e-12 or len(items) < 2 or not any(
            i["client_order_id"] in self.doubted_ids for i in items
        ):
            return
        covered = state["executing_qty"]
        kept = None
        for item in sorted(items, key=lambda i: i["client_order_id"] in self.doubted_ids):
            if covered + 1e-9 >= open_qty:
                self._cancel_stop(item["order"])
                continue
            covered += item["leaves_qty"]
            kept = item["client_order_id"]
        if kept is not None:
            self.s._bracket_sl_id = kept

    def _live_cover_qty(self) -> float:
        """Quantity covered by live strategy stops/closes in the cache."""
        orders = self._all_cache_orders()
        total = 0.0
        protect_direction = self._stop_direction()
        protect_side = (
            "SELL" if protect_direction == "LONG" else
            ("BUY" if protect_direction == "SHORT" else None)
        )
        for order in orders:
            if order is None or not self._session_order(order):
                continue
            if _order_is_closed(order):
                continue
            if not bool(getattr(order, "is_reduce_only", False)):
                continue
            if self._unproven(getattr(order, "client_order_id", None), order):
                continue
            if protect_side and _side(getattr(order, "side", None)) not in (None, protect_side):
                continue
            otype = _order_type(getattr(order, "order_type", None))
            tags = {str(t) for t in (getattr(order, "tags", None) or ())}
            if otype not in ("STOP_MARKET", "MARKET") and not (
                tags & {
                    "RTB-LEG:stop_loss", "RTB-LEG:corrective_stop",
                    "RTB-LEG:reconcile_stale_fill", "RTB-LEG:truth_close",
                }
            ):
                continue
            leaves = self._order_leaves(order)
            if leaves > 1e-12:
                total += leaves
        return total

    def _has_live_market_close(self) -> bool:
        orders = self._all_cache_orders()
        for order in orders:
            if order is None or not self._session_order(order):
                continue
            if _order_is_closed(order):
                continue
            if not bool(getattr(order, "is_reduce_only", False)):
                continue
            if _order_type(getattr(order, "order_type", None)) != "MARKET":
                continue
            if self._unproven(getattr(order, "client_order_id", None), order):
                continue
            if self._order_leaves(order) > 1e-12:
                return True
        return False

    def _working_entry_orders(self) -> list[Any]:
        """Entry orders of this strategy still open or of unknown outcome."""
        out: list[Any] = []
        seen: set[str] = set()
        orders = self._all_cache_orders()
        for order in orders:
            if order is None or not self._session_order(order):
                continue
            if _order_is_closed(order):
                continue
            tags = {str(t) for t in (getattr(order, "tags", None) or ())}
            if "RTB-LEG:entry" not in tags:
                continue
            cid = _cid(getattr(order, "client_order_id", None))
            if cid:
                seen.add(cid)
            out.append(order)
        pending = getattr(self.s, "_pending_native_entry", None)
        if isinstance(pending, dict):
            cid = _cid(pending.get("client_order_id"))
            if cid is None:
                out.append(pending)
            elif cid not in seen:
                order = self._order(cid)
                if order is None or not _order_is_closed(order):
                    out.append(order if order is not None else pending)
        return out

    def truth_flat(self) -> bool:
        """Owner truth: flat only when cache net is zero and no entry is working."""
        net = self._venue_net()
        if net is not None and abs(net) > 1e-9:
            return False
        return not self._working_entry_orders()

    def _truth_close(self, now: float, qty: float, net: float, reason: str) -> bool:
        if qty <= 1e-12:
            return False
        last = getattr(self, "_truth_close_at_ms", None)
        if last is not None and 0.0 <= now - last < _CLOSE_UNCOVERED_MAX_MS:
            return False
        if self._has_live_market_close():
            return False
        if not self._request_allowed(
            now, first_uncovered=True, essential=True, new_order=True,
        ):
            return False
        qty_obj = self.s._safe_native_quantity(float(qty))
        if qty_obj is None:
            return False
        side = OrderSide.SELL if net > 0 else OrderSide.BUY
        cid = None
        try:
            order = self.s.order_factory.market(
                instrument_id=self.s._instrument_id,
                order_side=side,
                quantity=qty_obj,
                reduce_only=True,
                tags=["RTB-LEG:truth_close"],
            )
            cid = _cid(getattr(order, "client_order_id", None))
            self.s._record_fresh_order_role(order, "exit")
            self.s._record_submitted_client_order_id(order)
            if cid:
                self.truth_close_ids.add(cid)
            self._truth_close_at_ms = float(now)
            self._record_request(now, new_order=True)
            if self.s.submit_order(order) is False:
                raise RuntimeError("truth close dispatch refused")
            self._note_venue_ok()
            logger.warning(
                "[native] uncovered strategy quantity %.6f (net=%.6f) closed "
                "reduce-only (%s)", qty, net, reason,
            )
            return True
        except Exception as exc:
            if cid:
                self.truth_close_ids.discard(cid)
            self._note_venue_error(now, exc)
            logger.critical(
                "[native] truth close failed for uncovered %.6f: %s: %s",
                qty, type(exc).__name__, exc,
            )
            return False

    def _protect_untracked_truth(
        self, now: float, price: float = 0.0, *, close_covered: bool = False,
    ) -> bool:
        """Protect/close any cached strategy quantity not covered by live orders.

        A pending late-entry corrective row already owns its own slice with
        its own close/stop retries; never race it with a generic truth close.
        """
        if self._identity_ambiguous():
            return False
        if self.has_pending_corrective():
            return False
        net = self._venue_net()
        if net is None or abs(net) <= 1e-9:
            return False
        abs_net = abs(net)
        covers = self._live_cover_qty()
        uncovered = max(abs_net - covers, 0.0)
        if uncovered <= 1e-9:
            if not close_covered:
                return False
            if covers > 1e-9 or self._has_live_market_close():
                qty = abs_net
            else:
                qty = abs_net
        else:
            qty = uncovered
        if qty <= 1e-9:
            return False
        # Never stack a second market close while one is already working.
        if self._has_live_market_close() and not close_covered:
            return False
        if close_covered and self._has_live_market_close():
            return False
        return self._truth_close(
            now, qty, net,
            "uncovered cache quantity" if uncovered > 1e-9 else "belief mismatch",
        )

    def _truth_tracks_position(
        self, pos: Any, trade: Any, net: float,
    ) -> bool:
        if pos is None or not isinstance(trade, dict) or abs(net) <= 1e-9:
            return False
        direction = getattr(pos, "direction", None)
        if direction == "LONG" and net <= 0.0:
            return False
        if direction == "SHORT" and net >= 0.0:
            return False
        return direction in ("LONG", "SHORT")

    def _active_corrective_outstanding(self, trade: Optional[dict] = None) -> float:
        """Corrective quantity carried by a previous entry while another episode is open."""
        row = self.corrective_row
        if row is None or row is trade:
            return 0.0
        if row.get("status") != "OPEN":
            return 0.0
        amt = _f(row.get("remaining_quantity"))
        if amt <= 1e-12:
            return 0.0
        active = getattr(self.s, "_native_open_trade", None)
        if active is None or active is row:
            return 0.0
        direction = getattr(getattr(self.s, "_current_position", None), "direction", None)
        return amt if self._row_direction(row) == direction else 0.0

    def _open_qty(self, trade: Optional[dict] = None) -> float:
        net = self._venue_net()
        if net is not None:
            # S24: the open quantity is the whole venue position; a stale belief
            # on a flat account must not keep sending stops.
            qty = abs(net)
            corr = self._active_corrective_outstanding(trade)
            if corr > 0.0:
                qty = max(qty - corr, 0.0)
            return qty
        try:
            qty = float(self.s._intrabar_protection_open_qty(trade))
        except Exception:
            return 0.0
        corr = self._active_corrective_outstanding(trade)
        if corr > 0.0:
            qty = max(qty - corr, 0.0)
        return qty

    def _event_ms(self, ts_event: Any, fallback: float = 0.0) -> float:
        try:
            value = float(ts_event)
        except (TypeError, ValueError):
            return float(fallback or 0.0)
        if value <= 0:
            return float(fallback or 0.0)
        # Events carry nanoseconds; callers sometimes already pass milliseconds.
        # Match the strategy's integer-millisecond exchange time (truncation),
        # avoiding large-float rounding that desynchronises schedules by 0.0002 ms.
        return float(int(value) // 1_000_000) if value > 1e13 else value

    def _now_ms(self, supplied: Optional[float] = None) -> float:
        value = 0.0
        if supplied is not None:
            try:
                value = float(supplied)
                if not (math.isfinite(value) and value > 0):
                    value = 0.0
            except (TypeError, ValueError):
                value = 0.0
        if value <= 0.0:
            try:
                raw = float(self.s._intrabar_event_now_ms())
                if math.isfinite(raw) and raw > 0:
                    value = raw
            except Exception:
                pass
        if value <= 0.0:
            return 0.0
        if self._last_now_ms is not None and value < self._last_now_ms:
            value = self._last_now_ms
        self._last_now_ms = value
        return value

    def _stop_passed(self, direction: Any, stop: Any, price: float) -> bool:
        try:
            return bool(self.s._intrabar_stop_passed(direction, stop, price))
        except Exception:
            return False

    def _trigger_price(self, stop: Any):
        try:
            return self.s._stop_trigger_price(stop)
        except Exception:
            return stop

    def _trigger_float(self, stop: Any) -> Optional[float]:
        price = self._trigger_price(stop)
        if price is None:
            return None
        try:
            value = float(price)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None

    def _executing(self, order: Any) -> bool:
        try:
            return bool(self.s._intrabar_stop_order_is_executing(order))
        except Exception:
            return False

    def _accepted(self, order: Any) -> bool:
        try:
            return bool(self.s._intrabar_stop_order_is_accepted(order))
        except Exception:
            return False

    def _set_sl_id(self, value: Any) -> None:
        self.s._bracket_sl_id = _cid(value)

    def reset_fault_episode(self) -> None:
        """Re-arm the one CRITICAL per position; session count/last persist."""
        self.fault_logged = False

    def active_position_quantity(self, raw_qty: Any) -> float:
        """Venue net quantity with a pending corrective slice of an old entry removed."""
        qty = _f(raw_qty)
        corr = self._active_corrective_outstanding(
            getattr(self.s, "_native_open_trade", None)
        )
        if corr > 0.0:
            return max(qty - corr, 0.0)
        return qty

    def has_pending_corrective(self) -> bool:
        row = self.corrective_row
        if row is None or row.get("status") != "OPEN":
            return False
        if _f(row.get("remaining_quantity")) > 1e-12:
            return True
        return bool(self.corrective_close_ids) or self.corrective_retry_at_ms is not None

    def fault_status(self) -> dict[str, Any]:
        return {
            "count": int(self.fault_count),
            "last": dict(self.last_fault) if isinstance(self.last_fault, dict) else None,
            "recorded": len(self.faults),
            "safety_net_count": int(self.safety_net_count),
            "safety_net_last": (
                dict(self.safety_net_last)
                if isinstance(self.safety_net_last, dict) else None
            ),
        }

    def safety_net_status(self) -> dict[str, Any]:
        return {
            "count": int(self.safety_net_count),
            "last": (
                dict(self.safety_net_last)
                if isinstance(self.safety_net_last, dict) else None
            ),
            "active": self._safety_net_start_ms is not None,
            "since": self._safety_net_start_ms,
        }

    def _reset_stop_retry(self) -> None:
        self.stop_retry_count = 0
        self.stop_retry_at_ms = None
        self.stop_retry_logged = False
        self.stop_bypass_used = False

    def _reset_close_retry(self) -> None:
        self.close_retry_at_ms = None
        self.close_rejection_base_ms = None
        self.close_retry_notified = False
        self.close_retry_reason = None
        self.close_retry_count = 0
        try:
            self.s._native_exit_rejection_count = 0
        except Exception:
            pass
        try:
            self.s._reset_live_close_retry_episode()
        except Exception:
            pass

    def _close_spacing(self, count: int) -> float:
        exponent = max(0, min(int(count) - 1, 16))
        return min(_CLOSE_RETRY_MAX_MS, _CLOSE_RETRY_BASE_MS * (2 ** exponent))

    # ── classification (one model for every decision) ────────────────────
    def classification(self) -> dict[str, Any]:
        eps = 1e-12
        trade = getattr(self.s, "_native_open_trade", None)
        open_qty = self._open_qty(trade)
        if not math.isfinite(open_qty) or open_qty <= eps:
            open_qty = 0.0
        stop_ids = {_cid(x) for x in self.stop_ids if _cid(x)}
        self.stop_ids = set(stop_ids)
        primary = _cid(getattr(self.s, "_bracket_sl_id", None))
        if primary:
            stop_ids.add(primary)
        rep = self.stop_replacement
        if isinstance(rep, dict):
            rep_cid = _cid(rep.get("client_order_id"))
            if rep_cid:
                stop_ids.add(rep_cid)
        executing_stops = []
        accepted_stops = []
        pending_stops = []
        wrong_side_stops = []
        live_stop_ids: set[str] = set()
        protect_direction = self._stop_direction()
        protect_side = (
            "SELL" if protect_direction == "LONG" else
            ("BUY" if protect_direction == "SHORT" else None)
        )
        for oid in sorted(stop_ids):
            order = self._order(oid)
            if order is None:
                continue
            if _order_is_closed(order):
                self.stop_ids.discard(oid)
                self.expected_stop_cancels.discard(oid)
                if primary == oid:
                    primary = None
                    try:
                        self.s._bracket_sl_id = None
                    except Exception:
                        pass
                continue
            leaves = _f(getattr(order, "leaves_qty", 0.0))
            if leaves <= eps:
                leaves = max(
                    _f(getattr(order, "quantity", 0.0))
                    - _f(getattr(order, "filled_qty", 0.0)),
                    0.0,
                )
            if leaves <= eps:
                continue
            pending_cancel = bool(getattr(order, "is_pending_cancel", False)) or (
                oid in self.expected_stop_cancels
            )
            entry = {
                "client_order_id": oid,
                "leaves_qty": leaves,
                "order": order,
                "pending_cancel": pending_cancel,
            }
            if protect_side and _side(getattr(order, "side", None)) not in (None, protect_side):
                # S24: an order of the bot on the opposite side of the venue
                # position does not protect it; never count it as cover.
                wrong_side_stops.append(entry)
                continue
            if self._unproven(oid, order):
                continue
            live_stop_ids.add(oid)
            if self._executing(order):
                executing_stops.append(entry)
            elif self._accepted(order):
                accepted_stops.append(entry)
            else:
                pending_stops.append(entry)
        if primary is not None and primary not in live_stop_ids:
            try:
                self.s._bracket_sl_id = None
            except Exception:
                pass

        close_in_flight = False
        close_qty = 0.0
        pending_exit = getattr(self.s, "_pending_native_exit", None)
        close_ids = {_cid(x) for x in self.active_close_ids if _cid(x)}
        self.active_close_ids = set(close_ids)
        if isinstance(pending_exit, dict):
            pending_cid = _cid(pending_exit.get("exit_client_order_id"))
            if pending_cid and pending_exit.get("source") != "bracket_fill":
                close_ids.add(pending_cid)
        working_close_ids: list[str] = []
        for cid in sorted(close_ids):
            if cid in self.corrective_close_ids:
                continue
            order = self._order(cid)
            if order is None:
                continue
            if _order_is_closed(order):
                self.active_close_ids.discard(cid)
                continue
            if self._unproven(cid, order):
                continue
            leaves = _f(getattr(order, "leaves_qty", 0.0))
            if leaves <= eps:
                leaves = max(
                    _f(getattr(order, "quantity", 0.0))
                    - _f(getattr(order, "filled_qty", 0.0)),
                    0.0,
                )
            if leaves <= eps:
                continue
            working_close_ids.append(cid)
            close_qty += leaves
            self.active_close_ids.add(cid)
        if working_close_ids:
            close_in_flight = True
            if close_qty <= eps:
                close_qty = open_qty
            close_qty = min(close_qty, open_qty) if open_qty > 0 else 0.0
        # Mirror, never decide: decisions below use the per-order state.
        self.close_in_flight = bool(close_in_flight)

        executing_qty = sum(item["leaves_qty"] for item in executing_stops)
        accepted_qty = sum(item["leaves_qty"] for item in accepted_stops)
        covered_qty = close_qty + executing_qty + accepted_qty
        uncovered_qty = max(open_qty - covered_qty, 0.0)
        if open_qty <= eps or uncovered_qty <= 1e-9:
            self.uncovered_attempted = False
        return {
            "open_qty": open_qty,
            "close_in_flight": close_in_flight,
            "close_in_flight_qty": close_qty,
            "dispatched_close_covers_open": bool(
                close_in_flight and close_qty + 1e-9 >= open_qty
            ),
            "stop_close_scheduled": self.pending_stop_exit is not None,
            "executing_stops": executing_stops,
            "accepted_stops": accepted_stops,
            "pending_stops": pending_stops,
            "wrong_side_stops": wrong_side_stops,
            "executing_qty": executing_qty,
            "accepted_qty": accepted_qty,
            "covered_qty": covered_qty,
            "uncovered_qty": uncovered_qty,
        }

    def _lasting_uncovered(self, state: dict[str, Any]) -> bool:
        """Open quantity with no cover that survives the cancels in flight."""
        lasting = state["executing_qty"] + state["close_in_flight_qty"] + sum(
            item["leaves_qty"] for item in state["accepted_stops"]
            if not item["pending_cancel"]
        )
        return state["open_qty"] - lasting > 1e-9

    # ── event-time services ───────────────────────────────────────────────
    def on_trade_tick(self, now_ms: float, price: float, ts_event: int = 0) -> None:
        self.service(now_ms=now_ms, price=price, ts_event=ts_event, source="trade")

    def on_quote_tick(
        self, now_ms: float, bid: Optional[float] = None, ask: Optional[float] = None,
    ) -> None:
        price = getattr(self.s, "_last_trade_price", None)
        self.service(
            now_ms=now_ms, price=float(price) if price else 0.0,
            source="quote", bid=bid, ask=ask,
        )

    def service(
        self, *, now_ms: Optional[float] = None, price: float = 0.0,
        ts_event: int = 0, source: str = "event",
        bid: Optional[float] = None, ask: Optional[float] = None,
    ) -> None:
        """Advance every live-intrabar schedule for this event time."""
        if not self._live():
            return
        now = self._now_ms(now_ms)
        if (
            source != "timer"
            and self._last_service_source == "timer"
            and self._last_service_now == now
        ):
            # A market tick at the same exchange millisecond as the silence
            # timer: the timer already advanced every schedule for this now.
            return
        self._last_service_now = now
        self._last_service_source = source
        self._capture_episode_stop()
        self._episode_state_now()
        # Cancels and the flat-position sweep run even after the position closes.
        self._service_pending_cancels(now)
        self._service_provisional_stop(now, price)
        if self._identity_ambiguous():
            return
        self._cancel_wrong_side_stops(now)
        # Late-entry corrective close (base position already flat or alongside
        # a newer position episode).
        self.service_corrective(now, price)
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        # T12: cached truth is the net position plus open/unknown entries,
        # never a flag that one event may have cleared. Any uncovered cached
        # quantity is protected/closed on this event.
        net = self._venue_net()
        if net is not None and abs(net) > 1e-9:
            if self._foreign_position_untouched():
                settle_foreign = getattr(
                    self.s, "_settle_belief_to_foreign_position", None,
                )
                if callable(settle_foreign):
                    try:
                        settle_foreign(now)
                    except Exception:
                        pass
                self.pending_protection = None
                self._service_pending_cancels(now)
                return
            if not self._truth_tracks_position(pos, trade, net):
                if self._protect_untracked_truth(now, price):
                    return
        if pos is None or trade is None:
            # Still allow queued close retries if the venue position exists.
            if pos is None and self.pending_stop_exit is None:
                self.pending_protection = None
                self._service_pending_cancels(now)
                return
            if pos is None:
                self._service_pending_cancels(now)
                return
        # 1. A close already dispatched suppresses duplicate closes; keep the
        #    scheduled stop exit for later if that close fails.
        state = self.classification()
        # 2. Stop-passed check while the stop is not (yet) accepted.
        self._service_stop_passed(now, source)
        # 3. Pending scheduled stop-loss close (respecting close schedule).
        self._service_pending_stop_close(now, price)
        # 4. Queued generic close / retry of a rejected close.
        self._service_close_retry(now, price)
        # 5. Restore/attempt a missing stop on its retry spacing, and retry at
        #    once when a fresh quote returns to the safe side.
        self._service_stop_retry(
            now, price, source, bid=bid, ask=ask,
        )
        # 6. Deferred target requests blocked by the shared request schedule.
        # A silence timer never spends its slots on profit targets: stop/close
        # protection and the venue read own the silent market; targets resume on
        # the next real market event.
        if source != "timer":
            self._service_deferred_targets(now)
        self._service_pending_cancels(now)

    def _service_stop_passed(self, now: float, source: str) -> None:
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return
        if self.pending_stop_exit is not None:
            return
        sl = getattr(pos, "current_sl", None)
        if not sl:
            return
        direction = self._stop_direction() or getattr(pos, "direction", None)
        trigger = self._stop_trigger_for(direction)
        if trigger is None:
            trigger = sl
        last_price = getattr(self.s, "_last_trade_price", None)
        if last_price is None:
            return
        state = self.classification()
        if state["dispatched_close_covers_open"]:
            return
        # Only when no accepted/executing stop covers the open position: an
        # accepted stop (or an executing one) is handled by the venue itself.
        covering_non_cancel = any(
            not item.get("pending_cancel")
            for item in state["accepted_stops"]
        ) or bool(state["executing_stops"])
        if covering_non_cancel:
            return
        fill_ts = 0
        pending = self.pending_protection
        if isinstance(pending, dict):
            fill_ts = int((pending.get("fill") or {}).get("ts_event") or 0)
        if not fill_ts:
            fill_ts = int(trade.get("entry_time") or 0)
        last_ts = int(getattr(self.s, "_last_trade_ts_ns", 0) or 0)
        if fill_ts and last_ts and last_ts < fill_ts:
            return
        if not self._stop_passed(direction, trigger, float(last_price)):
            return
        self.pending_protection = None
        self.schedule_stop_close(trigger, last_ts or int(now * 1_000_000))
        # The first close of an episode is immediate; otherwise the scheduled
        # close waits for its exchange-time slot.
        if self._close_due(now):
            self._dispatch_scheduled_close(now, float(last_price))

    def schedule_stop_close(
        self, stop: Any, ts_event: int = 0, *,
        reason: str = "stop_loss", keep_stop: bool = False,
    ) -> None:
        if self.pending_stop_exit is None:
            self.pending_stop_exit = {
                "stop": self._trigger_float(stop),
                "ts_event": int(ts_event or 0),
                "reason": reason,
                "keep_stop": bool(keep_stop),
            }
        else:
            # Keep the earliest scheduled stop close; refresh the level if set.
            if self.pending_stop_exit.get("stop") is None:
                self.pending_stop_exit["stop"] = self._trigger_float(stop)
            if reason != "stop_loss":
                self.pending_stop_exit["reason"] = reason
            if keep_stop:
                self.pending_stop_exit["keep_stop"] = True

    def _close_due(self, now: float) -> bool:
        for gate in (self.close_retry_at_ms, self.close_next_allowed_ms):
            if gate is not None and float(now) < float(gate) - 1e-9:
                return False
        return True

    def _service_pending_stop_close(self, now: float, price: float) -> None:
        if self.pending_stop_exit is None:
            return
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            self.pending_stop_exit = None
            return
        state = self.classification()
        if state["close_in_flight"] or state["open_qty"] <= 1e-12:
            return
        if not self._close_due(now):
            return
        self._dispatch_scheduled_close(now, price)

    def _dispatch_scheduled_close(self, now: float, price: float) -> None:
        pending = self.pending_stop_exit
        if pending is None:
            return
        stop = pending.get("stop")
        reason = pending.get("reason") or "stop_loss"
        signal = ExitSignal(reason, stop)
        exit_price = price if price and price > 0 else self._safe_last_price_fallback()
        sent = self._request_close_impl(
            signal, float(exit_price), now, cancel_entry=True, from_stop=True,
            keep_stop=bool(pending.get("keep_stop", False)),
        )
        if sent:
            self.pending_stop_exit = None

    def _last_price_fallback(self) -> float:
        last = getattr(self.s, "_last_trade_price", None)
        if last is not None:
            try:
                if float(last) > 0:
                    return float(last)
            except (TypeError, ValueError):
                pass
        trade = getattr(self.s, "_native_open_trade", None) or {}
        return _f(trade.get("entry_price"))

    def _safe_last_price_fallback(self) -> float:
        value = self.guard("_last_price_fallback", self._last_price_fallback)
        try:
            out = float(value) if value is not None else 0.0
        except (TypeError, ValueError):
            return 0.0
        return out if math.isfinite(out) else 0.0

    def safe_last_price_fallback(self) -> float:
        return self._safe_last_price_fallback()

    def service_corrective(self, now: float, price: Optional[float] = None) -> None:
        if price is None:
            price = self._safe_last_price_fallback()
        self.guard("_service_corrective", self._service_corrective, now, price)

    def _service_close_retry(self, now: float, price: float) -> None:
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return
        if self.close_in_flight:
            return
        pending = getattr(self.s, "_pending_native_exit", None)
        # A partially filled bracket leg is not our market-close state.
        if isinstance(pending, dict) and pending.get("source") == "bracket_fill":
            pending = None
        if self.queued_close is not None:
            if not self._close_due(now):
                return
            queued = self.queued_close
            sent = self._request_close_impl(
                queued["exit_signal"], queued["price"], now,
                cancel_entry=queued.get("cancel_entry", True),
                keep_stop=bool(queued.get("keep_stop", False)),
            )
            if sent:
                self.queued_close = None
            return
        if isinstance(pending, dict) and pending.get("_dispatch_rejected", False):
            if not self._close_due(now):
                return
            reason = pending.get("reason") or "stop_loss"
            close_pct = pending.get("close_pct")
            signal = ExitSignal(reason, pending.get("exit_price"),
                                close_pct=close_pct if close_pct is not None else 100.0)
            sent = self._request_close_impl(
                signal, self._safe_last_price_fallback(), now, cancel_entry=True,
                keep_stop=self.keep_stop_while_closing,
            )
            if sent:
                pending.pop("_dispatch_rejected", None)

    def _maybe_retry_stop_on_safe_quote(
        self, now: float, bid: Optional[float], ask: Optional[float],
    ) -> bool:
        """A beyond-stop rejection is retried at once when the quote is safe."""
        if not self.stop_beyond_rejected:
            return False
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return False
        sl = getattr(pos, "current_sl", None)
        trigger = self._trigger_float(sl)
        if trigger is None:
            return False
        direction = getattr(pos, "direction", None)
        safe = False
        if direction == "LONG":
            if bid is not None and math.isfinite(bid):
                safe = float(bid) > trigger
        elif direction == "SHORT":
            if ask is not None and math.isfinite(ask):
                safe = float(ask) < trigger
        if not safe:
            return False
        state = self.classification()
        if state["open_qty"] <= 1e-12:
            return False
        pending_qty = sum(
            item["leaves_qty"] for item in state["pending_stops"]
            if not item.get("pending_cancel")
        )
        cover = state["executing_qty"] + sum(
            item["leaves_qty"] for item in state["accepted_stops"]
            if not item.get("pending_cancel")
        )
        if pending_qty > 1e-12:
            # X3a (S20): a pending stop counts before a forced retry; the
            # trade tick that submitted it and the next quote must not stack a
            # second stop of our own.
            recent = self._recent_stop_times(now)
            if recent and cover + pending_qty + 1e-9 >= state["open_qty"]:
                return False
        if cover + 1e-9 >= state["open_qty"]:
            self.stop_beyond_rejected = False
            return False
        self.stop_beyond_rejected = False
        self.stop_retry_at_ms = None
        return True

    def _entry_still_working(self) -> bool:
        cid = self.episode_entry_cid
        if not cid:
            return False
        order = self._order(cid)
        if order is None:
            return False
        try:
            if getattr(order, "is_closed", False):
                return False
            return float(getattr(order, "leaves_qty", 0.0) or 0.0) > 1e-12
        except Exception:
            return False

    def _service_stop_retry(
        self, now: float, price: float, source: str,
        bid: Optional[float] = None, ask: Optional[float] = None,
    ) -> None:
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return
        if trade is self.corrective_row:
            # A late-slice row is owned by the corrective close/stop service;
            # never stack an active stop_loss on top of it (S18/S20).
            return
        force_now = False
        if source == "quote":
            force_now = self._maybe_retry_stop_on_safe_quote(now, bid, ask)
        state = self.classification()
        if state["open_qty"] <= 1e-12:
            self.stop_retry_at_ms = None
            return
        if (
            self.stop_queued_trigger is not None
            and (self.stop_retry_at_ms is None or now >= float(self.stop_retry_at_ms) - 1e-9)
        ):
            trigger = float(self.stop_queued_trigger)
            trailing = bool(self.stop_queued_trailing)
            accepted = state["accepted_stops"]
            chosen = self._choose_accepted_stop(accepted) if accepted else None
            if (
                chosen is not None
                and not self._executing(chosen["order"])
                and not state["dispatched_close_covers_open"]
            ):
                need = self._replacement_need_total(state)
                if need <= 1e-12 and self.stop_queued_target is not None:
                    need = float(self.stop_queued_target)
                before = self.stop_replacement
                if need > 1e-12:
                    self._submit_replacement_stop(
                        chosen["order"], need, trigger_price=trigger,
                        target_trigger=trigger, trailing=trailing, now_ms=now,
                    )
                rec = self.stop_replacement
                if isinstance(rec, dict) and rec is not before:
                    self.stop_queued_trigger = None
                    self.stop_queued_trailing = False
                    self.stop_queued_target = None
                else:
                    self.stop_queued_trigger = trigger
                    self.stop_queued_trailing = trailing
                    if self.stop_retry_at_ms is None or float(self.stop_retry_at_ms) <= now:
                        self.stop_retry_at_ms = now + _STOP_RETRY_SPACING_MS
            elif not accepted and not state["pending_stops"]:
                self.stop_queued_trigger = None
                self.stop_queued_trailing = False
            elif self.stop_retry_at_ms is None or float(self.stop_retry_at_ms) <= now:
                self.stop_retry_at_ms = now + _STOP_RETRY_SPACING_MS
            state = self.classification()
        if (
            self.stop_queued_target is not None
            and self.stop_retry_at_ms is not None
            and now >= float(self.stop_retry_at_ms) - 1e-9
        ):
            desired = self.stop_queued_target
            self.stop_queued_target = None
            self.stop_retry_at_ms = None
            self.last_shrink_submit_ms = None
            self._ensure_stop_cover(
                now, resize_to_open=True, resize_basis=desired,
            )
            state = self.classification()
            # A refused shrink replacement leaves the oversized accepted stop
            # in place; keep the queued target so the timer retries it on its
            # exchange-time slot even while that old stop still covers.
            if (
                self.stop_replacement is None
                and not state["pending_stops"]
                and state["accepted_stops"]
            ):
                chosen = self._choose_accepted_stop(state["accepted_stops"])
                if chosen is not None:
                    leaves = float(chosen["leaves_qty"])
                    if leaves > float(desired) + leaves * 0.05 + 1e-9:
                        self.stop_queued_target = desired
                        if self.stop_retry_at_ms is None:
                            self.stop_retry_at_ms = (
                                float(now) + _STOP_RETRY_SPACING_MS
                            )
        stop_cover = state["executing_qty"] + sum(
            item["leaves_qty"] for item in state["accepted_stops"]
            if not item.get("pending_cancel")
        )
        pending_cover = sum(
            item["leaves_qty"] for item in state["pending_stops"]
            if not item.get("pending_cancel")
        )
        if stop_cover + pending_cover + 1e-9 >= state["open_qty"]:
            if (
                self.stop_queued_target is None
                and self.stop_queued_trigger is None
            ):
                self.stop_retry_at_ms = None
            return
        if not force_now and state["uncovered_qty"] <= 1e-9:
            return
        retry_at = self.stop_retry_at_ms
        if not force_now and retry_at is not None and now < float(retry_at) - 1e-9:
            return
        recent = self._recent_stop_times(now)
        if not force_now and recent:
            last = max(recent)
            if now < last + _STOP_RETRY_SPACING_MS - 1e-9:
                self.stop_retry_at_ms = last + _STOP_RETRY_SPACING_MS
                return
        self.stop_retry_at_ms = None
        pending = self.pending_protection
        if isinstance(pending, dict) and pending.get("stage") == "waiting":
            self._submit_stop_for_pending(
                pending, now, ignore_passed=True, ignore_close=force_now,
            )
        elif state["pending_stops"]:
            # X3a (S20): a pending stop already in flight owns the cover; resize
            # its eventual total instead of stacking a second stop.
            if not state["dispatched_close_covers_open"]:
                self._ensure_stop_cover(
                    now, resize_to_open=True, ignore_passed=True,
                    ignore_close=force_now,
                )
        else:
            self._ensure_stop_cover(
                now, resize_to_open=True, ignore_passed=True,
                ignore_close=force_now,
            )
        state_after = self.classification()
        if state_after["uncovered_qty"] > 1e-9:
            last = max(self._recent_stop_times(now) or [now])
            self.stop_retry_at_ms = max(
                float(now) + _STOP_RETRY_SPACING_MS,
                last + _STOP_RETRY_SPACING_MS,
            )

    # ── T27/S6,S24: provisional stop while ownership is unresolved ────────
    def _prov_keep(self, state: Optional[dict[str, Any]]) -> bool:
        if not isinstance(state, dict):
            return False
        if state.get("doubt"):
            return True
        if state.get("resolution") and state.get("phase") == provisional.NONE:
            return False
        return bool(
            state.get("phase") != provisional.NONE or state.get("fill_seen")
        )

    def _prov_store(self, state: Optional[dict[str, Any]]) -> None:
        self._prov_state = state if self._prov_keep(state) else None
        self.provisional_stop = (
            self._prov_state
            if provisional.visible(self._prov_state) else None
        )

    def _prov_execute(
        self, actions: list[dict[str, Any]], now: float,
    ) -> None:
        queue = list(actions)
        while queue:
            action = queue.pop(0)
            kind = action.get("kind")
            if kind == "submit":
                cid = None
                try:
                    cid = self._submit_stop_order(
                        action.get("side"), action.get("quantity"),
                        action.get("trigger"), now_ms=now, provisional=True,
                    )
                except Exception as exc:
                    logger.critical(
                        "[live] provisional stop submit failed: %s: %s",
                        type(exc).__name__, exc,
                    )
                    cid = None
                if cid:
                    self._prov_dispatch(
                        "stop_submitted", queue=queue, cid=_cid(cid),
                        role=action.get("role", "initial"),
                        quantity=action.get("quantity"), now_ms=now,
                    )
                else:
                    self._prov_dispatch(
                        "submit_failed", queue=queue,
                        role=action.get("role", "initial"), now_ms=now,
                        retry_spacing_ms=_STOP_RETRY_SPACING_MS,
                    )
            elif kind == "cancel":
                cid = _cid(action.get("cid"))
                order = self._order(cid) if cid else None
                if cid and order is not None and not _order_is_closed(order):
                    self._cancel_order_cid(cid, is_stop=True, order=order)
                else:
                    self._prov_dispatch(
                        "stop_cancelled", queue=queue, cid=cid,
                        reason="absent", now_ms=now,
                    )
            elif kind == "adopt":
                cid = _cid(action.get("cid"))
                order = self._order(cid) if cid else None
                if cid and order is not None and not _order_is_closed(order):
                    self.stop_ids.add(cid)
                    self.s._bracket_sl_id = cid
                    if self._accepted(order):
                        self.processed_stop_accepts.add(cid)
                    self._reset_stop_retry()
            elif kind == "clear":
                if not self._prov_state or (
                    self._prov_state.get("phase") == provisional.NONE
                    and not self._prov_state.get("doubt")
                ):
                    self._prov_state = None
                    self.provisional_stop = None
                else:
                    self.provisional_stop = None
            elif kind == "recheck":
                rec = getattr(self.s, "_live_mass_status_reconciler", None)
                req = getattr(rec, "request_read", None)
                if callable(req):
                    try:
                        req()
                    except Exception:
                        pass
            elif kind == "log_crossed":
                st = self._prov_state or {}
                logger.critical(
                    "[native] provisional stop %s refused as already crossed "
                    "while order identity is unresolved; retrying with bounded "
                    "backoff, no close/book",
                    action.get("cid") or st.get("cid")
                    or st.get("last_cid"),
                )

    def _prov_dispatch(
        self, event: str, *, queue: Optional[list[dict[str, Any]]] = None,
        **payload: Any,
    ) -> list[dict[str, Any]]:
        state, actions = provisional.reduce(
            self._prov_state or provisional.new_state(), event, **payload,
        )
        self._prov_store(state)
        if queue is not None:
            queue.extend(actions)
        else:
            self._prov_execute(actions, float(payload.get("now_ms") or 0.0))
        return actions

    def provisional_stop_status(self) -> Optional[dict[str, Any]]:
        return provisional.status(self._prov_state)

    def _identity_ambiguous(self) -> bool:
        rec = getattr(self.s, "_live_mass_status_reconciler", None)
        return bool(
            rec is not None
            and getattr(rec, "_ownership_identity_unconfirmed", False)
        )

    def is_provisional_stop_cid(self, cid: Any) -> bool:
        return provisional.is_cid(self._prov_state, cid)

    def _clear_provisional_stop(self) -> None:
        prov = self._prov_state
        if not isinstance(prov, dict):
            self.provisional_stop = None
            return
        ids = {
            _cid(prov.get("cid")),
            _cid(prov.get("pending_cid")),
            _cid(prov.get("last_cid")),
            *(_cid(x) for x in (prov.get("retiring") or [])),
        }
        for text in ids:
            if not text:
                continue
            self.stop_ids.discard(text)
            self.processed_stop_accepts.discard(text)
            self.expected_stop_cancels.discard(text)
            if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                self.s._bracket_sl_id = None
        self._prov_state = None
        self.provisional_stop = None

    def _notify_identity_resolved(
        self, outcome: str = "confirmed", now_ms: Optional[float] = None,
    ) -> None:
        rec = getattr(self.s, "_live_mass_status_reconciler", None)
        clear = getattr(rec, "_clear_identity_state", None)
        if callable(clear):
            try:
                clear(outcome, float(now_ms or self._now_ms(None) or 0.0))
            except Exception:
                pass

    def adopt_provisional_stop(
        self, now_ms: Optional[float] = None, *, notify: bool = False,
    ) -> Optional[str]:
        """Promote the accepted provisional stop to the normal stop."""
        prov = self._prov_state
        if not isinstance(prov, dict):
            return None
        now = self._now_ms(now_ms)
        old_cid = _cid(prov.get("cid")) or _cid(prov.get("last_cid"))
        actions = self._prov_dispatch("proof_ours", now_ms=now)
        cid = None
        for action in actions:
            if action.get("kind") == "adopt":
                cid = _cid(action.get("cid"))
        if cid is None and old_cid:
            order = self._order(old_cid)
            if order is not None and not _order_is_closed(order):
                cid = old_cid
                self.stop_ids.add(cid)
                self.s._bracket_sl_id = cid
                if self._accepted(order):
                    self.processed_stop_accepts.add(cid)
                self._reset_stop_retry()
        if self._prov_state and not self._prov_state.get("doubt") \
                and self._prov_state.get("phase") == provisional.NONE:
            self._prov_state = None
            self.provisional_stop = None
        if notify:
            self._notify_identity_resolved("confirmed", now)
        return cid

    def cancel_provisional_stop(
        self, now_ms: Optional[float] = None, *, reason: str = "",
    ) -> None:
        prov = self._prov_state
        if not isinstance(prov, dict):
            return
        if prov.get("cancelling") and prov.get("phase") == provisional.CLOSING:
            return
        now = self._now_ms(now_ms)
        if str(reason) == "flat":
            self._prov_dispatch("proof_flat", net=0.0, now_ms=now)
        else:
            self._prov_dispatch("proof_hand", now_ms=now)

    def ensure_provisional_stop(
        self, *, direction: str, quantity: float, trigger: float,
        now_ms: Optional[float] = None, entry_cid: Optional[str] = None,
    ) -> Optional[str]:
        """Idempotently keep one reduce-only stop for the whole venue qty."""
        if not self._live():
            return None
        direction = str(direction).upper()
        if direction not in ("LONG", "SHORT"):
            return None
        now = self._now_ms(now_ms)
        if now <= 0:
            return None
        qty = float(quantity)
        trigger_f = float(trigger)
        if not math.isfinite(qty) or qty <= 1e-12:
            return None
        if not math.isfinite(trigger_f) or trigger_f <= 0:
            return None
        net = qty if direction == "LONG" else -qty
        state = self._prov_state
        if isinstance(state, dict) and state.get("resolution"):
            return (
                _cid(state.get("cid")) or _cid(state.get("pending_cid"))
            )
        if not isinstance(state, dict) or not state.get("doubt"):
            self._prov_dispatch(
                "doubt_start", net=net, direction=direction,
                trigger=trigger_f, entry_cid=entry_cid, now_ms=now,
                initial_delay_ms=_PROVISIONAL_SUBMIT_DELAY_MS,
                retry_spacing_ms=_STOP_RETRY_SPACING_MS,
            )
        else:
            event = provisional.classify_venue_event(state, net)
            self._prov_dispatch(
                event, net=net, trigger=trigger_f, now_ms=now,
                retry_spacing_ms=_STOP_RETRY_SPACING_MS,
            )
        st = self._prov_state or {}
        return (
            _cid(st.get("cid")) or _cid(st.get("pending_cid"))
            or _cid(st.get("last_cid"))
        )

    def _service_provisional_stop(self, now: float, price: float = 0.0) -> None:
        state = self._prov_state
        if not isinstance(state, dict):
            return
        if not (
            state.get("doubt") or state.get("phase") != provisional.NONE
            or state.get("fill_seen")
        ):
            return
        self._prov_dispatch(
            "tick", now_ms=self._now_ms(now), price=price,
            retry_spacing_ms=_STOP_RETRY_SPACING_MS,
        )

    def _prov_fill_from_order(
        self, cid: str, filled: float, now: float,
    ) -> bool:
        state = self._prov_state
        if not isinstance(state, dict):
            return False
        return provisional.is_cid(state, cid)

    def _prov_handle_fill(self, cid: Optional[str], fill: dict) -> None:
        state = self._prov_state
        if not isinstance(state, dict) or not cid:
            return
        if not provisional.is_cid(state, cid):
            return
        qty = _f(fill.get("quantity"))
        if qty <= 0.0:
            return
        order = self._order(cid)
        if cid == state.get("cid"):
            ordqty = float(state.get("primary_qty") or 0.0)
            prior = float(state.get("primary_filled") or 0.0)
        elif cid == state.get("pending_cid"):
            ordqty = float(state.get("pending_qty") or 0.0)
            prior = float(state.get("pending_filled") or 0.0)
        else:
            ordqty = 0.0
            prior = 0.0
        if ordqty <= 0.0 and order is not None:
            ordqty = _f(getattr(order, "quantity", 0.0))
        if order is not None:
            filled = _f(getattr(order, "filled_qty", 0.0))
            if filled > 0.0 and ordqty > 0.0:
                whole = bool(_order_is_closed(order) or filled + 1e-9 >= ordqty)
            else:
                whole = bool(
                    _order_is_closed(order)
                    or (ordqty > 0.0 and prior + qty + 1e-9 >= ordqty)
                )
        else:
            whole = bool(ordqty <= 0.0 or prior + qty + 1e-9 >= ordqty)
        now = self._event_ms(fill.get("ts_event"), self._now_ms(None))
        self._prov_dispatch(
            "stop_filled", cid=cid, qty=qty, whole=whole, now_ms=now,
            retry_spacing_ms=_STOP_RETRY_SPACING_MS,
        )

    # ── stop submission / replacement ─────────────────────────────────────
    def _stop_failure(self, now: Optional[float], reason: str) -> bool:
        if not self._live():
            return False
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return False
        state = self.classification()
        if state["dispatched_close_covers_open"]:
            return False
        open_qty = state["open_qty"]
        usable_accepted = sum(
            item["leaves_qty"]
            for item in state["accepted_stops"]
            if not item.get("pending_cancel")
        )
        deficit = max(
            open_qty
            - state.get("close_in_flight_qty", 0.0)
            - state["executing_qty"]
            - usable_accepted,
            0.0,
        )
        if open_qty <= 0.0 or deficit <= 1e-9:
            return False
        now_f = self._now_ms(now)
        event_ms = _f(now)
        count = self.stop_retry_count + 1
        self.stop_retry_count = count
        if count > _MAX_STOP_RETRIES:
            if not self.stop_retry_logged:
                self.stop_retry_logged = True
                logger.warning(
                    "[native][bracket] live intrabar stop still under-covering "
                    "%.6f of %.6f after %d attempts (%s) — closing position at market",
                    deficit, open_qty, count, reason,
                )
            self.pending_protection = None
            self.stop_replacement = None
            self.stop_retry_at_ms = now_f + _STOP_RETRY_SPACING_MS
            sl = getattr(pos, "current_sl", None)
            if sl is not None:
                self.schedule_stop_close(sl, int(now_f * 1_000_000))
            if self._close_due(now_f):
                self._dispatch_scheduled_close(now_f, self._safe_last_price_fallback())
            return True
        self.stop_retry_at_ms = now_f + _STOP_RETRY_SPACING_MS
        if count == 1 and 0.0 < event_ms < now_f:
            # The stop ended when the venue says, not when the report arrived.
            self.stop_retry_at_ms = max(event_ms + _STOP_RETRY_SPACING_MS, now_f)
        if count >= 2:
            self.stop_bypass_used = True
        else:
            self.stop_bypass_used = False
        if not self.stop_retry_logged:
            self.stop_retry_logged = True
            logger.warning(
                "[native][bracket] live intrabar stop missing/under-covering "
                "%.6f of %.6f (%s); retry %d/%d in %.0f ms exchange time, "
                "close at market if unresolved",
                deficit, open_qty, reason, count, _MAX_STOP_RETRIES,
                _STOP_RETRY_SPACING_MS,
            )
        return True

    def note_stop_failure(self, now_ms: Optional[float], reason: str) -> bool:
        return self._stop_failure(now_ms, reason)

    def _submit_stop_order(
        self, side: Any, quantity: Any, trigger_price: Any, *,
        replacement_for: Optional[dict[str, Any]] = None,
        now_ms: Optional[float] = None,
        replacement_trigger_target: Optional[float] = None,
        trailing_replacement: bool = False,
        provisional: bool = False,
    ) -> Optional[str]:
        trade = getattr(self.s, "_native_open_trade", None)
        if trade is not None and trade is self.corrective_row:
            return None
        if self._venue_flat_confirmed:
            return None
        from nautilus_trader.model.enums import OrderSide

        side_name = _side(side)
        if side_name == "BUY":
            order_side = OrderSide.BUY
        elif side_name == "SELL":
            order_side = OrderSide.SELL
        else:
            return None
        qty = self.s._safe_native_quantity(_f(quantity))
        if qty is None:
            return None
        submitted_at = self._now_ms(now_ms)
        state = self.classification()
        first_uncovered = bool(
            not state["close_in_flight"] and self._lasting_uncovered(state)
        )
        essential = first_uncovered or (
            replacement_for is not None and self.stop_retry_count == 0
        )
        if not self._request_allowed(
            submitted_at, first_uncovered=first_uncovered, essential=essential,
            new_order=True,
        ):
            next_at = self._next_request_slot(
                submitted_at, first_uncovered=first_uncovered, essential=essential,
                new_order=True,
            )
            self.stop_retry_at_ms = max(
                float(self.stop_retry_at_ms or 0.0), float(next_at),
            )
            return None
        self._record_request(submitted_at, new_order=True)
        if first_uncovered:
            self.uncovered_attempted = True
        cid = None
        try:
            order_trigger = (
                self._trigger_price(trigger_price)
                if isinstance(trigger_price, (int, float)) else trigger_price
            )
            order = self.s.order_factory.stop_market(
                instrument_id=self.s._instrument_id,
                order_side=order_side,
                quantity=qty,
                trigger_price=order_trigger,
                trigger_type=TriggerType.LAST_PRICE,
                reduce_only=True,
                tags=(
                    ["RTB-LEG:stop_loss", "RTB-LEG:provisional_stop"]
                    if provisional else ["RTB-LEG:stop_loss"]
                ),
            )
            self.s._record_fresh_order_role(order, "exit")
            cid = _cid(order.client_order_id)
            if cid:
                self.stop_ids.add(cid)
                self.expected_stop_cancels.discard(cid)
            if replacement_for is not None and cid:
                old_cid = _cid(getattr(replacement_for, "client_order_id", None))
                new_trigger = self._trigger_float(trigger_price)
                old_trigger = self._trigger_float(
                    getattr(replacement_for, "trigger_price", None)
                )
                target_trigger = (
                    _f(replacement_trigger_target)
                    if replacement_trigger_target is not None else new_trigger
                )
                trigger_changed = bool(
                    new_trigger is not None and old_trigger is not None
                    and abs(new_trigger - old_trigger) > 1e-12
                )
                if bool(trailing_replacement) and trigger_changed:
                    pass
                pending_record = {
                    "client_order_id": cid,
                    "target_quantity": float(qty),
                    "old_order_id": old_cid,
                    "trigger_price": new_trigger,
                    "target_trigger": target_trigger,
                    "trigger_changed": trigger_changed,
                    "trailing": bool(trailing_replacement),
                }
                self.stop_replacement = pending_record
            self.s._record_submitted_client_order_id(order)
            if self.s.submit_order(order) is False:
                raise RuntimeError("STOP_MARKET dispatch refused")
            if replacement_for is None and cid:
                self.s._bracket_sl_id = cid
            self.stop_submit_times.append(submitted_at)
            if len(self.stop_submit_times) > 32:
                self.stop_submit_times = self.stop_submit_times[-32:]
            self.stop_retry_at_ms = submitted_at + _STOP_RETRY_SPACING_MS
            return cid
        except Exception as exc:
            if replacement_for is not None:
                self.stop_replacement = None
            if cid:
                self.stop_ids.discard(cid)
            self._note_venue_error(submitted_at, exc)
            handled = False
            if self._live():
                handled = self._stop_failure(
                    submitted_at,
                    f"stop replacement submit failed ({type(exc).__name__}: {exc})"
                    if replacement_for is not None else
                    f"initial/stop protection submit failed ({type(exc).__name__}: {exc})",
                )
            if not handled:
                if replacement_for is not None:
                    logger.warning(
                        "[native][bracket] stop replacement submit failed (old stop %s stays): %s: %s",
                        getattr(replacement_for, "client_order_id", None),
                        type(exc).__name__, exc,
                    )
                else:
                    logger.debug(
                        "[native][bracket] SL submit failed: %s: %s "
                        "(live intrabar retry handles escalation)",
                        type(exc).__name__, exc,
                    )
            return None

    def _pending_stop_target(self, width: float, *, base_order=None) -> Optional[float]:
        if base_order is not None:
            return float(self.s._remaining_protective_qty(base_order, width))
        return float(width)

    def _recent_stop_times(self, now: float) -> list[float]:
        return [t for t in self.stop_submit_times if 0.0 <= now - t < 1000.0]

    def _shrink_burst_allowed(self, now: float) -> bool:
        recent = self._recent_stop_times(now)
        if len(recent) >= 4 and any(t != now for t in recent):
            return False
        return True

    def _stop_burst_allowed(self, now: float) -> bool:
        recent = self._recent_stop_times(now)
        if len(recent) >= 4 and any(t != now for t in recent):
            return False
        return True

    def _defer_stop_for_burst(self, now: float) -> None:
        trade = getattr(self.s, "_native_open_trade", None) or {}
        open_now = self._open_qty(trade)
        if not isinstance(self.pending_protection, dict) or self.pending_protection.get("stage") != "waiting":
            self.pending_protection = self._make_pending_protection(
                trade, intended_qty=open_now,
            )
        else:
            self.pending_protection["intended_qty"] = open_now
        recent = self._recent_stop_times(now)
        if recent:
            self.stop_retry_at_ms = min(recent) + _STOP_RETRY_SPACING_MS + 250.0

    def _submit_replacement_stop(
        self, base_order: Any, desired_qty: float, *,
        now_ms: Optional[float] = None,
        trigger_price: Optional[float] = None,
        target_trigger: Optional[float] = None,
        trailing: bool = False,
    ) -> bool:
        using_queued_trigger = False
        if trigger_price is None and self.stop_queued_trigger is not None:
            trigger_price = self.stop_queued_trigger
            target_trigger = target_trigger if target_trigger is not None else trigger_price
            trailing = bool(trailing or self.stop_queued_trailing)
            using_queued_trigger = True
        if self._executing(base_order):
            return True
        _now = self._now_ms(now_ms)
        if not self._stop_burst_allowed(_now):
            self._defer_stop_for_burst(_now)
            return True
        side = getattr(base_order, "side", None)
        trigger = (
            trigger_price if trigger_price is not None
            else getattr(base_order, "trigger_price", None)
        )
        if side is None or trigger is None:
            return False
        try:
            base_leaves = float(getattr(base_order, "leaves_qty", 0.0) or 0.0)
        except (TypeError, ValueError):
            base_leaves = 0.0
        cid = self._submit_stop_order(
            side, desired_qty, trigger, replacement_for=base_order, now_ms=_now,
            replacement_trigger_target=(
                target_trigger if target_trigger is not None else trigger_price
            ),
            trailing_replacement=bool(trailing),
        )
        if cid:
            if trailing:
                old_trigger = self._trigger_float(
                    getattr(base_order, "trigger_price", None)
                )
                new_trigger = self._trigger_float(trigger)
                side_name = _side(side)
                better = False
                if old_trigger is not None and new_trigger is not None:
                    if side_name == "SELL":
                        better = new_trigger > old_trigger + 1e-12
                    elif side_name == "BUY":
                        better = new_trigger < old_trigger - 1e-12
                if better:
                    self.s._intrabar_trailing_last_move_ms = _now
            if using_queued_trigger:
                self.stop_queued_trigger = None
                self.stop_queued_trailing = False
            if base_leaves > float(desired_qty) + 1e-9:
                self.last_shrink_submit_ms = _now
            logger.info(
                "[native][bracket] stop replacement %s submitted for %s (old stays until accepted)",
                cid, base_order.client_order_id,
            )
            return True
        return False

    def has_pending_close(self) -> bool:
        return bool(self.close_in_flight or self.queued_close is not None)

    def _replacement_need_total(self, state: dict[str, Any]) -> float:
        open_qty = state["open_qty"]
        close_qty = (
            state["close_in_flight_qty"] if state["close_in_flight"] else 0.0
        )
        need = max(open_qty - close_qty - state["executing_qty"], 0.0)
        if self._entry_still_working():
            need = max(need, self.episode_intended_qty)
        return need

    def request_stop_trigger(
        self, new_trigger: float, *, now_ms: Optional[float] = None,
        trailing: bool = True,
    ) -> bool:
        """Move an accepted STOP_MARKET trigger: submit new first, old stays."""
        if not self._live():
            return False
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None or trade is self.corrective_row:
            return False
        level = _f(new_trigger)
        if level > 0.0:
            quantized = self._trigger_price(level)
            if quantized is not None:
                q = self._trigger_float(quantized)
                if q is not None and q > 0.0:
                    level = q
        if level <= 0.0:
            return False
        state = self.classification()
        if state["open_qty"] <= 1e-12 or state["dispatched_close_covers_open"]:
            return False
        direction = getattr(pos, "direction", None)
        now = self._now_ms(now_ms)
        if isinstance(self.stop_replacement, dict):
            prev = _f(self.stop_replacement.get("target_trigger"), 0.0)
            if prev <= 0.0:
                prev = _f(self.stop_replacement.get("trigger_price"), 0.0)
            better = (
                direction == "LONG" and level > prev + 1e-12
                or direction == "SHORT" and level < prev - 1e-12
            )
            if better:
                self.stop_replacement["target_trigger"] = level
                self.stop_replacement["trigger_changed"] = True
            if trailing:
                self.stop_replacement["trailing"] = True
            need = self._replacement_need_total(state)
            if need > 1e-12:
                self.stop_replacement["target_quantity"] = need
            return True
        accepted = state["accepted_stops"]
        if not accepted:
            return False
        chosen = self._choose_accepted_stop(accepted)
        if chosen is None or self._executing(chosen["order"]):
            return False
        old_trigger = self._trigger_float(
            getattr(chosen["order"], "trigger_price", None)
        )
        if old_trigger is not None:
            if direction == "LONG" and level <= old_trigger + 1e-12:
                return False
            if direction == "SHORT" and level >= old_trigger - 1e-12:
                return False
        if any(not item.get("pending_cancel") for item in state["pending_stops"]):
            return False
        need = self._replacement_need_total(state)
        if need <= 1e-12:
            return False
        if not self._stop_burst_allowed(now):
            self.stop_queued_trigger = level
            self.stop_queued_trailing = bool(trailing)
            self.stop_queued_target = need
            recent = self._recent_stop_times(now)
            gate = (
                min(recent) + _STOP_RETRY_SPACING_MS + 250.0
                if recent else now + _STOP_RETRY_SPACING_MS
            )
            self.stop_retry_at_ms = max(float(self.stop_retry_at_ms or 0.0), gate)
            return True
        before = self.stop_replacement
        self._submit_replacement_stop(
            chosen["order"], need, trigger_price=level,
            target_trigger=level, trailing=bool(trailing), now_ms=now,
        )
        rec = self.stop_replacement
        submitted = (
            isinstance(rec, dict) and rec is not before
            and _cid(rec.get("old_order_id")) == chosen["client_order_id"]
        )
        if submitted:
            return True
        self.stop_queued_trigger = level
        self.stop_queued_trailing = bool(trailing)
        self.stop_queued_target = need
        if self.stop_retry_at_ms is None or float(self.stop_retry_at_ms) <= now:
            self.stop_retry_at_ms = now + _STOP_RETRY_SPACING_MS
        return True

    def request_stop_resize(self, order: Any, total_qty: float) -> None:
        """Called from strategy stop-resize sites; the owner decides."""
        if not self._live():
            return
        if order is None or self._executing(order):
            return
        now = self._now_ms(None)
        self._ensure_stop_cover(now, resize_to_open=True, order=order, requested_total=total_qty)

    def _choose_accepted_stop(self, accepted: list[dict]) -> Optional[dict]:
        if not accepted:
            return None
        primary = _cid(getattr(self.s, "_bracket_sl_id", None))
        usable = [item for item in accepted if not item.get("pending_cancel")]
        pool = usable or accepted
        for item in pool:
            if item["client_order_id"] == primary:
                return item
        return pool[0]

    def ensure_venue_stop_cover(
        self, now_ms: Optional[float] = None, price: Optional[float] = None,
    ) -> bool:
        """S24/T24: a stop on the real side covering the whole venue position.

        Used at shutdown of an intervened episode: the close is submitted after
        this and the stop stays alive until it fills.  An existing accepted stop
        that already covers the whole venue quantity is left untouched.
        """
        if not self._live():
            return False
        now = self._now_ms(now_ms)
        if now <= 0:
            return False
        net = self._venue_net()
        if net is None or abs(net) <= 1e-9:
            return False
        self._cancel_wrong_side_stops(now)
        state = self.classification()
        cover = state["executing_qty"] + sum(
            item["leaves_qty"] for item in state["accepted_stops"]
            if not item.get("pending_cancel")
        )
        if cover + 1e-9 >= abs(net):
            return True
        self.stop_retry_at_ms = None
        self._ensure_stop_cover(
            now, resize_to_open=True, resize_basis=abs(net),
            ignore_passed=True, ignore_close=True,
        )
        state = self.classification()
        total = state["executing_qty"] + sum(
            item["leaves_qty"] for item in state["accepted_stops"]
            if not item.get("pending_cancel")
        ) + sum(
            item["leaves_qty"] for item in state["pending_stops"]
            if not item.get("pending_cancel")
        )
        return total + 1e-9 >= abs(net)

    def _ensure_stop_cover(
        self, now: float, *, resize_to_open: bool = False,
        order: Any = None, requested_total: Optional[float] = None,
        resize_basis: Optional[float] = None,
        keep_intended: bool = False,
        ignore_passed: bool = False,
        ignore_close: bool = False,
    ) -> None:
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return
        if trade is self.corrective_row:
            # Corrective stop/close owns a late-slice row (S18/S20).
            return
        if self._venue_flat_confirmed:
            return
        state = self.classification()
        open_qty = state["open_qty"]
        if open_qty <= 1e-12:
            return
        if (
            self.stop_retry_at_ms is not None
            and now < float(self.stop_retry_at_ms) - 1e-9
            and (
                self.pending_protection is not None
                or self.stop_bypass_used
                or state["uncovered_qty"] <= 1e-9
            )
        ):
            return
        if state["dispatched_close_covers_open"] and not ignore_close:
            if self.keep_stop_while_closing:
                return
            # A working close covers the exposure; cancel only redundant
            # untriggered stops (never an executing stop).
            for item in state["accepted_stops"] + state["pending_stops"]:
                if self._executing(item["order"]):
                    continue
                if not item["pending_cancel"]:
                    self._cancel_stop(item["order"])
            return
        executing = state["executing_stops"]
        executing_qty = state["executing_qty"]
        close_qty = (
            0.0 if ignore_close
            else (state["close_in_flight_qty"] if state["close_in_flight"] else 0.0)
        )
        need_total = max(open_qty - close_qty - executing_qty, 0.0)
        if self._entry_still_working():
            need_total = max(need_total, self.episode_intended_qty)
        if resize_basis is not None:
            need_total = max(
                min(float(resize_basis), open_qty - close_qty - executing_qty), 0.0,
            )
        # Existing replacement pending: update its target / let acceptance sort.
        if self.stop_replacement is not None:
            rep_cid = self.stop_replacement.get("client_order_id")
            rep_order = self._order(rep_cid)
            if rep_order is None or getattr(rep_order, "is_closed", False):
                self.stop_replacement = None
            else:
                self.stop_replacement["target_quantity"] = need_total
                return
        # Pending stop already submitted but not yet accepted: resize its
        # eventual total (the pending resize applies on acceptance/update).
        pending_orders = [item for item in state["pending_stops"]]
        if pending_orders and need_total > 0:
            chosen_p = pending_orders[-1]["order"]
            self._record_pending_stop_total(chosen_p, need_total)
            return
        accepted = state["accepted_stops"]
        if accepted:
            # Only resize an accepted untriggered stop when asked or when it
            # does not cover the needed quantity.
            chosen = self._choose_accepted_stop(accepted)
            if chosen is None:
                return
            leaves = float(chosen["leaves_qty"])
            target = need_total
            if requested_total is not None and order is not None and (
                chosen["client_order_id"] == _cid(getattr(order, "client_order_id", None))
            ):
                target = max(min(float(requested_total), need_total), 0.0)
            if target <= 1e-9:
                if not chosen["pending_cancel"]:
                    self._cancel_stop(chosen["order"])
                return
            # Shrink replacements are only needed when the resting stop is
            # materially larger than the exposure (the venue caps reduce-only,
            # so an oversized stop still covers). Coalescing tiny target-slice
            # reductions avoids order storms; explicit requested shrink totals
            # from the resize path still apply when meaningful.
            shrink_threshold = leaves * 0.05 + 1e-9
            needs_shrink = resize_to_open and leaves > target + shrink_threshold
            explicit_shrink = (
                requested_total is not None and order is not None
                and chosen["client_order_id"] == _cid(getattr(order, "client_order_id", None))
                and leaves > target + 1e-9
            )
            needs_change = (
                leaves < target - 1e-9
                or needs_shrink
                or explicit_shrink
                or (
                    requested_total is not None and order is not None
                    and chosen["client_order_id"] == _cid(getattr(order, "client_order_id", None))
                    and abs(leaves - target) > 1e-9
                )
            )
            if not needs_change:
                return
            # Shrink replacements do not affect coverage (the old accepted stop
            # already covers the open quantity and reduce-only caps it), so
            # coalesce rapid target-slice shrinks to one per second of distinct
            # exchange time. Same-timestamp event batches keep their sequential
            # behavior; growth (under-coverage) is never throttled.
            is_shrink_only = leaves > target + 1e-9
            if is_shrink_only:
                last = self.last_shrink_submit_ms
                if (
                    last is not None
                    and now > last
                    and now - last < _STOP_RETRY_SPACING_MS
                ):
                    return
                if not self._shrink_burst_allowed(now):
                    return
            desired = self._pending_stop_target(target, base_order=chosen["order"])
            if desired is None or desired <= 1e-9:
                if not chosen["pending_cancel"]:
                    self._cancel_stop(chosen["order"])
                return
            if not self._stop_burst_allowed(now):
                self._defer_stop_for_burst(now)
                return
            bypassing_retry = (
                self.stop_retry_at_ms is not None
                and now < float(self.stop_retry_at_ms) - 1e-9
            )
            if self._submit_replacement_stop(
                chosen["order"], desired, now_ms=now,
            ) and bypassing_retry:
                self.stop_bypass_used = True
            return
        # No accepted or pending stop: submit a new one (initial or restore).
        if need_total <= 1e-9:
            return
        if self.stop_retry_at_ms is not None and now < float(self.stop_retry_at_ms) - 1e-9:
            # A retry slot is scheduled; keep pending protection waiting.
            if self.pending_protection is None:
                self.pending_protection = self._make_pending_protection(trade)
            return
        sl = getattr(pos, "current_sl", None)
        if not sl:
            return
        target_total = need_total
        if isinstance(self.pending_protection, dict):
            intended = _f(self.pending_protection.get("intended_qty"))
            if intended > 0 and intended > target_total and self.pending_protection.get("_initial", True):
                target_total = intended
        else:
            self.pending_protection = self._make_pending_protection(
                trade, intended_qty=target_total,
            )
        self._submit_stop_for_pending(
            self.pending_protection, now, target_total=target_total,
            ignore_passed=ignore_passed, ignore_close=ignore_close,
        )

    def _make_pending_protection(self, trade: dict, *, intended_qty: Optional[float] = None) -> dict:
        trade = trade or {}
        qty = intended_qty if intended_qty is not None else (
            trade.get("opening_quantity") or trade.get("entry_quantity")
        )
        return {
            "fill": {
                "price": trade.get("entry_price"),
                "ts_event": trade.get("entry_time"),
                "quantity": trade.get("entry_quantity"),
            },
            "intended_qty": qty,
            "stage": "waiting",
        }

    def _record_pending_stop_total(self, order: Any, total_qty: float) -> None:
        cid = _cid(getattr(order, "client_order_id", None))
        if cid is None:
            return
        qty = self.s._safe_native_quantity(_f(total_qty))
        if qty is None:
            return
        self.s._limit_pending_bracket_totals[cid] = qty

    def _submit_stop_for_pending(
        self, pending: dict, now: float, *, target_total: Optional[float] = None,
        ignore_passed: bool = False, ignore_close: bool = False,
    ) -> None:
        if (
            self.stop_retry_at_ms is not None
            and float(now) < float(self.stop_retry_at_ms) - 1e-9
        ):
            return
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            self.pending_protection = None
            return
        if trade is self.corrective_row:
            self.pending_protection = None
            return
        sl = getattr(pos, "current_sl", None)
        if not sl:
            # Explicit no-stop opt-out: arm targets only.
            self.pending_protection = None
            self._ensure_targets(now, initial=True)
            return
        state = self.classification()
        if state["open_qty"] <= 1e-12:
            self.pending_protection = None
            return
        if not self._stop_burst_allowed(float(now)):
            self._defer_stop_for_burst(float(now))
            return
        close_cover = 0.0 if ignore_close else state["close_in_flight_qty"]
        if target_total is None:
            target_total = max(
                state["open_qty"] - close_cover - state["executing_qty"],
                0.0,
            )
            if not state["executing_stops"] and (ignore_close or not state["close_in_flight"]):
                intended = _f(pending.get("intended_qty"))
                if intended > target_total:
                    target_total = intended
        qty = self.s._safe_native_quantity(float(target_total))
        direction = self._stop_direction() or getattr(pos, "direction", None)
        trigger = self._stop_trigger_for(direction)
        if trigger is None:
            trigger = self._trigger_price(sl)
        if qty is None:
            self.pending_protection = None
            self.schedule_stop_close(trigger if trigger is not None else sl, int(now * 1_000_000))
            if self._close_due(now):
                self._dispatch_scheduled_close(now, self._safe_last_price_fallback())
            return
        if trigger is None:
            return
        # Re-check stop passed from the fill onward before submitting.
        fill = pending.get("fill") or {}
        fill_ts = int(fill.get("ts_event") or 0)
        last_price = getattr(self.s, "_last_trade_price", None)
        last_ts = int(getattr(self.s, "_last_trade_ts_ns", 0) or 0)
        if not ignore_passed and last_price is not None and (
            not fill_ts or not last_ts or last_ts >= fill_ts
        ) and self._stop_passed(direction, trigger, float(last_price)):
            self.pending_protection = None
            self.schedule_stop_close(trigger, last_ts or int(now * 1_000_000))
            if self._close_due(now):
                self._dispatch_scheduled_close(now, float(last_price))
            return
        exit_side = OrderSide.SELL if direction == "LONG" else OrderSide.BUY
        pending["stage"] = "stop_submitted"
        self.pending_protection = pending
        self.stop_retry_at_ms = None
        cid = self._submit_stop_order(exit_side, qty, trigger, now_ms=now)
        if cid is None:
            if self.pending_protection is pending:
                pending["stage"] = "waiting"
                if self.stop_retry_at_ms is None:
                    self._stop_failure(now, "initial/stop protection submit failed")

    def _submit_initial_stop(self, pending: dict, now: float) -> None:
        self._submit_stop_for_pending(pending, now)

    # ── entry fills ───────────────────────────────────────────────────────
    def on_entry_fill(
        self, fill: dict, intended_qty: Optional[float] = None, *,
        partial: bool = False,
    ) -> None:
        if not self._live():
            return
        self._venue_flat_confirmed = False
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            fill = _normalise_fill(fill)
            now = self._event_ms(fill.get("ts_event"), self._now_ms(None))
            if not self._foreign_position_untouched():
                self._protect_untracked_truth(now, _f(fill.get("price")))
            return
        fill = _normalise_fill(fill)
        fill_ts = int(fill.get("ts_event") or 0)
        # A fill reported by reconciliation can carry an older exchange
        # timestamp than the live stream already processed. Schedule from the
        # latest live event time, never from the stale fill time (which would
        # make the retry gate due immediately and stack a second stop).
        current_now = self._now_ms(None)
        fill_now = fill_ts / 1_000_000.0 if fill_ts > 0 else 0.0
        now = max(current_now, fill_now) if current_now > 0 else fill_now
        entry_cid = _cid(trade.get("entry_client_order_id"))
        if entry_cid and self.episode_entry_cid != entry_cid:
            # A new position episode starts with this entry order; keep any
            # pending corrective state of an older entry separate.
            self.reset()
            self.episode_entry_cid = entry_cid
        elif entry_cid and not self.episode_entry_cid:
            self.episode_entry_cid = entry_cid
        adopted_cid = None
        prov_entry = self._prov_state
        if (
            isinstance(prov_entry, dict)
            and not prov_entry.get("cancelling")
            and (
                prov_entry.get("doubt")
                or prov_entry.get("phase") != provisional.NONE
            )
        ):
            actions = self._prov_dispatch("proof_ours", now_ms=now)
            for action in actions:
                if action.get("kind") == "adopt":
                    adopted_cid = _cid(action.get("cid"))
            self._notify_identity_resolved("confirmed", now)
        if intended_qty is not None and _f(intended_qty) > 0:
            self.episode_intended_qty = _f(intended_qty)
        sl = getattr(pos, "current_sl", None)
        direction = getattr(pos, "direction", None)
        open_qty = self._open_qty(trade)
        if open_qty <= 1e-12:
            return
        if self.episode_intended_qty <= 0:
            self.episode_intended_qty = open_qty
        fill_price = _f(fill.get("price"), self._safe_last_price_fallback())
        last_price = getattr(self.s, "_last_trade_price", None)
        last_ts = int(getattr(self.s, "_last_trade_ts_ns", 0) or 0)
        passed = False
        if sl:
            # A slice reported late is older than the market already seen: its
            # price says nothing about a stop that the trailing has moved since.
            fill_is_newest = not fill_ts or not last_ts or fill_ts >= last_ts
            if (
                fill_is_newest
                and fill_price > 0
                and self._stop_passed(direction, sl, fill_price)
            ):
                passed = True
            elif last_price is not None and (
                not fill_ts or last_ts >= fill_ts
            ) and self._stop_passed(direction, sl, float(last_price)):
                passed = True
        if passed and sl:
            self.pending_protection = None
            self.schedule_stop_close(sl, fill_ts or last_ts or int(now * 1_000_000))
            if self._close_due(now):
                self._dispatch_scheduled_close(now, fill_price or self._safe_last_price_fallback())
            return
        if not sl:
            self._ensure_targets(now, initial=not partial)
            return
        state = self.classification()
        has_stop_activity = bool(
            state["accepted_stops"] or state["pending_stops"] or state["executing_stops"]
        )
        if adopted_cid and has_stop_activity:
            self.pending_protection = None
            self._ensure_stop_cover(now, resize_to_open=True, keep_intended=True)
            state_after = self.classification()
            if not sl or state_after["accepted_stops"] or state_after["executing_stops"]:
                self._ensure_targets(now, grow=True)
            return
        pending = self.pending_protection
        fill_record = {
            "price": fill_price,
            "ts_event": fill_ts,
            "quantity": fill.get("quantity"),
        }
        desired_intent = max(open_qty, self.episode_intended_qty)
        if isinstance(pending, dict):
            pending["intended_qty"] = desired_intent
            pending["fill"] = fill_record
            pending["_initial"] = False
            self.pending_protection = pending
            if pending.get("stage") == "stop_submitted" and state["pending_stops"]:
                self._record_pending_stop_total(state["pending_stops"][-1]["order"], desired_intent)
            elif not has_stop_activity:
                self._submit_stop_for_pending(pending, now)
            else:
                self._ensure_stop_cover(
                    now, resize_to_open=True, keep_intended=True,
                )
        elif partial and has_stop_activity:
            # Later entry slice with an accepted/pending stop: resize existing
            # stop and targets, never create a stray "missing stop" intent.
            self.pending_protection = None
            if state["pending_stops"]:
                self._record_pending_stop_total(state["pending_stops"][-1]["order"], desired_intent)
            else:
                self._ensure_stop_cover(
                    now, resize_to_open=True, keep_intended=True,
                )
        else:
            initial_intended = (
                intended_qty if (intended_qty is not None and intended_qty > 0)
                else max(open_qty, self.episode_intended_qty)
            )
            pending = {
                "fill": fill_record,
                "intended_qty": initial_intended,
                "stage": "waiting",
                "_initial": True,
            }
            self.pending_protection = pending
            self._submit_stop_for_pending(pending, now)
        state_after = self.classification()
        if (
            not sl
            or state_after["accepted_stops"]
            or state_after["executing_stops"]
        ):
            self._ensure_targets(now, grow=True)

    def handle_entry_partial_fill(self, fill: dict) -> None:
        self.on_entry_fill(fill, None, partial=True)

    # ── stop acceptance / terminal events ─────────────────────────────────
    def on_stop_accepted(
        self, cid: Any, now_ms: Optional[float] = None,
    ) -> bool:
        self.note_order_event()
        text = _cid(cid)
        if not text or not self._live():
            return False
        if text in self.processed_stop_accepts:
            return True
        prov = self._prov_state
        if isinstance(prov, dict) and text in {
            _cid(prov.get("cid")), _cid(prov.get("pending_cid")),
        }:
            if prov.get("cancelling") or prov.get("phase") == provisional.CLOSING:
                order_c = self._order(text)
                if order_c is not None and not _order_is_closed(order_c):
                    self._prov_dispatch(
                        "stop_accepted", cid=text,
                        now_ms=self._now_ms(now_ms),
                        retry_spacing_ms=_STOP_RETRY_SPACING_MS,
                    )
                return True
            self.processed_stop_accepts.add(text)
            self._note_venue_ok()
            self._prov_dispatch(
                "stop_accepted", cid=text, now_ms=self._now_ms(now_ms),
                retry_spacing_ms=_STOP_RETRY_SPACING_MS,
            )
            return True
        if text not in self.stop_ids and text != _cid(getattr(self.s, "_bracket_sl_id", None)):
            rep = self.stop_replacement
            if not (
                isinstance(rep, dict)
                and text == _cid(rep.get("client_order_id"))
            ):
                return False
        now = self._now_ms(now_ms)
        order = self._order(text)
        if order is not None and _order_is_closed(order):
            self.stop_ids.discard(text)
            if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                self.s._bracket_sl_id = None
            self.processed_stop_accepts.add(text)
            return True
        self._note_venue_ok()
        # Replacement acceptance?
        rep = self.stop_replacement
        if isinstance(rep, dict) and text == _cid(rep.get("client_order_id")):
            self.stop_replacement = None
            self.stop_ids.add(text)
            self.s._bracket_sl_id = _cid(getattr(order, "client_order_id", None)) or text
            self.processed_stop_accepts.add(text)
            self._on_replacement_accepted(text, order, rep, now)
            self._cancel_extra_stops()
            return True
        # Initial / restored stop acceptance.
        pending = self.pending_protection
        if isinstance(pending, dict) and pending.get("stage") == "stop_submitted":
            self.pending_protection = None
        state = self.classification()
        if (
            getattr(self.s, "_current_position", None) is None
            or getattr(self.s, "_native_open_trade", None) is None
            or state["open_qty"] <= 1e-12
        ):
            if order is not None and not _order_is_closed(order):
                self._cancel_stop(order)
            self.processed_stop_accepts.add(text)
            self.stop_ids.discard(text)
            return True
        if state["dispatched_close_covers_open"]:
            # A working close already covers the position; cancel the redundant
            # untriggered stop rather than arming a second exit. A merely
            # scheduled close waiting for its retry slot does not cancel a stop.
            if order is not None and not _order_is_closed(order):
                self._cancel_stop(order)
            if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                self.s._bracket_sl_id = None
            self.processed_stop_accepts.add(text)
            return True
        self._reset_stop_retry()
        if order is not None and text != _cid(getattr(self.s, "_bracket_sl_id", None)):
            self.s._bracket_sl_id = text
        self._extend_close_retry_when_covered()
        pending_total = self.s._limit_pending_bracket_totals.pop(
            text, None
        )
        if pending_total is not None and order is not None:
            try:
                target = _f(pending_total)
                if abs(target - _f(getattr(order, "quantity", 0.0))) > 1e-9:
                    self._ensure_stop_cover(now, resize_to_open=True, resize_basis=target)
            except Exception:
                pass
        # First accepted stop arms the one target set for this position.
        self.processed_stop_accepts.add(text)
        self._cancel_extra_stops()
        self._ensure_targets(now, initial=True)
        return True

    def _stop_covers_open(self, state: Optional[dict[str, Any]] = None) -> bool:
        state = state if state is not None else self.classification()
        open_qty = state["open_qty"]
        if open_qty <= 1e-12:
            return False
        cover = state["executing_qty"] + sum(
            item["leaves_qty"] for item in state["accepted_stops"]
            if not item.get("pending_cancel")
        )
        need = max(open_qty - state["close_in_flight_qty"], 0.0)
        return cover + 1e-9 >= need

    def _extend_close_retry_when_covered(self) -> None:
        if self.close_retry_at_ms is None or self.close_retry_count <= 0:
            return
        if self.close_in_flight or self.close_rejection_base_ms is None:
            return
        if not self._stop_covers_open():
            return
        spacing = self._close_spacing(self.close_retry_count)
        target = float(self.close_rejection_base_ms) + spacing
        if target > float(self.close_retry_at_ms) + 1e-9:
            self.close_retry_at_ms = target
            self.close_next_allowed_ms = max(
                float(self.close_next_allowed_ms or 0.0), target,
            )

    def _on_replacement_accepted(
        self, text: str, new_order: Any, rep: dict, now: float,
    ) -> None:
        # An accepted replacement is a fresh cover: a later partial exit may
        # resize it immediately instead of inheriting the old shrink throttle.
        self.last_shrink_submit_ms = None
        self._extend_close_retry_when_covered()
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        state = self.classification()
        if (
            pos is None or trade is None
            or state["dispatched_close_covers_open"]
            or state["open_qty"] <= 1e-12
        ):
            if new_order is not None and not getattr(new_order, "is_closed", False):
                self._cancel_stop(new_order)
            self.stop_ids.discard(text)
            return
        direction = getattr(pos, "direction", None)
        actual_trigger = self._trigger_float(
            getattr(new_order, "trigger_price", None)
        )
        old_order = self._order(rep.get("old_order_id"))
        old_trigger = (
            self._trigger_float(getattr(old_order, "trigger_price", None))
            if old_order is not None else None
        )
        trigger_improved = bool(
            actual_trigger is not None and old_trigger is not None and (
                (direction == "LONG" and actual_trigger > old_trigger + 1e-9)
                or (direction == "SHORT" and actual_trigger < old_trigger - 1e-9)
            )
        )
        if rep.get("trailing") and trigger_improved:
            try:
                self.s._bracket_sl_trailing_raised = True
                self.s._bracket_sl_venue_stale = False
            except Exception:
                pass
        target_trigger = _f(rep.get("target_trigger"), 0.0)
        if target_trigger > 0.0:
            target_trigger = self._trigger_float(
                self._trigger_price(target_trigger)
            ) or target_trigger
        follow_trigger = None
        if (
            target_trigger > 0.0 and actual_trigger is not None
            and abs(target_trigger - actual_trigger) > 1e-9
            and (
                (direction == "LONG" and target_trigger > actual_trigger + 1e-9)
                or (direction == "SHORT" and target_trigger < actual_trigger - 1e-9)
            )
        ):
            follow_trigger = target_trigger
        desired = _f(rep.get("target_quantity"), 0.0)
        new_qty = _f(getattr(new_order, "leaves_qty", getattr(new_order, "quantity", 0.0)))
        executing_other = sum(
            item["leaves_qty"] for item in state["executing_stops"]
            if item["client_order_id"] != text
        )
        need_without_new = max(
            state["open_qty"] - state["close_in_flight_qty"] - executing_other, 0.0,
        )
        if need_without_new <= 1e-9:
            if new_order is not None and not getattr(new_order, "is_closed", False):
                self._cancel_stop(new_order)
            self.stop_ids.discard(text)
            exec_ids = [
                item["client_order_id"] for item in state["executing_stops"]
                if item["client_order_id"] != text
            ]
            if exec_ids:
                self.s._bracket_sl_id = exec_ids[-1]
            self._reset_stop_retry()
            return
        others = [oid for oid in list(self.stop_ids) if oid != text]
        if not self._entry_still_working():
            # The recorded target can be stale: later fills arrive while the
            # retry gate returns before updating it.
            desired = need_without_new
        if new_qty + 1e-9 >= need_without_new and (
            desired <= 0 or new_qty + 1e-9 >= desired
        ):
            self._reset_stop_retry()
            # Cancel older non-executing stops only after the new stop covers.
            for oid in others:
                order = self._order(oid)
                if order is None or getattr(order, "is_closed", False):
                    self.stop_ids.discard(oid)
                    continue
                if self._executing(order) or self._unproven(oid, order):
                    continue
                if not getattr(order, "is_pending_cancel", False):
                    self._cancel_stop(order)
            desired_changed = desired > 1e-9 and abs(desired - new_qty) > 1e-9
            follow_qty = need_without_new if need_without_new > 1e-9 else new_qty
            if (
                desired_changed
                and desired < new_qty - 1e-9
                and (new_qty - desired) > new_qty * 0.05 + 1e-9
                and self._shrink_burst_allowed(now)
            ):
                self.stop_queued_target = desired
                # Schedule a shrink replacement after this acceptance.
                self._submit_replacement_stop(
                    new_order, desired, now_ms=now,
                    trigger_price=follow_trigger,
                    target_trigger=follow_trigger,
                    trailing=bool(follow_trigger is not None or rep.get("trailing")),
                )
                self.stop_queued_target = None
            elif desired_changed and desired > new_qty + 1e-9:
                self._submit_replacement_stop(
                    new_order, desired, now_ms=now,
                    trigger_price=follow_trigger,
                    target_trigger=follow_trigger,
                    trailing=bool(follow_trigger is not None or rep.get("trailing")),
                )
            elif follow_trigger is not None:
                self._submit_replacement_stop(
                    new_order, follow_qty, now_ms=now,
                    trigger_price=follow_trigger,
                    target_trigger=follow_trigger, trailing=True,
                )
            return
        # Growth raced acceptance: keep older stops until the next replacement
        # covers the full needed quantity.
        if desired > 0 and need_without_new + 1e-9 < new_qty:
            if follow_trigger is not None:
                self._submit_replacement_stop(
                    new_order, need_without_new, now_ms=now,
                    trigger_price=follow_trigger,
                    target_trigger=follow_trigger, trailing=True,
                )
            return
        if need_without_new > new_qty + 1e-9:
            self._submit_replacement_stop(
                new_order, need_without_new, now_ms=now,
                trigger_price=follow_trigger,
                target_trigger=follow_trigger,
                trailing=bool(follow_trigger is not None or rep.get("trailing")),
            )

    def _remember_terminal(self, cid: str) -> None:
        self.handled_terminal_ids.add(cid)
        if len(self.handled_terminal_ids) > 2048:
            # bounded memory; old terminal reports are long settled
            self.handled_terminal_ids = set(list(self.handled_terminal_ids)[-1024:])
            self.handled_terminal_ids.add(cid)

    def on_stop_terminal(
        self, cid: Any, kind: str, ts_event: Any = None, reason: Any = None,
    ) -> bool:
        self.note_order_event()
        text = _cid(cid)
        if not text or not self._live():
            return False
        now = self._event_ms(ts_event, self._now_ms(None))
        reason_text = str(reason or "")
        lower_reason = reason_text.lower()
        is_2021 = (
            kind in ("rejected", "denied")
            and (
                "-2021" in reason_text
                or "would immediately trigger" in lower_reason
                or "was in the market" in lower_reason
                or "immediately trigger" in lower_reason
            )
        )
        order = self._order(text)
        prov_term = self._prov_state
        prov_ids: set[str] = set()
        if isinstance(prov_term, dict):
            prov_ids = {
                _cid(prov_term.get("cid")),
                _cid(prov_term.get("pending_cid")),
                *(_cid(x) for x in (prov_term.get("retiring") or [])),
            }
            if prov_term.get("phase") == provisional.FILLED:
                prov_ids.add(_cid(prov_term.get("last_cid")))
            prov_ids.discard(None)
        if isinstance(prov_term, dict) and text in prov_ids:
            cancelling = bool(
                prov_term.get("cancelling")
                or prov_term.get("phase") == provisional.CLOSING
            )
            self._remember_terminal(text)
            if kind in ("rejected", "denied", "refused") and not cancelling:
                self._note_venue_error(now, reason)
                self._clear_cancel_tracking(text, terminal=True)
                self.stop_ids.discard(text)
                self.processed_stop_accepts.discard(text)
                if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                    self.s._bracket_sl_id = None
                self._prov_dispatch(
                    "stop_refused", cid=text, reason=reason,
                    crossed=is_2021, now_ms=now,
                    retry_spacing_ms=_STOP_RETRY_SPACING_MS,
                )
            else:
                self._clear_cancel_tracking(text, terminal=True)
                self.stop_ids.discard(text)
                self.processed_stop_accepts.discard(text)
                if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                    self.s._bracket_sl_id = None
                filled = _f(getattr(order, "filled_qty", 0.0)) if order is not None else 0.0
                if filled > 1e-12 and not prov_term.get("fill_seen"):
                    fill = self._prov_fill_from_order(text, filled, now)
                    if fill:
                        self._prov_dispatch(
                            "stop_filled", cid=text, qty=filled,
                            whole=True, now_ms=now,
                            retry_spacing_ms=_STOP_RETRY_SPACING_MS,
                        )
                        return True
                self._prov_dispatch(
                    "stop_cancelled", cid=text, reason=reason, now_ms=now,
                    retry_spacing_ms=_STOP_RETRY_SPACING_MS,
                )
            return True
        # Our own cancel confirmation is never a lost stop.
        if text in self.corrective_stop_ids:
            self._remember_terminal(text)
            self._note_venue_error(now, reason)
            self._clear_cancel_tracking(text, terminal=True)
            order = self._order(text)
            if order is None or _order_is_closed(order):
                self.corrective_stop_ids.discard(text)
            if is_2021:
                self.corrective_stop_beyond = True
                self.corrective_stop_retry_at_ms = None
            else:
                self.corrective_stop_retry_at_ms = float(now) + _STOP_RETRY_SPACING_MS
            return True
        if text in self.expected_stop_cancels:
            self.expected_stop_cancels.discard(text)
            self._clear_cancel_tracking(text, terminal=True)
            self.stop_ids.discard(text)
            self.processed_stop_accepts.discard(text)
            if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                self.s._bracket_sl_id = None
                remaining = [
                    oid for oid in sorted(self.stop_ids)
                    if (lambda o: o is not None and not _order_is_closed(o))(self._order(oid))
                ]
                if remaining:
                    self.s._bracket_sl_id = remaining[-1]
            self._remember_terminal(text)
            return True
        if text in self.handled_terminal_ids:
            self.stop_ids.discard(text)
            if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                self.s._bracket_sl_id = None
            return True
        if text in self.doubted_ids and text in self.stop_ids:
            self.stop_ids.discard(text)
            state = self.classification()
            cover = (
                state["close_in_flight_qty"] + state["executing_qty"]
                + sum(
                    i["leaves_qty"]
                    for i in state["accepted_stops"] + state["pending_stops"]
                    if not i["pending_cancel"]
                )
            )
            if state["open_qty"] <= 1e-12 or cover + 1e-9 >= state["open_qty"]:
                self._remember_terminal(text)
                self._clear_cancel_tracking(text, terminal=True)
                self.processed_stop_accepts.discard(text)
                return True
            self.stop_ids.add(text)
        rep = self.stop_replacement
        rep_match = isinstance(rep, dict) and text == _cid(rep.get("client_order_id"))
        primary = _cid(getattr(self.s, "_bracket_sl_id", None))
        tracked = text in self.stop_ids or primary == text or rep_match
        if not tracked:
            tags = getattr(order, "tags", None) or () if order is not None else ()
            if order is not None and (
                "RTB-LEG:stop_loss" in tags
                or _order_type(getattr(order, "order_type", None)) == "STOP_MARKET"
            ):
                self._remember_terminal(text)
                return True
            return False
        self._remember_terminal(text)
        self._note_venue_error(now, reason)
        self._clear_cancel_tracking(text, terminal=True)
        self.stop_ids.discard(text)
        self.processed_stop_accepts.discard(text)
        if primary == text:
            self.s._bracket_sl_id = None
        # Replacement rejection / terminal.
        if rep_match:
            self.stop_replacement = None
            trailing_rep = bool(rep.get("trailing") or rep.get("trigger_changed"))
            target_trigger = _f(rep.get("target_trigger"), 0.0)
            if target_trigger <= 0.0:
                target_trigger = _f(rep.get("trigger_price"), 0.0)
            if is_2021:
                self.stop_beyond_rejected = True
                pos = getattr(self.s, "_current_position", None)
                sl = getattr(pos, "current_sl", None)
                if trailing_rep and sl is not None:
                    # A crossed trailing level closes as trailing_stop; the old
                    # accepted stop stays alive until that close is accepted.
                    self.schedule_stop_close(
                        sl, int(now * 1_000_000),
                        reason="trailing_stop", keep_stop=True,
                    )
                    if self._close_due(now):
                        self._dispatch_scheduled_close(
                            now, self._safe_last_price_fallback(),
                        )
                    return True
                if sl is not None:
                    self._queue_stop_retry_after_2021(
                        now, trade=getattr(self.s, "_native_open_trade", None),
                    )
                    self._schedule_and_try_close(sl, now)
                return True
            desired = _f(rep.get("target_quantity"), 0.0)
            if trailing_rep and target_trigger > 0.0:
                self.stop_queued_trigger = target_trigger
                self.stop_queued_trailing = bool(rep.get("trailing"))
            if desired > 1e-9 or (trailing_rep and target_trigger > 0.0):
                # A rejected replacement leaves the accepted stop in place
                # (coverage never gaps); retry with its exchange-time backoff.
                if desired > 1e-9:
                    self.stop_queued_target = desired
                self.stop_retry_at_ms = float(now) + _STOP_RETRY_SPACING_MS
                self.last_shrink_submit_ms = None
            else:
                self._stop_failure(now, f"stop replacement {text} {kind}")
            return True
        # An older stop died while a replacement is still in flight: that
        # replacement owns the cover; never stack another stop on top of it.
        if isinstance(rep, dict):
            rep_order = self._order(_cid(rep.get("client_order_id")))
            if rep_order is not None and not _order_is_closed(rep_order):
                return True
            self.stop_replacement = None
        if is_2021:
            self.stop_beyond_rejected = True
            pos = getattr(self.s, "_current_position", None)
            sl = getattr(pos, "current_sl", None)
            if sl is not None:
                self.pending_protection = None
                self._queue_stop_retry_after_2021(
                    now, trade=getattr(self.s, "_native_open_trade", None),
                )
                self._schedule_and_try_close(sl, now)
            return True
        pending = self.pending_protection
        if isinstance(pending, dict):
            pending = dict(pending)
            pending["fill"] = dict(pending.get("fill") or {})
            pending["stage"] = "waiting"
        else:
            trade = getattr(self.s, "_native_open_trade", None) or {}
            open_now = self._open_qty(trade)
            pending = self._make_pending_protection(
                {
                    "entry_price": trade.get("entry_price"),
                    "entry_time": trade.get("entry_time"),
                    "entry_quantity": trade.get("entry_quantity") or trade.get("opening_quantity"),
                    "opening_quantity": trade.get("opening_quantity"),
                },
                intended_qty=open_now,
            )
        self.pending_protection = pending
        self._stop_failure(now, f"stop {text} {kind}" + (f": {reason}" if reason else ""))
        return True

    def _queue_stop_retry_after_2021(self, now: float, trade: Optional[dict] = None) -> None:
        if not isinstance(self.pending_protection, dict):
            self.pending_protection = self._make_pending_protection(
                trade or {}, intended_qty=max(
                    self._open_qty(trade), self.episode_intended_qty,
                ),
            )
        else:
            self.pending_protection = dict(self.pending_protection)
            self.pending_protection["stage"] = "waiting"
        self.stop_retry_at_ms = float(now) + _STOP_RETRY_SPACING_MS

    def _schedule_and_try_close(self, stop: Any, now: float) -> None:
        self.schedule_stop_close(stop, int(now * 1_000_000))
        if self._close_due(now):
            self._dispatch_scheduled_close(now, self._safe_last_price_fallback())

    def on_position_changed_event(self, position: Any = None) -> None:
        if not self._live():
            return
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        net = self._venue_net()
        if net is not None and abs(net) > 1e-9 and not self._truth_tracks_position(pos, trade, net):
            now = self._event_ms(
                position.get("ts_event") if isinstance(position, dict) else None,
                self._now_ms(None),
            )
            if self._protect_untracked_truth(now, self._safe_last_price_fallback()):
                return
        if pos is None or trade is None:
            return
        state = self.classification()
        if state["open_qty"] <= 1e-12:
            return
        now = self._event_ms(
            (position or {}).get("ts_event") if isinstance(position, dict) else None,
            self._now_ms(None),
        )
        if not state["dispatched_close_covers_open"] and not state["stop_close_scheduled"]:
            self._ensure_targets(now, grow=True, resize_down=True)
            self._ensure_stop_cover(now, resize_to_open=True)

    # ── order/position event entry points ─────────────────────────────────
    def _is_protection_target_cid(self, text: Optional[str]) -> bool:
        if not text:
            return False
        for attr in ("_bracket_tp1_id", "_bracket_tp2_id"):
            if _cid(getattr(self.s, attr, None)) == text:
                return True
        order = self._order(text)
        if order is not None and any(
            "RTB-LEG:take_profit" in str(tag)
            for tag in (getattr(order, "tags", None) or ())
        ):
            return True
        return False

    def _is_entry_cid(self, text: Optional[str]) -> bool:
        if not text:
            return False
        pending = getattr(self.s, "_pending_native_entry", None)
        if isinstance(pending, dict) and _cid(pending.get("client_order_id")) == text:
            return True
        order = self._order(text)
        if order is not None and any(
            str(tag) == "RTB-LEG:entry"
            for tag in (getattr(order, "tags", None) or ())
        ):
            return True
        return False

    def on_order_accepted_event(self, cid: Any, event: Any = None) -> bool:
        self.note_order_event()
        text = _cid(cid)
        if not text or not self._live():
            return False
        if text in self.handled_terminal_ids:
            return True
        if text in self.corrective_stop_ids:
            order_ev = self._order(text)
            if order_ev is not None and _order_is_closed(order_ev):
                self.corrective_stop_ids.discard(text)
                return True
            self.reconciled_missing_ids.discard(text)
            self.processed_stop_accepts.add(text)
            self._note_venue_ok()
            return True
        order_ev = self._order(text)
        if order_ev is not None and not _order_is_closed(order_ev):
            self.reconciled_missing_ids.discard(text)
            self.handled_terminal_ids.discard(text)
            rec = self.cancel_attempts.get(text)
            if rec is not None and rec.get("done"):
                self.cancel_attempts.pop(text, None)
        tags = getattr(order_ev, "tags", None) or () if order_ev is not None else ()
        is_stop_tag = "RTB-LEG:stop_loss" in tags or _order_type(
            getattr(order_ev, "order_type", None)
        ) == "STOP_MARKET"
        pos_now = getattr(self.s, "_current_position", None)
        open_now = self._open_qty(getattr(self.s, "_native_open_trade", None))
        if (
            text in self.pending_cancels
            and order_ev is not None
            and not _order_is_closed(order_ev)
        ):
            pending_rec = self.pending_cancels.pop(text, None)
            force_cancel = bool(
                pending_rec is not None and pending_rec.get("young_overtake")
            )
            if force_cancel:
                rec = self.cancel_attempts.get(text)
                if rec is not None:
                    rec["awaiting"] = False
                    rec["done"] = False
                    rec["next_ms"] = max(
                        float(self._now_ms(None)),
                        float(rec.get("last_ms") or 0.0),
                    )
            self._cancel_order_cid(
                text, is_stop=is_stop_tag, order=order_ev, force=force_cancel,
            )
            return True
        if text in self.processed_stop_accepts:
            return True
        prov_acc = self._prov_state
        if isinstance(prov_acc, dict) and text in {
            _cid(prov_acc.get("cid")), _cid(prov_acc.get("pending_cid")),
        }:
            if prov_acc.get("cancelling") or prov_acc.get("phase") == provisional.CLOSING:
                if order_ev is not None and not _order_is_closed(order_ev):
                    self._prov_dispatch(
                        "stop_accepted", cid=text,
                        now_ms=self._now_ms(None),
                        retry_spacing_ms=_STOP_RETRY_SPACING_MS,
                    )
                return True
            self.processed_stop_accepts.add(text)
            self._note_venue_ok()
            self._prov_dispatch(
                "stop_accepted", cid=text, now_ms=self._now_ms(None),
                retry_spacing_ms=_STOP_RETRY_SPACING_MS,
            )
            return True
        if is_stop_tag and (pos_now is None or open_now <= 1e-12):
            if order_ev is not None and not _order_is_closed(order_ev):
                self._cancel_order_cid(
                    text, is_stop=True, order=order_ev, force=True,
                )
            self.stop_ids.discard(text)
            if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                self.s._bracket_sl_id = None
            self.processed_stop_accepts.add(text)
            return True
        if (
            text in self.stop_ids
            or text == _cid(getattr(self.s, "_bracket_sl_id", None))
            or (
                isinstance(self.stop_replacement, dict)
                and text == _cid(self.stop_replacement.get("client_order_id"))
            )
        ):
            return self.on_stop_accepted(cid)
        if is_stop_tag:
            # Late acceptance of a stop already treated as gone/untracked:
            # reconcile by cancelling this live order instead of leaving it.
            if order_ev is not None and not _order_is_closed(order_ev):
                self._cancel_order_cid(
                    text, is_stop=True, order=order_ev, force=True,
                )
            else:
                self._remember_terminal(text)
            return True
        if text in self.corrective_close_ids or any(
            str(tag) == "RTB-LEG:reconcile_stale_fill" for tag in tags
        ):
            if order_ev is not None and not _order_is_closed(order_ev):
                self.corrective_close_ids.add(text)
            else:
                self.corrective_close_ids.discard(text)
            return True
        # Close order accepted: keep tracking the live close id.
        if text in self.active_close_ids:
            if pos_now is None or open_now <= 1e-12:
                if order_ev is not None and not _order_is_closed(order_ev):
                    self._cancel_order_cid(text, is_stop=False, order=order_ev)
                self.active_close_ids.discard(text)
            return True
        pending = getattr(self.s, "_pending_native_exit", None)
        if isinstance(pending, dict) and pending.get("source") != "bracket_fill":
            order = order_ev
            otype = _order_type(getattr(order, "order_type", None)) if order is not None else ""
            if order is not None and otype == "MARKET" and getattr(order, "is_reduce_only", False):
                if pos_now is None or open_now <= 1e-12:
                    if not _order_is_closed(order):
                        self._cancel_order_cid(text, is_stop=False, order=order)
                    return True
                self.active_close_ids.add(text)
                return True
        if self._is_protection_target_cid(text):
            order = order_ev
            for _leg in (1, 2):
                if f"RTB-LEG:take_profit_{_leg}" in tags:
                    self.target_intended_leaves.pop(_leg, None)
            if pos_now is None or open_now <= 1e-12:
                if order is not None and not _order_is_closed(order):
                    self._cancel_target(order)
                for attr in ("_bracket_tp1_id", "_bracket_tp2_id"):
                    if _cid(getattr(self.s, attr, None)) == text:
                        setattr(self.s, attr, None)
                return True
            if order is not None and not _order_is_closed(order):
                for leg in (1, 2):
                    if f"RTB-LEG:take_profit_{leg}" in tags:
                        attr = f"_bracket_tp{leg}_id"
                        already = _cid(getattr(self.s, attr, None)) == text
                        pending_total = self.s._limit_pending_bracket_totals.pop(
                            text, None,
                        )
                        if not already:
                            setattr(self.s, attr, text)
                        if pending_total is not None:
                            self.apply_target_total(
                                order, _f(pending_total),
                                now_ms=self._event_ms(
                                    getattr(event, "ts_event", None),
                                    self._now_ms(None),
                                ),
                            )
                        return True
            return True
        return False

    def on_order_event(
        self, kind: str, cid: Any, reason: Any = None, ts_event: Any = None,
        *, due_post_only: bool = False,
    ) -> bool:
        self.note_order_event()
        text = _cid(cid)
        if not text or not self._live():
            return False
        if self._is_entry_cid(text):
            return False
        if text in self.handled_terminal_ids:
            if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                self.s._bracket_sl_id = None
            self.stop_ids.discard(text)
            self.active_close_ids.discard(text)
            return True
        now = self._event_ms(ts_event, self._now_ms(None))
        self._note_venue_error(now, reason)
        order = self._order(text)
        tags = getattr(order, "tags", None) or () if order is not None else ()
        otype = _order_type(getattr(order, "order_type", None)) if order is not None else ""
        is_stop = (
            text in self.stop_ids
            or text == _cid(getattr(self.s, "_bracket_sl_id", None))
            or (
                isinstance(self.stop_replacement, dict)
                and text == _cid(self.stop_replacement.get("client_order_id"))
            )
            or text in self.expected_stop_cancels
            or "RTB-LEG:stop_loss" in tags
            or otype == "STOP_MARKET"
        )
        if is_stop:
            return self.on_stop_terminal(text, kind, ts_event, reason)
        if self._is_protection_target_cid(text):
            if due_post_only:
                return False
            for _leg in (1, 2):
                if f"RTB-LEG:take_profit_{_leg}" in tags:
                    self.target_intended_leaves.pop(_leg, None)
            self._remember_terminal(text)
            order = self._order(text)
            if order is None or _order_is_closed(order):
                for attr in ("_bracket_tp1_id", "_bracket_tp2_id"):
                    if _cid(getattr(self.s, attr, None)) == text:
                        setattr(self.s, attr, None)
                if text in self.doubted_ids:
                    # Its absence is now final: put the missing leg back.
                    self._ensure_targets(now, grow=True)
            return True
        is_close = (
            text in self.corrective_close_ids
            or text in self.active_close_ids
            or "RTB-LEG:reconcile_stale_fill" in tags
        )
        pending = getattr(self.s, "_pending_native_exit", None)
        if not is_close and isinstance(pending, dict):
            pending_cid = _cid(pending.get("exit_client_order_id"))
            if pending.get("source") != "bracket_fill" and (
                pending_cid == text or pending_cid is None
            ) and (
                order is None
                or (
                    otype == "MARKET"
                    and getattr(order, "is_reduce_only", False)
                    and "RTB-LEG:reconcile_stale_fill" not in tags
                )
            ):
                is_close = True
        if is_close:
            return self.on_close_terminal(kind, text, reason, ts_event)
        # A stale close order from a previous position must not change the new
        # position or its pending state (S37).
        if order is not None and otype == "MARKET" and getattr(order, "is_reduce_only", False):
            self._remember_terminal(text)
            return True
        return self.on_close_terminal(kind, text, reason, ts_event)

    def on_cancel_rejected_event(self, cid: Any, event: Any = None) -> bool:
        self.note_order_event()
        text = _cid(cid)
        if not text or not self._live():
            return False
        reason = getattr(event, "reason", event if isinstance(event, str) else "")
        ts_event = getattr(event, "ts_event", None)
        now = self._event_ms(ts_event, self._now_ms(None))
        reason_text = str(reason or "")
        lower = reason_text.lower()
        self._note_venue_error(now, reason)
        no_such = any(token in lower for token in (
            "-2011", "-2013", "unknown order", "does not exist",
            "not exist", "no such order", "unknown_order",
        ))
        is_stop = (
            text in self.stop_ids
            or text in self.corrective_stop_ids
            or text == _cid(getattr(self.s, "_bracket_sl_id", None))
            or text in self.expected_stop_cancels
            or (isinstance(self.stop_replacement, dict)
                and text == _cid(self.stop_replacement.get("client_order_id")))
        )
        is_target = self._is_protection_target_cid(text)
        is_close = text in self.active_close_ids or text in self.corrective_close_ids
        if not (is_stop or is_target or is_close):
            order = self._order(text)
            tags = getattr(order, "tags", None) or () if order is not None else ()
            if any("stop_loss" in str(t) for t in tags):
                is_stop = True
            elif any("take_profit" in str(t) for t in tags):
                is_target = True
            else:
                return False
        order = self._order(text)
        if no_such and order is not None and not _order_is_closed(order):
            # A cancel sent in the loop turn that created its order overtakes the
            # submission: "unknown order" then means "not there yet", not "gone".
            # Keep it pending and retry as soon as the order is accepted; do not
            # count the overtaken attempt against the cancel backoff, or an
            # accepted order would stay (orphan) for the spacing window.
            age = self._order_age_ms(order, now)
            sent = self.cancel_attempts.get(text) or {}
            reconciler = getattr(self.s, "_live_mass_status_reconciler", None)
            if reconciler is not None:
                reconciler.request_read()
            if reconciler is not None or (
                not sent.get("accepted")
                and age is not None and 0.0 <= age < _YOUNG_ORDER_MS
            ):
                self._clear_cancel_tracking(text, terminal=False)
                rec = self.cancel_attempts.get(text)
                if rec is None:
                    rec = {"count": 0}
                    self.cancel_attempts[text] = rec
                rec["awaiting"] = False
                rec["done"] = False
                rec["next_ms"] = max(
                    float(now) + self._cancel_spacing_ms(
                        max(1, int(rec.get("count", 1))),
                    ),
                    float(self.venue_throttle_at_ms or 0.0),
                )
                if is_stop:
                    self.expected_stop_cancels.discard(text)
                else:
                    self.expected_target_cancels.discard(text)
                self._schedule_pending_cancel(now, text, is_stop=is_stop)
                pending = self.pending_cancels.get(text)
                if pending is not None:
                    pending["young_overtake"] = True
                return True
            no_such = True
        prov_cancel = self._prov_state
        if isinstance(prov_cancel, dict) and text in {
            _cid(prov_cancel.get("cid")),
            _cid(prov_cancel.get("pending_cid")),
            *(_cid(x) for x in (prov_cancel.get("retiring") or [])),
        }:
            if no_such:
                self._clear_cancel_tracking(text, terminal=True)
                self._prov_dispatch(
                    "stop_cancelled", cid=text, reason="no_such", now_ms=now,
                    retry_spacing_ms=_STOP_RETRY_SPACING_MS,
                )
                return True
            if prov_cancel.get("cancelling") or prov_cancel.get("phase") == provisional.CLOSING:
                self._prov_dispatch(
                    "stop_cancel_rejected", cid=text, reason=reason,
                    now_ms=now, retry_spacing_ms=_STOP_RETRY_SPACING_MS,
                )
            # keep retrying the cancel on its normal schedule
        if no_such:
            self.reconciled_missing_ids.add(text)
            self._clear_cancel_tracking(text, terminal=True)
            self.stop_ids.discard(text)
            if text in self.corrective_stop_ids:
                self.corrective_stop_ids.discard(text)
                self.corrective_stop_retry_at_ms = float(now) + _STOP_RETRY_SPACING_MS
            if is_stop and _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                self.s._bracket_sl_id = None
            if isinstance(self.stop_replacement, dict) and text == _cid(
                self.stop_replacement.get("client_order_id")
            ):
                self.stop_replacement = None
            if is_target:
                for attr in ("_bracket_tp1_id", "_bracket_tp2_id"):
                    if _cid(getattr(self.s, attr, None)) == text:
                        setattr(self.s, attr, None)
            if is_close:
                self.active_close_ids.discard(text)
            # X3b (S20): never query a single order after -2011 here.  The
            # adapter's query_order reports filled_qty as an inferred fill when
            # the stop already triggered, doubling the real trades.  The
            # detection-first reconciliation resolves the order from the venue
            # with its own report and trades.
            return True
        rec = self.cancel_attempts.get(text)
        if rec is None:
            rec = {"count": 0}
            self.cancel_attempts[text] = rec
        rec["awaiting"] = False
        rec["done"] = False
        rec["next_ms"] = max(
            float(now) + self._cancel_spacing_ms(max(1, int(rec.get("count", 1)))),
            float(self.venue_throttle_at_ms or 0.0),
        )
        if is_stop:
            self.expected_stop_cancels.discard(text)
        else:
            self.expected_target_cancels.discard(text)
        self._schedule_pending_cancel(now, text, is_stop=is_stop)
        return True

    def on_order_modify_rejected_event(self, cid: Any, event: Any = None) -> bool:
        self.note_order_event()
        text = _cid(cid)
        if not text or not self._live():
            return False
        reason = getattr(event, "reason", event if isinstance(event, str) else "")
        ts_event = getattr(event, "ts_event", None)
        now = self._event_ms(ts_event, self._now_ms(None))
        self._note_venue_error(now, reason)
        if self._is_protection_target_cid(text):
            order = self._order(text)
            tags = set(str(t) for t in (getattr(order, "tags", None) or ())) if order is not None else set()
            for _leg in (1, 2):
                if f"RTB-LEG:take_profit_{_leg}" in tags:
                    self.target_intended_leaves.pop(_leg, None)
            return True
        if (
            text in self.stop_ids
            or text == _cid(getattr(self.s, "_bracket_sl_id", None))
        ):
            return True
        return False

    def _on_close_rejection_event(self, kind: str, reason: Any, ts_event: Any = None) -> bool:
        now = self._event_ms(ts_event, self._now_ms(None))
        self._note_venue_error(now, reason)
        self._close_terminal_schedule(now, kind, reason, restore_stop=True)
        return True

    def on_order_filled_event(self, fill: dict) -> None:
        self.note_order_event()
        if not self._live():
            return
        fill = _normalise_fill(fill)
        cid = _cid(fill.get("client_order_id"))
        self._prov_handle_fill(cid, fill)
        if cid and cid in self.truth_close_ids:
            order = self._order(cid)
            if order is None or _order_is_closed(order):
                self.truth_close_ids.discard(cid)
                self._clear_cancel_tracking(cid, terminal=True)
        if cid:
            _ord = self._order(cid)
            _tags = set(str(t) for t in (getattr(_ord, "tags", None) or ())) if _ord is not None else set()
            for _leg in (1, 2):
                if f"RTB-LEG:take_profit_{_leg}" in _tags:
                    self.target_intended_leaves.pop(_leg, None)
        if cid and cid in self.corrective_stop_ids:
            self.corrective_stop_ids.discard(cid)
            self._clear_cancel_tracking(cid, terminal=True)
        if cid and cid in self.corrective_close_ids:
            order = self._order(cid)
            if order is None or _order_is_closed(order):
                self.corrective_close_ids.discard(cid)
                self._clear_cancel_tracking(cid, terminal=True)
                if self.corrective_row is None or self._corrective_desired_qty() <= 1e-12:
                    self.corrective_retry_at_ms = None
        if not cid:
            return
        order = self._order(cid)
        closed = order is None or _order_is_closed(order)
        if cid in self.active_close_ids:
            if not closed:
                return
            self.active_close_ids.discard(cid)
            self._clear_cancel_tracking(cid, terminal=True)
            self._remember_terminal(cid)
            if self.active_close_ids:
                return
            self.close_in_flight = False
            trade = getattr(self.s, "_native_open_trade", None)
            if self._open_qty(trade) > 1e-12:
                # The dispatched close completed (possibly only its original
                # quantity while a late slice added exposure): it was not
                # rejected, so the continuation starts a fresh immediate episode.
                self.close_retry_at_ms = None
                self.close_next_allowed_ms = None
                self.close_retry_count = 0
                self.close_retry_notified = False
                self.close_retry_reason = None
                try:
                    self.s._native_exit_rejection_count = 0
                except Exception:
                    pass
                pending = getattr(self.s, "_pending_native_exit", None)
                if (
                    self.queued_close is None
                    and isinstance(pending, dict)
                    and pending.get("source") != "bracket_fill"
                ):
                    self.queued_close = {
                        "exit_signal": ExitSignal(
                            pending.get("reason") or "stop_loss",
                            pending.get("exit_price"),
                            close_pct=pending.get("close_pct", 100.0)
                            if pending.get("close_pct") is not None else 100.0,
                        ),
                        "price": self._safe_last_price_fallback(),
                        "cancel_entry": True,
                    }

    # ── ordered cancel helpers ────────────────────────────────────────────
    def _cancel_stop(self, order: Any) -> bool:
        if order is None:
            return False
        if self._executing(order) and getattr(self.s, "_current_position", None) is not None:
            # Never touch a stop that is executing (protecting).
            return False
        cid = _cid(getattr(order, "client_order_id", None))
        return self._cancel_order_cid(cid, is_stop=True, order=order)

    def _cancel_target(self, order: Any, tp_attr: Optional[str] = None) -> bool:
        if order is None:
            return False
        cid = _cid(getattr(order, "client_order_id", None))
        return self._cancel_order_cid(cid, is_stop=False, order=order)

    def note_venue_net(self, net: Any, now_ms: Optional[float] = None) -> None:
        """A counted venue read proved the venue net; flat cancels its stops."""
        if not self._live():
            return
        try:
            value = float(net)
        except (TypeError, ValueError):
            return
        if not math.isfinite(value):
            return
        if abs(value) > 1e-9:
            self._venue_flat_confirmed = False
            return
        self._venue_flat_confirmed = True
        now = self._now_ms(now_ms)
        prov = self._prov_state
        if (
            isinstance(prov, dict)
            and not prov.get("fill_seen")
            and not prov.get("cancelling")
            and (prov.get("doubt") or prov.get("phase") != provisional.NONE)
        ):
            # The provisional table owns its cancel and must know the venue is
            # flat so a cancel report cannot re-arm the stop.
            self.cancel_provisional_stop(now, reason="flat")
        self.cancel_brackets()

    def cancel_brackets(self, exclude_cid: Any = None) -> None:
        if not self._live():
            return
        exclude = _cid(exclude_cid) if exclude_cid is not None else None
        position_open = getattr(self.s, "_current_position", None) is not None
        if self._venue_flat_confirmed:
            # A cancel held for cover is due now, not at its retry slot: a
            # silent market would leave the stop of a flat position resting.
            for cid, rec in list(self.pending_cancels.items()):
                if cid != exclude and rec.get("held_for_cover"):
                    self.pending_cancels.pop(cid, None)
                    self._cancel_order_cid(cid, is_stop=True, force=True)
        prov_cancel = self._prov_state
        ids = set(self.stop_ids)
        primary = _cid(getattr(self.s, "_bracket_sl_id", None))
        if primary:
            ids.add(primary)
        for oid in sorted(ids):
            if oid == exclude:
                continue
            if (
                isinstance(prov_cancel, dict)
                and prov_cancel.get("cancelling")
                and provisional.is_cid(prov_cancel, oid)
            ):
                continue  # the provisional table already owns this cancel
            order = self._order(oid)
            if order is None:
                continue
            if position_open and self._executing(order):
                continue
            if not self._cancel_stop(order):
                self.stop_ids.discard(oid) if oid not in self.stop_ids else None
        for attr in ("_bracket_tp1_id", "_bracket_tp2_id"):
            cid = getattr(self.s, attr, None)
            if cid is None:
                continue
            text = _cid(cid)
            if text == exclude:
                continue
            order = self._order(text)
            if order is None:
                continue
            self._cancel_target(order, attr)
            if getattr(order, "is_closed", False) or not getattr(order, "is_open", True):
                setattr(self.s, attr, None)

    def late_orphan_stop(self, cid: Any) -> bool:
        text = _cid(cid)
        if not text or not self._live():
            return False
        if text not in self.stop_ids:
            return False
        prov_late = self._prov_state
        if (
            isinstance(prov_late, dict)
            and not prov_late.get("cancelling")
            and text in {_cid(prov_late.get("cid")), _cid(prov_late.get("pending_cid"))}
        ):
            return False
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        primary = _cid(getattr(self.s, "_bracket_sl_id", None))
        if pos is not None and trade is not None and text == primary:
            return False
        order = self._order(text)
        if order is None or getattr(order, "is_closed", False):
            self.stop_ids.discard(text)
            return True
        if not getattr(order, "is_pending_cancel", False):
            self._cancel_stop(order)
        return True

    # ── targets ───────────────────────────────────────────────────────────
    def _find_open_target(self, leg: int) -> Optional[Any]:
        tag = f"RTB-LEG:take_profit_{leg}"
        finder = getattr(self.s, "cache", None)
        if finder is None:
            return None
        try:
            orders = finder.orders_open(instrument_id=getattr(self.s, "_instrument_id", None))
        except Exception:
            try:
                orders = finder.orders_open()
            except Exception:
                return None
        for order in orders or []:
            try:
                if tag in (getattr(order, "tags", None) or ()):
                    return order
            except Exception:
                continue
        return None

    def apply_target_total(
        self, order: Any, total_qty: float, now_ms: Optional[float] = None,
    ) -> None:
        """Apply a recorded target resize total through the owner target path."""
        if not self._live() or order is None:
            return
        if self.classification().get("executing_stops"):
            return
        tags = getattr(order, "tags", None) or ()
        leg = None
        for candidate in (1, 2):
            if f"RTB-LEG:take_profit_{candidate}" in tags:
                leg = candidate
                break
        if leg is None:
            return
        filled = _f(getattr(order, "filled_qty", 0.0))
        desired = max(_f(total_qty) - filled, 0.0)
        inst = None
        try:
            inst = self.s.cache.instrument(self.s._instrument_id)
        except Exception:
            inst = None
        if inst is None:
            return
        self._apply_target_leg(
            leg, order, desired, getattr(order, "price", None),
            getattr(order, "side", None), inst, bool(getattr(order, "is_post_only", False)),
            now=now_ms,
        )

    def _target_leg_order(self, leg: int) -> Optional[Any]:
        attr = f"_bracket_tp{leg}_id"
        cid = getattr(self.s, attr, None)
        order = self._order(cid) if cid is not None else None
        if order is not None and not getattr(order, "is_closed", False):
            return order
        found = self._find_open_target(leg)
        if found is not None:
            setattr(self.s, attr, _cid(found.client_order_id))
            return found
        if order is not None and getattr(order, "is_closed", False):
            setattr(self.s, attr, None)
        return None

    def _ensure_targets(
        self, now: float, *, initial: bool = False, grow: bool = False,
        resize_down: bool = False,
    ) -> None:
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return
        if self._stop_direction() and self._stop_direction() != getattr(pos, "direction", None):
            # S24: reversed by hand; targets of the old side are not valid.
            return
        state = self.classification()
        if state["open_qty"] <= 1e-12:
            return
        if (
            getattr(pos, "current_sl", None) is not None
            and not state["accepted_stops"]
            and not state["executing_stops"]
        ):
            # No target traffic before the stop is accepted.
            return
        if state["executing_stops"]:
            # While a stop is executing never modify/resize a target order (the
            # venue rejects those modifies while exposure is shrinking); only
            # cancel whole target legs whose leaves exceed the open quantity.
            open_now = state["open_qty"]
            legs = [
                order for order in (
                    self._target_leg_order(1), self._target_leg_order(2),
                )
                if order is not None and not _order_is_closed(order)
            ]
            total = sum(max(_f(getattr(o, "leaves_qty", 0.0)), 0.0) for o in legs)
            if total <= open_now + 1e-9:
                return
            for order in sorted(
                legs,
                key=lambda o: _f(getattr(o, "leaves_qty", 0.0)),
                reverse=True,
            ):
                if total <= open_now + 1e-9:
                    break
                leaves = max(_f(getattr(order, "leaves_qty", 0.0)), 0.0)
                if leaves <= 1e-9:
                    continue
                if self._cancel_target(order):
                    total -= leaves
            return
        if state["stop_close_scheduled"] or state["dispatched_close_covers_open"]:
            return
        exit_cfg = getattr(pos, "exit_config", None)
        tp1_level = getattr(pos, "tp1_price", None)
        tp2_level = getattr(pos, "tp2_price", None)
        if not tp1_level:
            return
        open_qty = state["open_qty"]
        tp1_pct_cfg = getattr(exit_cfg, "tp1_close_pct", 100.0)
        tp1_pct = float(tp1_pct_cfg if tp1_pct_cfg is not None else 100.0)
        partial = tp1_pct < 100.0
        raw_tp1 = None
        tp1_cid = getattr(self.s, "_bracket_tp1_id", None)
        if tp1_cid is not None:
            raw_tp1 = self._order(tp1_cid)
        tp1_order = self._target_leg_order(1)
        if tp1_order is None:
            tp1_order = raw_tp1
        tp1_done = bool(getattr(pos, "tp1_hit", False))
        if raw_tp1 is not None:
            try:
                if (
                    getattr(raw_tp1, "is_closed", False)
                    and _f(getattr(raw_tp1, "filled_qty", 0.0)) > 1e-12
                ):
                    tp1_done = True
            except Exception:
                pass
        tp1_closed = _f(getattr(raw_tp1, "filled_qty", 0.0)) if raw_tp1 is not None else 0.0
        if partial:
            if tp1_done:
                tp1_leaves_val = 0.0
            else:
                tp1_leaves_val = max(
                    (open_qty + tp1_closed) * (tp1_pct / 100.0) - tp1_closed,
                    0.0,
                )
        else:
            tp1_leaves_val = 0.0 if tp1_done else open_qty
        current_tp1_leaves = 0.0
        if tp1_order is not None and not getattr(tp1_order, "is_closed", False):
            current_tp1_leaves = max(
                _f(getattr(tp1_order, "leaves_qty", 0.0)), 0.0,
            )
        # TP2 can never take quantity that a working TP1 still holds (nor
        # exceed the current open quantity after TP1 slices fill).
        tp1_reserved = min(
            max(current_tp1_leaves, tp1_leaves_val), open_qty,
        )
        tp2_leaves_val = None
        if partial and tp2_level is not None:
            tp2_leaves_val = max(open_qty - tp1_reserved, 0.0)
        strategy = getattr(self.s, "_strategies", {}).get(getattr(pos, "strategy_name", None))
        post_only = getattr(getattr(strategy, "execution", None), "tp_order", None) == "limit_post_only"
        exit_side = OrderSide.SELL if getattr(pos, "direction", None) == "LONG" else OrderSide.BUY
        inst = None
        try:
            inst = self.s.cache.instrument(self.s._instrument_id)
        except Exception:
            inst = None
        if inst is None:
            return
        # A leg deferred by the request budget still has to be created when
        # its slot opens (grow=True); an armed target is never replaced.
        allow_new = (not self.targets_armed) or bool(grow)
        self._apply_target_leg(
            1, tp1_order, tp1_leaves_val, tp1_level, exit_side, inst, post_only,
            allow_new=allow_new, now=now,
        )
        if partial and tp2_level is not None:
            self._apply_target_leg(
                2, self._target_leg_order(2), tp2_leaves_val, tp2_level,
                exit_side, inst, post_only, allow_new=allow_new, now=now,
            )

    def _target_order_is_canceling(self, order: Any) -> bool:
        if order is None:
            return False
        if getattr(order, "is_pending_cancel", False):
            return True
        cid = _cid(getattr(order, "client_order_id", None))
        if cid and cid in self.expected_target_cancels:
            return True
        if cid and cid in self.pending_cancels:
            return True
        if cid:
            rec = self.cancel_attempts.get(cid)
            if rec is not None and not rec.get("done") and rec.get("awaiting"):
                return True
        if cid and cid in getattr(self.s, "_native_routine_cancel_ids", set()):
            return True
        return False

    def _other_target_leaves(self, leg: int, order: Any) -> float:
        other_leg = 2 if leg == 1 else 1
        other = self._target_leg_order(other_leg)
        leaves = 0.0
        if other is not None and other is not order and not getattr(other, "is_closed", False):
            cid = _cid(getattr(other, "client_order_id", None))
            filled = _f(getattr(other, "filled_qty", 0.0))
            leaves = max(_f(getattr(other, "leaves_qty", 0.0)), 0.0)
            pending_totals = getattr(self.s, "_limit_pending_bracket_totals", None) or {}
            pending_total = pending_totals.get(cid) if cid else None
            if pending_total is not None:
                leaves = max(leaves, max(_f(pending_total) - filled, 0.0))
        intended = self.target_intended_leaves.get(other_leg)
        if intended is not None:
            leaves = max(leaves, max(float(intended), 0.0))
        return leaves

    def _bounded_target_qty(self, desired: float, cap: float, inst: Any) -> Optional[Any]:
        """Quantize a target quantity without ever exceeding its cap."""
        cap = max(float(cap), 0.0)
        desired = max(min(float(desired), cap), 0.0)
        if desired <= 1e-9 or cap <= 1e-9:
            return None
        qty = self.s._safe_native_quantity(desired)
        if qty is None:
            return None
        if float(qty) <= cap + 1e-9:
            return qty
        step = getattr(inst, "size_increment", None) if inst is not None else None
        if step is not None:
            try:
                step_d = Decimal(str(step))
                if step_d > 0:
                    floor_q = (
                        Decimal(str(cap)) / step_d
                    ).to_integral_value(rounding=ROUND_DOWN) * step_d
                    if floor_q > 0:
                        qty2 = self.s._safe_native_quantity(float(floor_q))
                        if qty2 is not None and float(qty2) <= cap + 1e-9:
                            return qty2
            except Exception:
                pass
        return None

    def _apply_target_leg(
        self, leg: int, order: Optional[Any], desired_leaves: Any,
        level: Any, side: Any, inst: Any, post_only: bool,
        *, allow_new: bool = True, now: Optional[float] = None,
    ) -> None:
        if self.classification().get("executing_stops"):
            return
        try:
            desired_raw = float(desired_leaves) if desired_leaves is not None else 0.0
        except (TypeError, ValueError):
            desired_raw = 0.0
        if not math.isfinite(desired_raw):
            desired_raw = 0.0
        desired = max(desired_raw, 0.0)
        # Hard cap: a target leg (especially TP2) may never exceed the open
        # quantity minus what the sibling target still holds at the venue.
        open_qty = self._open_qty(getattr(self.s, "_native_open_trade", None))
        cap = max(open_qty - self._other_target_leaves(leg, order), 0.0) if open_qty > 0.0 else desired
        desired = min(desired, cap)
        attr = f"_bracket_tp{leg}_id"
        if order is not None and not getattr(order, "is_closed", False):
            if self._target_order_is_canceling(order):
                return
            current = _f(getattr(order, "leaves_qty", 0.0))
            if desired <= 1e-9:
                if desired_raw <= 1e-9 or open_qty > 0.0:
                    self.target_intended_leaves.pop(leg, None)
                    self._cancel_target(order, attr)
                return
            qty_des = self._bounded_target_qty(desired, cap, inst) if open_qty > 0.0 else self.s._safe_native_quantity(desired)
            if qty_des is None:
                # Sub-minimum calculated size: keep the live working order
                # rather than cancelling or resizing it to an invalid qty.
                return
            desired = float(qty_des)
            self.target_intended_leaves[leg] = desired
            if abs(current - desired) <= 1e-9:
                return
            filled = _f(getattr(order, "filled_qty", 0.0))
            total = self.s._safe_native_quantity(filled + desired)
            if total is None:
                return
            if getattr(order, "venue_order_id", None) is None or getattr(order, "is_pending_update", False):
                self.s._limit_pending_bracket_totals[_cid(order.client_order_id)] = total
                return
            now = self._now_ms(now)
            if not self._request_allowed(now):
                self.deferred_target_totals[_cid(order.client_order_id)] = _f(total)
                self.target_retry_at_ms = self._next_request_slot(now)
                return
            self._record_request(now)
            try:
                self.s.modify_order(order, quantity=total)
            except Exception as exc:
                self._note_venue_error(now, exc)
                logger.warning(
                    "[native][bracket] TP%d resize modify failed: %s: %s",
                    leg, type(exc).__name__, exc,
                )
            return
        if desired <= 1e-9 or not allow_new:
            return
        qty = self._bounded_target_qty(desired, cap, inst) if open_qty > 0.0 else self.s._safe_native_quantity(desired)
        if qty is None:
            return
        self.target_intended_leaves[leg] = float(qty)
        from nautilus_trader.model.enums import OrderSide
        side_name = _side(side)
        if side_name == "BUY":
            order_side = OrderSide.BUY
        elif side_name == "SELL":
            order_side = OrderSide.SELL
        else:
            return
        now = self._now_ms(now)
        if not self._request_allowed(now, new_order=False):
            self.deferred_target_creation = True
            self.target_retry_at_ms = self._next_request_slot(now, new_order=False)
            return
        self.targets_armed = True
        self.deferred_target_creation = False
        self._record_request(now, new_order=False)
        price = inst.make_price(float(level)) if inst is not None else level
        try:
            order = self.s.order_factory.limit(
                instrument_id=self.s._instrument_id,
                order_side=order_side,
                quantity=qty,
                price=price,
                reduce_only=True,
                tags=[f"RTB-LEG:take_profit_{leg}"],
                **({"post_only": True} if post_only else {}),
            )
            self.s._record_fresh_order_role(order, "exit")
            setattr(self.s, attr, _cid(order.client_order_id))
            self.s._record_submitted_client_order_id(order)
            self.s.submit_order(order)
            self._note_venue_ok()
        except Exception as exc:
            self._note_venue_error(now, exc)
            if _cid(getattr(self.s, attr, None)) == _cid(getattr(order, "client_order_id", None)):
                setattr(self.s, attr, None)
            logger.critical(
                "[native][bracket] TP%d submit failed: %s: %s; position protection incomplete",
                leg, type(exc).__name__, exc,
            )

    def _service_deferred_targets(self, now: float) -> None:
        if (
            not self.deferred_target_totals
            and not self.deferred_target_creation
            and self.target_retry_at_ms is None
        ):
            return
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            self.deferred_target_totals = {}
            self.deferred_target_creation = False
            self.target_retry_at_ms = None
            return
        if self.classification().get("executing_stops"):
            self.target_retry_at_ms = None
            return
        if self.target_retry_at_ms is not None and now < float(self.target_retry_at_ms) - 1e-9:
            return
        for cid, total in list(self.deferred_target_totals.items()):
            if not self._request_allowed(now):
                self.target_retry_at_ms = self._next_request_slot(now)
                return
            self.deferred_target_totals.pop(cid, None)
            order = self._order(cid)
            if order is None or _order_is_closed(order):
                continue
            self.apply_target_total(order, total, now_ms=now)
        if self.deferred_target_creation:
            if not self._request_allowed(now, new_order=False):
                self.target_retry_at_ms = self._next_request_slot(now, new_order=False)
                return
            self._ensure_targets(now, grow=True, resize_down=True)
        if not self.deferred_target_totals and not self.deferred_target_creation:
            self.target_retry_at_ms = None
        else:
            self.target_retry_at_ms = self._next_request_slot(now, new_order=False)

    # ── episode stop levels and corrective stop (S18) ─────────────────────
    def _capture_episode_stop(self) -> None:
        """Remember the active episode's stop distance for its late slices."""
        try:
            pos = getattr(self.s, "_current_position", None)
            trade = getattr(self.s, "_native_open_trade", None)
            if pos is None or not isinstance(trade, dict):
                return
            sl = getattr(pos, "current_sl", None)
            entry = _f(trade.get("entry_price"))
            if sl is None or entry <= 0:
                return
            sl_f = float(sl)
            if not math.isfinite(sl_f) or sl_f <= 0:
                return
            cid = _cid(trade.get("entry_client_order_id")) or "__active__"
            self._remember_episode_stop(
                cid, sl_f, entry, getattr(pos, "direction", None),
            )
        except Exception:
            pass

    def _remember_episode_stop(
        self, cid: str, sl: float, entry: float, direction: Any,
    ) -> None:
        rec = {
            "sl": float(sl), "entry": float(entry), "direction": direction,
        }
        self.episode_stops.pop(cid, None)
        self.episode_stops[cid] = rec
        while len(self.episode_stops) > _MAX_EPISODE_STOPS:
            self.episode_stops.pop(next(iter(self.episode_stops)))

    def _corrective_stop_trigger(self, row: Optional[dict] = None) -> Optional[float]:
        """Stop level at the distance of the corrective slice's own episode."""
        row = row if row is not None else self.corrective_row
        if not isinstance(row, dict):
            return None
        direction = self._row_direction(row)
        if direction not in ("LONG", "SHORT"):
            return None
        entry_cid = _cid(row.get("entry_client_order_id"))
        rec = self.episode_stops.get(entry_cid) if entry_cid else None
        if rec is None or rec.get("direction") not in (None, direction):
            rec = None
            for candidate in reversed(list(self.episode_stops.values())):
                if candidate.get("direction") == direction:
                    rec = candidate
                    break
        if rec is None:
            return None
        sl = _f(rec.get("sl"))
        ep = _f(rec.get("entry"))
        price = _f(row.get("entry_price"))
        if sl <= 0 or ep <= 0 or price <= 0:
            return None
        distance = abs(ep - sl)
        if distance <= 1e-9:
            return None
        trigger = price - distance if direction == "LONG" else price + distance
        return trigger if trigger > 0 else None

    def _track_corrective_close_acceptance(self, now: float) -> None:
        if not self.corrective_close_ids:
            return
        accepted = False
        unaccepted = False
        for cid in list(self.corrective_close_ids):
            order = self._order(cid)
            if order is None:
                continue
            if _order_is_closed(order):
                self.corrective_close_ids.discard(cid)
                continue
            status_name = getattr(
                getattr(order, "status", None), "name", "",
            ).upper()
            if getattr(order, "venue_order_id", None) is not None and status_name not in (
                "SUBMITTED", "INITIALIZED", "PENDING_NEW",
            ):
                accepted = True
            else:
                unaccepted = True
        if accepted:
            self.corrective_close_unaccepted = False
        elif (
            unaccepted
            and self.corrective_close_submit_ms is not None
            and float(now) - float(self.corrective_close_submit_ms) >= _CLOSE_RETRY_BASE_MS - 1e-9
        ):
            # The close was not accepted within its spacing: protect now.
            self.corrective_close_unaccepted = True

    def _cancel_corrective_stops(self, now: float) -> None:
        for cid in list(self.corrective_stop_ids):
            order = self._order(cid)
            if order is None:
                continue
            if _order_is_closed(order):
                self.corrective_stop_ids.discard(cid)
                continue
            if self._executing(order):
                continue
            self._cancel_order_cid(cid, is_stop=False, order=order)
        if self._corrective_desired_qty() <= 1e-12:
            self.corrective_stop_retry_at_ms = None
            self.corrective_stop_beyond = False

    def _service_corrective_stop(self, now: float, price: float) -> None:
        row = self.corrective_row
        if row is None or row.get("status") != "OPEN":
            return
        now = float(now)
        desired = self._corrective_desired_qty()
        if desired <= 1e-12:
            self._cancel_corrective_stops(now)
            return
        if not self.corrective_close_unaccepted:
            return
        trigger = self._corrective_stop_trigger(row)
        if trigger is None:
            return
        direction = self._row_direction(row)
        last_price = price if price and price > 0 else self._safe_last_price_fallback()
        if last_price and last_price > 0 and self._stop_passed(
            direction, trigger, float(last_price),
        ):
            # The price is already beyond the corrective stop: only the close
            # is retried; no stop that the venue would refuse is sent.
            self.corrective_stop_beyond = True
            return
        self.corrective_stop_beyond = False
        covered = 0.0
        for cid in list(self.corrective_stop_ids):
            order = self._order(cid)
            if order is None:
                continue
            if _order_is_closed(order):
                self.corrective_stop_ids.discard(cid)
                continue
            if self._executing(order):
                return
            if self._accepted(order):
                covered += _f(getattr(order, "leaves_qty", 0.0))
            else:
                # A pending corrective stop covers when accepted.
                return
        net = self._venue_net()
        net_abs = abs(float(net)) if net is not None else desired
        state = self.classification()
        active_leaves = state["accepted_qty"] + state["executing_qty"]
        for item in state["pending_stops"]:
            if not item.get("pending_cancel"):
                active_leaves += item["leaves_qty"]
        # The sum of reduce-only stops never exceeds the venue position (the
        # active episode keeps its own stop untouched; the corrective stop is
        # capped to what its own quantity can cover).
        qty_wanted = min(desired, max(net_abs - active_leaves, 0.0))
        need = qty_wanted - covered
        if need <= 1e-9:
            return
        if (
            self.corrective_stop_retry_at_ms is not None
            and now < float(self.corrective_stop_retry_at_ms) - 1e-9
        ):
            return
        if not self._request_allowed(
            now, first_uncovered=True, essential=True, new_order=True,
        ):
            self.corrective_stop_retry_at_ms = self._next_request_slot(
                now, first_uncovered=True, essential=True, new_order=True,
            )
            return
        qty = self.s._safe_native_quantity(need)
        if qty is None:
            return
        try:
            trigger_price = self._trigger_price(trigger)
        except Exception:
            trigger_price = trigger
        side = OrderSide.SELL if direction == "LONG" else OrderSide.BUY
        cid = None
        try:
            order = self.s.order_factory.stop_market(
                instrument_id=self.s._instrument_id,
                order_side=side,
                quantity=qty,
                trigger_price=trigger_price,
                trigger_type=TriggerType.LAST_PRICE,
                reduce_only=True,
                tags=["RTB-LEG:corrective_stop"],
            )
            cid = _cid(order.client_order_id)
            self.s._record_fresh_order_role(order, "exit")
            self.s._record_submitted_client_order_id(order)
            if cid:
                self.corrective_stop_ids.add(cid)
            self._record_request(now, new_order=True)
            if self.s.submit_order(order) is False:
                raise RuntimeError("corrective stop dispatch refused")
            self._note_venue_ok()
        except Exception as exc:
            if cid:
                self.corrective_stop_ids.discard(cid)
            self._note_venue_error(now, exc)
            logger.critical(
                "[native] late entry slice corrective stop failed: %s: %s",
                type(exc).__name__, exc,
            )
        self.corrective_stop_retry_at_ms = now + _STOP_RETRY_SPACING_MS

    def sweep_orphan_orders(self) -> None:
        """Flat-position sweep of leftover reduce-only orders (budgeted).

        Routes every cancel through the owner schedule and never touches a
        corrective stop or close while a corrective slice is still open.
        """
        if not self._live():
            return
        if self.has_pending_corrective():
            return
        if getattr(self.s, "_current_position", None) is not None:
            return
        if getattr(self.s, "_pending_native_exit", None) is not None:
            return
        if getattr(self.s, "_pending_native_entry", None) is not None:
            return
        now = self._now_ms(None)
        cache = self._cache()
        iid = getattr(self.s, "_instrument_id", None)
        orders = []
        if cache is not None:
            try:
                orders = cache.orders_open(instrument_id=iid) or []
            except Exception:
                try:
                    orders = cache.orders_open() or []
                except Exception:
                    orders = []
        for order in orders:
            if order is None or _order_is_closed(order):
                continue
            if not getattr(order, "is_reduce_only", False):
                continue
            text = _cid(getattr(order, "client_order_id", None))
            if not text:
                continue
            tags = getattr(order, "tags", None) or ()
            is_stop = (
                _order_type(getattr(order, "order_type", None)) == "STOP_MARKET"
                or "RTB-LEG:stop_loss" in tags
                or text in self.corrective_stop_ids
            )
            prov_sweep = self._prov_state
            if (
                isinstance(prov_sweep, dict)
                and not prov_sweep.get("cancelling")
                and text in {
                    _cid(prov_sweep.get("cid")),
                    _cid(prov_sweep.get("pending_cid")),
                }
            ):
                continue
            if not self._cancel_ready(now, text):
                continue
            self._cancel_order_cid(text, is_stop=is_stop, order=order)

    # ── close scheduling / dispatch ───────────────────────────────────────
    def request_close(
        self, exit_signal: ExitSignal, price: float, now_ms: float, *,
        cancel_entry: bool = True, keep_stop: bool = False,
    ) -> bool:
        if not self._live():
            return bool(self.s._submit_native_exit_raw(
                exit_signal, price, now_ms, cancel_entry=cancel_entry,
                keep_stop=keep_stop,
            ))
        return self._request_close_impl(
            exit_signal, price, now_ms, cancel_entry=cancel_entry,
            keep_stop=keep_stop,
        )

    def _request_close_impl(
        self, exit_signal: ExitSignal, price: float, now_ms: float, *,
        cancel_entry: bool = True, from_stop: bool = False,
        keep_stop: bool = False,
    ) -> bool:
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return False
        if keep_stop:
            self.keep_stop_while_closing = True
        keep_stop = bool(keep_stop or self.keep_stop_while_closing)
        now = self._now_ms(now_ms)
        state = self.classification()
        # One market close at a time.
        if state["close_in_flight"]:
            if exit_signal.close_pct is not None and float(exit_signal.close_pct) >= 100.0:
                if self.queued_close is None:
                    self.queued_close = {
                        "exit_signal": exit_signal,
                        "price": float(price),
                        "cancel_entry": bool(cancel_entry),
                        "keep_stop": keep_stop,
                    }
                elif keep_stop:
                    self.queued_close["keep_stop"] = True
                return False
            return False
        # Respect the episode spacing schedule (first attempt immediate).
        recent_closes = [
            t for t in self.close_submit_times if 0.0 <= now - t < 1000.0
        ]
        if len(recent_closes) >= _MAX_CLOSES_PER_SECOND:
            self.close_retry_at_ms = max(
                float(self.close_retry_at_ms or 0.0),
                min(recent_closes) + _CLOSE_RETRY_BASE_MS,
            )
            if from_stop:
                self.schedule_stop_close(
                    getattr(pos, "current_sl", None),
                    int(now * 1_000_000),
                )
            else:
                self.queued_close = {
                    "exit_signal": exit_signal,
                    "price": float(price),
                    "cancel_entry": bool(cancel_entry),
                    "keep_stop": keep_stop,
                }
            return False
        if not self._close_due(now):
            if from_stop:
                # pending_stop_exit already carries the intent
                self.schedule_stop_close(
                    getattr(pos, "current_sl", None),
                    int(now * 1_000_000),
                )
            else:
                self.queued_close = {
                    "exit_signal": exit_signal,
                    "price": float(price),
                    "cancel_entry": bool(cancel_entry),
                    "keep_stop": keep_stop,
                }
            return False
        first_uncovered = bool(
            not state["close_in_flight"] and self._lasting_uncovered(state)
        )
        # An essential close (S23 crossed level, exit condition) is risk
        # reducing: a venue throttle raised by earlier stop rejections must
        # not delay it past the strategy cadence. Its own close backoff
        # (`_close_terminal_schedule`) still spaces rejected retries.
        if not self._request_allowed(
            now, first_uncovered=first_uncovered, essential=True, new_order=True,
            bypass_venue_throttle=True,
        ):
            next_at = self._next_request_slot(
                now, first_uncovered=first_uncovered,
                essential=True, new_order=True,
                bypass_venue_throttle=True,
            )
            self.close_retry_at_ms = max(
                float(self.close_retry_at_ms or 0.0), float(next_at),
            )
            if from_stop:
                self.schedule_stop_close(
                    getattr(pos, "current_sl", None),
                    int(now * 1_000_000),
                )
            else:
                self.queued_close = {
                    "exit_signal": exit_signal,
                    "price": float(price),
                    "cancel_entry": bool(cancel_entry),
                    "keep_stop": keep_stop,
                }
            return False
        self._record_request(now, new_order=True)
        if first_uncovered:
            self.uncovered_attempted = True
        before = self._open_market_reduce_ids()
        self._dispatching_close = True
        try:
            _kw = {"keep_stop": True} if keep_stop else {}
            if cancel_entry:
                sent = bool(self.s._submit_native_exit(
                    exit_signal, float(price), float(now), **_kw,
                ))
            else:
                sent = bool(self.s._submit_native_exit(
                    exit_signal, float(price), float(now), cancel_entry=False,
                    **_kw,
                ))
        finally:
            self._dispatching_close = False
        if not sent:
            # Dispatch failed before reaching the venue (S36 retries on next
            # trade/event without consuming the venue-rejection spacing).
            return False
        self.close_in_flight = True
        after = self._open_market_reduce_ids()
        for cid in after - before:
            self.active_close_ids.add(cid)
        pending = getattr(self.s, "_pending_native_exit", None)
        if isinstance(pending, dict):
            cid = _cid(pending.get("exit_client_order_id"))
            if cid:
                self.active_close_ids.add(cid)
        self.close_next_allowed_ms = max(
            float(self.close_next_allowed_ms or 0.0),
            float(now) + _CLOSE_RETRY_BASE_MS,
        )
        self.close_submit_times.append(float(now))
        if len(self.close_submit_times) > 32:
            self.close_submit_times = self.close_submit_times[-32:]
        if exit_signal.close_pct is None or float(exit_signal.close_pct) >= 100.0:
            self.pending_stop_exit = None
        return True

    def _open_market_reduce_ids(self) -> set[str]:
        out: set[str] = set()
        cache = self._cache()
        if cache is None:
            return out
        iid = getattr(self.s, "_instrument_id", None)
        orders = []
        try:
            orders = cache.orders(instrument_id=iid)
        except Exception:
            try:
                orders = cache.orders()
            except Exception:
                orders = []
        for order in orders or []:
            try:
                if order is None or _order_is_closed(order):
                    continue
                if _order_type(getattr(order, "order_type", None)) != "MARKET":
                    continue
                if not getattr(order, "is_reduce_only", False):
                    continue
                cid = _cid(getattr(order, "client_order_id", None))
                if cid:
                    out.add(cid)
            except Exception:
                continue
        return out

    def on_close_terminal(
        self, kind: str, cid: Any, reason: Any = None, ts_event: Any = None,
    ) -> bool:
        self.note_order_event()
        text = _cid(cid)
        if not self._live():
            return False
        if text is not None and text in self.stale_close_ids:
            self.stale_close_ids.discard(text)
            return True
        if text is not None and text in self.handled_terminal_ids:
            self.active_close_ids.discard(text)
            return True
        is_corrective = text is not None and text in self.corrective_close_ids
        is_active = text is not None and text in self.active_close_ids
        pending = getattr(self.s, "_pending_native_exit", None)
        pending_cid = _cid(pending.get("exit_client_order_id")) if isinstance(pending, dict) else None
        matches_pending = (
            isinstance(pending, dict)
            and pending.get("source") != "bracket_fill"
            and (pending_cid == text or pending_cid is None)
        )
        if not (is_corrective or is_active or matches_pending):
            return False
        now = self._event_ms(ts_event, self._now_ms(None))
        self._note_venue_error(now, reason)
        if is_corrective:
            self.corrective_close_ids.discard(text)
            self._clear_cancel_tracking(text, terminal=True)
            self._remember_terminal(text)
            self._corrective_close_terminal_schedule(now, kind, reason)
            return True
        if text:
            self.active_close_ids.discard(text)
            self._clear_cancel_tracking(text, terminal=True)
            self._remember_terminal(text)
        # Flat / harmless rejection (e.g. accepted stop already flattened).
        open_qty = self._open_qty(getattr(self.s, "_native_open_trade", None))
        pos = getattr(self.s, "_current_position", None)
        if pos is None or open_qty <= 1e-12:
            self.close_in_flight = bool(self.active_close_ids)
            return True
        state = self.classification()
        if state["close_in_flight"]:
            # Another close order is still working; do not schedule a duplicate.
            return True
        if isinstance(pending, dict):
            pending["_dispatch_rejected"] = True
        self._close_terminal_schedule(now, kind, reason, restore_stop=True)
        return True

    def _corrective_close_terminal_schedule(
        self, now: float, kind: str, reason: Any,
    ) -> None:
        count = self.corrective_retry_count + 1
        self.corrective_retry_count = count
        spacing = min(
            self._close_spacing(count), _CLOSE_UNCOVERED_MAX_MS,
        )
        self.corrective_retry_at_ms = float(now) + spacing
        self.corrective_close_unaccepted = True
        if count >= 1 and not self.corrective_notified:
            self.corrective_notified = True
            logger.warning(
                "[native] late entry corrective close %s (%s) - retry %d "
                "scheduled in %.0f ms exchange time",
                kind, reason, count, spacing,
            )

    def _close_terminal_schedule(
        self, now: float, kind: str, reason: Any, *, restore_stop: bool,
    ) -> None:
        count = self.close_retry_count + 1
        self.close_retry_count = count
        try:
            self.s._native_exit_rejection_count = count
        except Exception:
            pass
        self.close_rejection_base_ms = float(now)
        spacing = self._close_spacing(count)
        if not self._stop_covers_open():
            spacing = min(spacing, _CLOSE_UNCOVERED_MAX_MS)
        self.close_retry_at_ms = now + spacing
        self.close_next_allowed_ms = max(
            float(self.close_next_allowed_ms or 0.0), now + spacing,
        )
        self.close_retry_reason = f"{kind}: {reason}"
        try:
            self.s._live_close_retry_count = max(
                int(getattr(self.s, "_live_close_retry_count", 0) or 0), count,
            )
        except Exception:
            pass
        if count > _MAX_EXIT_REJECTION_RETRIES and not self.close_retry_notified:
            self.close_retry_notified = True
            logger.critical(
                "[native][bracket] live intrabar close still rejected after %d "
                "attempts (%s); keeping position protected and retrying with "
                "bounded increasing event-time spacing (max %.0f ms). "
                "One CRITICAL for this episode; snapshot reports exit_wedged.",
                count, self.close_retry_reason, _CLOSE_RETRY_MAX_MS,
            )
            try:
                self.s._flush_live_snapshot_now()
            except Exception:
                pass
        else:
            logger.warning(
                "[native][bracket] live intrabar close %s (%s) - retry %d "
                "scheduled in %.0f ms exchange time",
                kind, reason, count, spacing,
            )
        if restore_stop:
            self.restore_stop_after_close_rejection(now)
            # ensure canceled targets are not left dangling once flat; no target
            # re-arm while a close retry waits.

    def restore_stop_after_close_rejection(self, now: float) -> None:
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return
        state = self.classification()
        if state["open_qty"] <= 1e-12:
            return
        # Existing usable accepted/executing cover: no need to duplicate.
        usable = bool(state["executing_stops"]) or any(
            not item.get("pending_cancel") for item in state["accepted_stops"]
        )
        if usable:
            return
        # An unaccepted stop order already in flight will cover when accepted;
        # do not stack a second restore order on top of it.
        if state["pending_stops"]:
            return
        self.pending_protection = self._make_pending_protection(
            trade, intended_qty=state["open_qty"],
        )
        self._submit_restored_stop(now)

    def _submit_restored_stop(self, now: float) -> None:
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return
        sl = getattr(pos, "current_sl", None)
        if not sl:
            return
        state = self.classification()
        # Do not reuse a stop that is already pending cancel.
        pending_orders = [
            item for item in state["pending_stops"]
            if not item.get("pending_cancel")
        ]
        if pending_orders:
            return
        need = max(
            state["open_qty"] - state["executing_qty"] - state["close_in_flight_qty"],
            0.0,
        )
        if need <= 1e-9:
            return
        if not self._stop_burst_allowed(float(now)):
            self._defer_stop_for_burst(float(now))
            return
        qty = self.s._safe_native_quantity(need)
        if qty is None:
            return
        exit_side = OrderSide.SELL if getattr(pos, "direction", None) == "LONG" else OrderSide.BUY
        trigger = self._trigger_price(sl)
        pending = self._make_pending_protection(trade, intended_qty=need)
        pending["stage"] = "stop_submitted"
        self.pending_protection = pending
        self.stop_retry_at_ms = None
        cid = self._submit_stop_order(exit_side, qty, trigger, now_ms=now)
        if cid is None and self.pending_protection is pending:
            pending["stage"] = "waiting"
            if self.stop_retry_at_ms is None:
                self._stop_failure(now, "restored stop submit failed")

    def finish_close_retry_on_partial(self) -> None:
        # A confirmed partial close resets the episode and leaves the remainder
        # to be protected/closed by the owner state machine.
        self._reset_close_retry()

    def on_corrective_position_changed(self, position: Any = None) -> None:
        if not self._live() or self.corrective_row is None:
            return
        row = self.corrective_row
        if isinstance(position, dict) and position.get("quantity") is not None:
            row["remaining_quantity"] = _f(position.get("quantity"))
        if self._corrective_desired_qty() <= 1e-12:
            return
        now = self._now_ms(None)
        self._ensure_corrective_close(now, self._safe_last_price_fallback())

    def _apply_corrective_fill(
        self, fill: dict, *, reason: str = "reconcile_stale_fill",
    ) -> bool:
        row = self.corrective_row
        if row is None or row.get("status") != "OPEN":
            return False
        if not fill:
            return False
        cid = fill.get("client_order_id")
        qty = _f(fill.get("quantity"))
        if qty <= 0:
            return False
        entry_qty = _f(row.get("entry_quantity"))
        prev_exit_qty = _f(row.get("exit_fill_quantity"))
        exit_px = _f(fill.get("price"))
        new_exit_qty = prev_exit_qty + qty
        old_exit_px = _f(row.get("exit_fill_price"))
        if new_exit_qty > 0:
            row["exit_fill_price"] = (
                old_exit_px * prev_exit_qty + exit_px * qty
            ) / new_exit_qty
        row["exit_order_id"] = fill.get("order_id")
        row["exit_client_order_id"] = cid
        row["exit_side"] = fill.get("order_side")
        row["exit_fee"] = self.s._sum_native_values(
            row.get("exit_fee"), fill.get("commission"),
        )
        row["exit_fill_time"] = fill.get("ts_event")
        row["exit_fill_quantity"] = new_exit_qty
        row["exit_reason"] = reason
        remaining = max(entry_qty - new_exit_qty, 0.0)
        row["remaining_quantity"] = remaining
        active_trade = getattr(self.s, "_native_open_trade", None)
        separate_from_active = (
            active_trade is not row
            and getattr(self.s, "_current_position", None) is not None
        )
        if not separate_from_active:
            self.s._pending_native_exit_reason = reason
            return True
        # The active position episode owns _native_open_trade; this row is a
        # late slice of an older entry booked on its own and closed here.
        direction = self._row_direction(row)
        sign = 1.0 if direction == "LONG" else -1.0
        gross = (exit_px - _f(row.get("entry_price"))) * qty * sign
        row["realized_pnl"] = (
            _f(row.get("realized_pnl")) + gross - _f(fill.get("commission"))
        )
        row["is_partial"] = remaining > 1e-9
        if remaining <= 1e-9:
            row["realized_pnl"] = (
                _f(row.get("realized_pnl")) - _f(row.get("entry_fee"))
            )
            row["exit_time"] = fill.get("ts_event")
            row["exit_price"] = _f(row.get("exit_fill_price")) or exit_px
            row["status"] = "CLOSED"
            row["exit_source"] = (
                "late_entry_corrective_stop" if reason == "stop_loss"
                else "late_entry_corrective_close"
            )
            self.corrective_close_ids.clear()
            self.corrective_retry_at_ms = None
            self.corrective_retry_count = 0
            self.corrective_notified = False
            self.corrective_close_unaccepted = False
            self.corrective_close_submit_ms = None
            now = self._event_ms(fill.get("ts_event"), self._now_ms(None))
            self._cancel_corrective_stops(now)
            self.corrective_row = None
            self.corrective_entry_cid = None
        return True

    def on_corrective_close_fill(self, fill: dict) -> bool:
        if not self._live():
            return False
        fill = _normalise_fill(fill)
        cid = _cid((fill or {}).get("client_order_id"))
        row = self.corrective_row
        if row is None:
            return False
        if cid is not None and cid in self.corrective_close_ids:
            order = self._order(cid)
            if order is None or getattr(order, "is_closed", False):
                self.corrective_close_ids.discard(cid)
        if row.get("status") != "OPEN":
            return False
        return self._apply_corrective_fill(fill)

    def on_external_fill_while_corrective(self, fill: dict) -> bool:
        if not self._live():
            return False
        fill = _normalise_fill(fill)
        row = self.corrective_row
        if row is None or row.get("status") != "OPEN":
            return False
        return self._apply_corrective_fill(fill)

    def classify_corrective_exit_cid(self, cid: Any) -> bool:
        """True when `cid` is an exit order whose fill closes the open late slice.

        S18/T10 (W3): the row of a late entry slice closed by the corrective
        close, its own corrective stop, or any stop/close that ends the slice
        (when the active episode is already flat/closed) is booked on the
        corrective row with its own quantity and fees.
        """
        text = _cid(cid)
        row = self.corrective_row
        if not text or row is None or row.get("status") != "OPEN":
            return False
        if text in self.corrective_close_ids or text in self.corrective_stop_ids:
            return True
        order = self._order(text)
        if order is None or not getattr(order, "is_reduce_only", False):
            return False
        tags = {str(t) for t in (getattr(order, "tags", None) or ())}
        if tags & {"RTB-LEG:corrective_stop", "RTB-LEG:reconcile_stale_fill"}:
            return True
        if any(tag.startswith("RTB-LEG:take_profit") for tag in tags):
            return False
        order_type = _order_type(getattr(order, "order_type", None))
        if order_type not in ("STOP_MARKET", "MARKET"):
            return False
        # A stop/close of the active episode can only close the late slice once
        # the active episode's own row is gone or fully closed.
        trade = getattr(self.s, "_native_open_trade", None)
        if trade is None or trade is row:
            return True
        if _cid(trade.get("entry_client_order_id")) == self.corrective_entry_cid:
            return False
        if str(trade.get("status")) != "OPEN":
            return True
        return _f(trade.get("remaining_quantity")) <= 1e-12

    def on_corrective_exit_fill(self, fill: dict) -> bool:
        """Book an exit fill (stop, close or corrective order) on the late row."""
        if not self._live():
            return False
        fill = _normalise_fill(fill)
        row = self.corrective_row
        if row is None or row.get("status") != "OPEN":
            return False
        cid = _cid(fill.get("client_order_id"))
        order = self._order(cid) if cid else None
        tags = {str(t) for t in (getattr(order, "tags", None) or ())} if order is not None else set()
        is_stop = (
            _order_type(getattr(order, "order_type", None)) == "STOP_MARKET"
            or "RTB-LEG:stop_loss" in tags
            or "RTB-LEG:corrective_stop" in tags
        )
        reason = "stop_loss" if is_stop else "reconcile_stale_fill"
        return self._apply_corrective_fill(fill, reason=reason)

    def is_corrective_close_cid(self, cid: Any) -> bool:
        text = _cid(cid)
        return bool(text and text in self.corrective_close_ids)

    def reset(self) -> None:
        self.stop_ids = set()
        self.expected_stop_cancels = set()
        self.pending_protection = None
        self.stop_replacement = None
        self.stop_queued_target = None
        self.stop_queued_trigger = None
        self.stop_queued_trailing = False
        self.keep_stop_while_closing = False
        self.stop_retry_count = 0
        self.stop_retry_at_ms = None
        self.stop_retry_logged = False
        self.stop_bypass_used = False
        self.pending_stop_exit = None
        self.close_retry_at_ms = None
        self.close_retry_notified = False
        self.close_retry_reason = None
        self.close_retry_count = 0
        self.close_in_flight = False
        self.active_close_ids = set()
        self.queued_close = None
        self.close_next_allowed_ms = None
        self.targets_armed = False
        self.last_shrink_submit_ms = None
        self.stop_submit_times = []
        self.close_submit_times = []
        self.expected_target_cancels = set()
        self.pending_flat_exit_fills = {}
        self.close_rejection_base_ms = None
        self.stop_beyond_rejected = False
        self.episode_entry_cid = None
        self.episode_intended_qty = 0.0
        self.fault_logged = False
        self.processed_stop_accepts = set()
        self.uncovered_attempted = False
        self.deferred_target_totals = {}
        self.deferred_target_creation = False
        self.target_retry_at_ms = None
        # Request history and pending cancels survive a position reset so a
        # flat position still cancels every live venue order under the cap.
        self.request_times = [
            t for t in self.request_times
            if t > 0
        ][-64:]
        self.cancel_request_times = [
            t for t in self.cancel_request_times
            if t > 0
        ][-32:]
        self.protective_new_order_times = [
            t for t in self.protective_new_order_times if t > 0
        ][-32:]
        self.non_protective_new_order_times = [
            t for t in self.non_protective_new_order_times if t > 0
        ][-32:]

    def on_position_closed(self) -> None:
        self.note_order_event()
        if not self._live():
            return
        # Nautilus itself closed the position: the venue is flat, so no stop
        # may be re-armed and a provisional stop stops re-arming as well.
        self._venue_flat_confirmed = True
        now_flat = self._now_ms(None)
        prov_flat = self._prov_state
        if (
            isinstance(prov_flat, dict)
            and not prov_flat.get("fill_seen")
            and not prov_flat.get("cancelling")
            and (prov_flat.get("doubt") or prov_flat.get("phase") != provisional.NONE)
        ):
            self.cancel_provisional_stop(now_flat, reason="flat")
        self._capture_episode_stop()
        # Cancel any still-working protection/target/close order that is not
        # already canceling; once flat nothing may stay active.
        self.cancel_brackets()
        for cid in list(self.active_close_ids):
            order = self._order(cid)
            if order is not None and not _order_is_closed(order):
                # A MARKET close ends by itself; cancelling it wastes a request.
                self.stale_close_ids.add(cid)
        # Also sweep every live reduce-only order in the cache: a late slice
        # or a report that missed the tracking sets must not remain at venue.
        try:
            cache = self._cache()
            iid = getattr(self.s, "_instrument_id", None)
            orders = []
            if cache is not None:
                try:
                    orders = cache.orders(instrument_id=iid)
                except Exception:
                    orders = cache.orders()
            for order in orders or []:
                if order is None or _order_is_closed(order):
                    continue
                if not getattr(order, "is_reduce_only", False):
                    continue
                text = _cid(getattr(order, "client_order_id", None))
                if not text or _order_type(getattr(order, "order_type", None)) == "MARKET":
                    continue
                if (
                    text in self.corrective_stop_ids
                    and self._corrective_desired_qty() > 1e-12
                ):
                    continue
                if _order_type(getattr(order, "order_type", None)) == "STOP_MARKET" or any(
                    str(tag) == "RTB-LEG:stop_loss"
                    for tag in (getattr(order, "tags", None) or ())
                ):
                    self._cancel_order_cid(text, is_stop=True, order=order)
                else:
                    self._cancel_order_cid(text, is_stop=False, order=order)
        except Exception:
            pass
        if self.corrective_row is not None and self.corrective_row.get("status") == "CLOSED":
            self.corrective_row = None
            self.corrective_close_ids.clear()
        if self._corrective_desired_qty() <= 1e-12:
            self._cancel_corrective_stops(self._now_ms(None))
        self.reset()
        try:
            self.s._pending_intrabar_protection = None
            self.s._pending_intrabar_stop_exit = None
            self.s._intrabar_stop_replacement = None
            self.s._intrabar_stop_queued_target = None
        except Exception:
            pass

    def reset_position_on_close(self) -> None:
        self.on_position_closed()

    # ── live partial bracket / on_stop / maker fallback sites ─────────────
    def on_stop_partial_bracket(self) -> bool:
        pending = getattr(self.s, "_pending_native_exit", None) or {}
        if not self._live():
            return False
        if pending.get("source") != "bracket_fill":
            return False
        logger.warning(
            "[native] on_stop during a bracket fill (%s): keeping the protective "
            "stop until the remainder close fills.", pending.get("reason"),
        )
        self.s.__dict__["_shutdown_keep_stop"] = True
        state = self.classification()
        open_qty = state["open_qty"]
        if open_qty > 1e-12:
            price = self._safe_last_price_fallback()
            signal = ExitSignal("stop_loss", getattr(self.s, "_current_position", None).current_sl
                                if getattr(getattr(self.s, "_current_position", None), "current_sl", None)
                                else price)
            self._request_close_impl(signal, price, self._now_ms(None), from_stop=True)
        return True

    def close_after_stop_resize_failure(self, reason: str, ts_event: Any = None) -> None:
        if not self._live():
            return
        pos = getattr(self.s, "_current_position", None)
        if pos is None:
            return
        pending = getattr(self.s, "_pending_native_exit", None) or {}
        if pending.get("source") == "limit_full_exit":
            return
        logger.critical("[maker] %s; closing reduce-only.", reason)
        now = self._event_ms(ts_event, self._now_ms(None)) if ts_event is not None else self._now_ms(None)
        price = self.s._get_current_price() or getattr(pos, "current_sl", None)
        self._request_close_impl(ExitSignal(reason, price), float(price or 0.0), now)

    def on_stop_pending_exit(self) -> bool:
        return self.on_stop_partial_bracket()

    # ── late entry slice after flat ───────────────────────────────────────
    def record_flat_exit_fill(self, entry_cid: Any, fill: dict) -> None:
        """Keep a reduce-only exit fill that arrived before its late entry report."""
        text = _cid(entry_cid)
        if not text or not fill:
            return
        item = _normalise_fill(fill)
        bucket = self.pending_flat_exit_fills.setdefault(text, [])
        bucket.append(item)
        if len(bucket) > 16:
            del bucket[:-16]

    def consume_flat_exit_fills(self, entry_cid: Any) -> list[dict]:
        text = _cid(entry_cid)
        if not text:
            return []
        return self.pending_flat_exit_fills.pop(text, [])

    def on_late_entry_fill(self, fill: dict, event: Any = None) -> bool:
        if not self._live():
            return False
        fill = _normalise_fill(fill)
        cid = _cid(fill.get("client_order_id"))
        order = self._order(cid) if cid else None
        tags = getattr(order, "tags", None) if order is not None else None
        if not (tags and any(str(t) == "RTB-LEG:entry" for t in tags)):
            return False
        active_trade = getattr(self.s, "_native_open_trade", None)
        active_cid = _cid(active_trade.get("entry_client_order_id")) if active_trade else None
        if (
            active_cid and cid and active_cid == cid
            and active_trade is not self.corrective_row
        ):
            return False  # normal slice of the current position episode
        self._venue_flat_confirmed = False
        self._capture_episode_stop()
        now = self._event_ms(fill.get("ts_event"), self._now_ms(None))
        commission = _f(fill.get("commission"))
        qty = _f(fill.get("quantity"))
        price = _f(fill.get("price"))
        side = _side(getattr(order, "side", None)) if order is not None else None
        if side is None:
            side = _side(fill.get("order_side"))
        if side is None:
            net = self._venue_net()
            side = "BUY" if net is not None and net > 1e-12 else (
                "SELL" if net is not None and net < -1e-12 else None
            )
        if side is None:
            logger.critical(
                "[native] late entry slice %s has no resolvable side from cache "
                "or normalized event; ignoring", cid,
            )
            return False
        active_episode = bool(
            active_trade is not None
            and (
                active_cid is None
                or cid is None
                or active_cid != cid
            )
            and getattr(self.s, "_current_position", None) is not None
        )
        row = self.corrective_row
        if row is None or row.get("status") != "OPEN":
            trade_counter = int(getattr(self.s, "_native_trade_counter", 0) or 0) + 1
            self.s._native_trade_counter = trade_counter
            row = {
                "id": trade_counter,
                "strategy_name": "native_nautilus",
                "entry_time": fill.get("ts_event"),
                "entry_price": price,
                "entry_intended_price": price,
                "entry_intended_time": fill.get("ts_event"),
                "entry_submit_time": fill.get("ts_event"),
                "entry_submit_price": price,
                "entry_quantity": qty,
                "opening_quantity": qty,
                "entry_fee": commission,
                "entry_side": side,
                "convergence_score": 0,
                "market_mode": "",
                "capital_at_entry": getattr(self.s, "_native_current_equity", None),
                "entry_client_order_id": fill.get("client_order_id"),
                "entry_order_id": fill.get("order_id"),
                "entry_position_id": fill.get("position_id"),
                "position_id": fill.get("position_id"),
                "remaining_quantity": qty,
                "is_partial": False,
                "status": "OPEN",
                "source": "late_entry_slice",
                "accrued_funding": 0.0,
            }
            self.corrective_row = row
            self.corrective_entry_cid = cid
            self.corrective_retry_at_ms = None
            self.corrective_retry_count = 0
            self.corrective_notified = False
            if not active_episode:
                self.s._native_open_trade = row
                self.s._pending_native_exit_reason = "reconcile_stale_fill"
            try:
                self.s._native_ledger.record_trade(row)
            except Exception:
                pass
            for earlier_fill in self.consume_flat_exit_fills(cid):
                self._apply_corrective_fill(earlier_fill)
        else:
            row["entry_quantity"] = _f(row.get("entry_quantity")) + qty
            row["opening_quantity"] = _f(row.get("opening_quantity")) + qty
            row["remaining_quantity"] = _f(row.get("remaining_quantity")) + qty
            row["entry_fee"] = _f(row.get("entry_fee")) + commission
            # Keep VWAP entry price consistent.
            old_qty = _f(row.get("entry_quantity")) - qty
            if old_qty + qty > 0:
                old_px = _f(row.get("entry_price"))
                row["entry_price"] = (old_px * old_qty + price * qty) / (old_qty + qty)
        self._ensure_corrective_close(now, price)
        return True

    def _corrective_desired_qty(self) -> float:
        row = self.corrective_row
        if row is None or row.get("status") != "OPEN":
            return 0.0
        rem = _f(row.get("remaining_quantity"))
        if rem <= 1e-12:
            return 0.0
        net = self._venue_net()
        if net is not None:
            available = abs(net)
            if available <= 1e-12:
                return 0.0
            return min(rem, available)
        return rem

    def _corrective_net(self) -> float:
        row = self.corrective_row
        if row is None:
            return 0.0
        sign = 1.0 if self._row_direction(row) == "LONG" else -1.0
        return sign * self._corrective_desired_qty()

    def _ensure_corrective_close(self, now: float, price: float) -> None:
        # A delayed late-slice fill carries an old exchange timestamp; the
        # submit cooldown must use the current exchange clock so the same
        # corrective close is not sent twice before the first is accepted.
        now = self._now_ms(now)
        row = self.corrective_row
        if row is None or row.get("status") != "OPEN":
            return
        qty_wanted = self._corrective_desired_qty()
        if qty_wanted <= 1e-12:
            return
        if self.corrective_close_ids:
            working = False
            for cid in list(self.corrective_close_ids):
                order = self._order(cid)
                if order is None:
                    continue
                if _order_is_closed(order):
                    self.corrective_close_ids.discard(cid)
                    continue
                if getattr(order, "venue_order_id", None) is not None:
                    working = True
            if working:
                return
            if (
                self.corrective_close_submit_ms is not None
                and float(now) - float(self.corrective_close_submit_ms)
                < _CLOSE_RETRY_BASE_MS - 1e-9
            ):
                return
        other_live = self._open_market_reduce_ids() - set(self.corrective_close_ids)
        for sid in list(self.stale_close_ids):
            if sid in other_live:
                continue
            self.stale_close_ids.discard(sid)
        if other_live:
            return
        if (
            self.corrective_retry_at_ms is not None
            and float(now) < float(self.corrective_retry_at_ms) - 1e-9
        ):
            return
        from nautilus_trader.model.enums import OrderSide

        direction = self._row_direction(row)
        if direction == "LONG":
            side = OrderSide.SELL
        elif direction == "SHORT":
            side = OrderSide.BUY
        else:
            net = self._venue_net()
            if net is not None and abs(net) > 1e-12:
                side = OrderSide.SELL if net > 0 else OrderSide.BUY
            else:
                logger.critical(
                    "[native] late entry corrective close has no resolvable "
                    "direction for row %s; skipping", row.get("id"),
                )
                return
        qty = self.s._safe_native_quantity(qty_wanted)
        if qty is None:
            return
        # A late slice has no stop of its own, so its close never waits for the
        # venue throttle; corrective_retry_at_ms already spaces the retries.
        if not self._request_allowed(
            now, first_uncovered=True, essential=True, new_order=True,
        ):
            self.corrective_retry_at_ms = self._next_request_slot(
                now, first_uncovered=True, essential=True, new_order=True,
            )
            return
        self._record_request(now, new_order=True)
        cid = None
        try:
            order = self.s.order_factory.market(
                instrument_id=self.s._instrument_id,
                order_side=side,
                quantity=qty,
                reduce_only=True,
                tags=["RTB-LEG:reconcile_stale_fill"],
            )
            cid = _cid(order.client_order_id)
            self.s._record_fresh_order_role(order, "exit")
            self.s._record_submitted_client_order_id(order)
            if cid:
                self.corrective_close_ids.add(cid)
            if self.s.submit_order(order) is False:
                raise RuntimeError("corrective close dispatch refused")
            self.corrective_retry_at_ms = None
            self.corrective_close_submit_ms = float(now)
            self.corrective_close_unaccepted = False
        except Exception as exc:
            if cid:
                self.corrective_close_ids.discard(cid)
            logger.critical(
                "[native] late entry slice corrective close failed: %s: %s",
                type(exc).__name__, exc,
            )
            self._corrective_close_terminal_schedule(now, "rejected", str(exc))

    def _service_corrective(self, now: float, price: float) -> None:
        row = self.corrective_row
        if row is None:
            return
        if row.get("status") != "OPEN":
            self.corrective_row = None
            self.corrective_close_ids.clear()
            self.corrective_retry_at_ms = None
            return
        if self._corrective_desired_qty() <= 1e-12:
            self._cancel_corrective_stops(now)
            return
        self._track_corrective_close_acceptance(now)
        self._ensure_corrective_close(now, price)
        self._service_corrective_stop(now, price)

    def on_corrective_filled(self, cid: Any) -> bool:
        text = _cid(cid)
        if text is None or text not in self.corrective_close_ids:
            return False
        self.corrective_close_ids.discard(text)
        if self.corrective_row is not None and self._corrective_desired_qty() <= 1e-12:
            self.corrective_retry_at_ms = None
        return True

    # ── T12: periodic safety net (cached data only, exchange time) ────────
    def _safety_net_state(self) -> Optional[dict[str, Any]]:
        net = self._venue_net()
        if net is None:
            return None
        abs_net = abs(net)
        covers = self._live_cover_qty()
        uncovered = max(abs_net - covers, 0.0)
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        belief_mismatch = False
        if abs_net > 1e-9:
            if not self._truth_tracks_position(pos, trade, net):
                belief_mismatch = True
            else:
                if trade.get("remaining_quantity") is not None:
                    belief_qty = _f(trade.get("remaining_quantity"))
                else:
                    belief_qty = _f(trade.get("opening_quantity")) or _f(
                        trade.get("entry_quantity")
                    )
                if belief_qty <= 1e-12 or abs(belief_qty - abs_net) > 1e-9:
                    belief_mismatch = True
        else:
            if pos is not None:
                belief_mismatch = True
            elif isinstance(trade, dict) and str(trade.get("status") or "OPEN") == "OPEN":
                belief_qty = _f(trade.get("remaining_quantity"))
                if belief_qty <= 1e-12:
                    belief_qty = _f(trade.get("opening_quantity")) or _f(
                        trade.get("entry_quantity")
                    )
                if belief_qty > 1e-12:
                    belief_mismatch = True
        explaining = bool(self._working_entry_orders()) or bool(
            self.has_pending_corrective()
        ) or self._has_live_market_close()
        return {
            "net": net,
            "covers": covers,
            "uncovered": uncovered,
            "belief_mismatch": belief_mismatch,
            "disagree": bool(uncovered > 1e-9 or belief_mismatch),
            "explaining": explaining,
            "belief_flat": pos is None,
        }

    def safety_net_check(self, now_ms: Optional[float] = None) -> None:
        if not self._live():
            return
        now = self._now_ms(now_ms)
        if now <= 0:
            return
        if self._identity_ambiguous():
            self._safety_net_start_ms = None
            self._safety_net_logged = False
            return
        state = self._safety_net_state()
        if state is None:
            return
        ep_state = self._episode_state_now()
        if isinstance(ep_state, dict):
            if self._foreign_position_untouched():
                # A position opened by hand while the bot is flat is not
                # adopted: not protected, not closed, not counted.
                self._safety_net_start_ms = None
                self._safety_net_logged = False
                return
            if (
                ep_state.get("intervened_active")
                and abs(float(state.get("net") or 0.0)) > 1e-9
            ):
                # S24: on an intervened episode protection follows the venue's
                # real side and quantity; it is not a safety-net fault.
                self._safety_net_start_ms = None
                self._safety_net_logged = False
                return
        if not state["disagree"] or state["explaining"]:
            self._safety_net_start_ms = None
            self._safety_net_logged = False
            return
        if (
            abs(float(state.get("net") or 0.0)) <= 1e-9
            and getattr(self.s, "_current_position", None) is not None
            and getattr(self.s, "_pending_native_exit", None) is None
        ):
            settle = getattr(self.s, "_settle_flat_belief_from_venue", None)
            if callable(settle):
                try:
                    if settle(now):
                        self._safety_net_start_ms = None
                        self._safety_net_logged = False
                        return
                except Exception:
                    pass
        if self._safety_net_start_ms is None:
            self._safety_net_start_ms = now
            return
        if now - float(self._safety_net_start_ms) < 1000.0 - 1e-9:
            return
        if (
            abs(float(state.get("net") or 0.0)) <= 1e-9
            and getattr(self.s, "_current_position", None) is not None
            and not self._has_live_market_close()
        ):
            # S24: flat for a second with no close at work; the pending exit
            # can never fill. The strategy is flat with no order alive.
            settle = getattr(self.s, "_settle_flat_belief_from_venue", None)
            if callable(settle):
                try:
                    if settle(now, drop_pending_exit=True):
                        self._safety_net_start_ms = None
                        self._safety_net_logged = False
                        return
                except Exception:
                    pass
        if not self._safety_net_logged:
            self._safety_net_logged = True
            self.safety_net_count += 1
            self.safety_net_last = {
                "ts": now,
                "net": state["net"],
                "covers": state["covers"],
                "uncovered": state["uncovered"],
                "belief_mismatch": state["belief_mismatch"],
                "since": self._safety_net_start_ms,
            }
            logger.critical(
                "[native] safety net: net=%.6f covers=%.6f uncovered=%.6f "
                "belief_mismatch=%s for %.0f ms; starting normal protection",
                state["net"], state["covers"], state["uncovered"],
                state["belief_mismatch"],
                now - float(self._safety_net_start_ms),
            )
        self._safety_net_repair(now, self._safe_last_price_fallback())

    def _safety_net_repair(self, now: float, price: float) -> None:
        net = self._venue_net()
        if net is None or abs(net) <= 1e-9:
            return
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if self._truth_tracks_position(pos, trade, net):
            state = self.classification()
            if state["open_qty"] > 1e-12 and state["uncovered_qty"] > 1e-9:
                self._ensure_stop_cover(now, resize_to_open=True)
            return
        self._protect_untracked_truth(now, price, close_covered=True)

    # ── exception guard for strategy callbacks ────────────────────────────
    def record_fault(self, label: str, exc: BaseException) -> None:
        self.fault_count += 1
        self.faults.append(exc)
        if len(self.faults) > _MAX_RECORDED_FAULTS:
            del self.faults[:-_MAX_RECORDED_FAULTS]
        self.last_fault = {
            "label": str(label),
            "type": type(exc).__name__,
            "message": str(exc),
        }
        if not self.fault_logged:
            self.fault_logged = True
            logger.critical(
                "[native][bracket] live intrabar protection handler failed "
                "(%s: %s: %s); scheduling protective close. Further faults "
                "suppressed for this position.",
                label, type(exc).__name__, exc,
                exc_info=True,
            )
        if self._handling_fault:
            return
        self._handling_fault = True
        try:
            self._fallback_after_fault()
        finally:
            self._handling_fault = False

    def guard(self, label: str, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            self.record_fault(label, exc)
            return None

    def _fallback_after_fault(self) -> None:
        """Self-contained recovery: inspect real venue state from the cache.

        Never calls another owner method (the faulting one may stay patched),
        never trusts ``close_in_flight``/``active_close_ids`` alone, and keeps
        protection acting on later events under the normal spacing schedule.
        """
        try:
            s = self.s
            pos = getattr(s, "_current_position", None)
            trade = getattr(s, "_native_open_trade", None)
            if pos is None or trade is None:
                return
            # Event time from the strategy's own exchange timestamps.
            candidates = []
            for attr in ("_last_trade_ts_ns", "_last_quote_ts_ns", "_last_snapshot_ts_ns"):
                try:
                    value = int(getattr(s, attr, 0) or 0)
                except Exception:
                    value = 0
                if value > 0:
                    candidates.append(value / 1_000_000.0)
            try:
                eval_ms = getattr(s, "_last_eval_ms", None)
                if eval_ms:
                    candidates.append(float(eval_ms))
            except Exception:
                pass
            now = max(candidates) if candidates else 0.0
            # Real venue exposure and alive orders (cache is the source of truth).
            iid = getattr(s, "_instrument_id", None)
            net = None
            try:
                pf = getattr(s, "portfolio", None)
                if pf is not None and iid is not None:
                    net = float(pf.net_position(iid))
            except Exception:
                net = None
            if net is not None and math.isfinite(net):
                open_qty = abs(net)
            else:
                open_qty = _f(trade.get("remaining_quantity")) or _f(
                    trade.get("opening_quantity")
                ) or _f(trade.get("entry_quantity"))
            live_orders = []
            try:
                live_orders = list(s.cache.orders_open(instrument_id=iid) or [])
            except Exception:
                try:
                    live_orders = list(s.cache.orders_open() or [])
                except Exception:
                    live_orders = []
            live_close_ids: set[str] = set()
            working_close_qty = 0.0
            live_stop_qty = 0.0
            for order in live_orders:
                if order is None:
                    continue
                try:
                    if getattr(order, "is_closed", False):
                        continue
                    otype = getattr(
                        getattr(order, "order_type", None), "name",
                        str(getattr(order, "order_type", "") or ""),
                    ).upper()
                    leaves = _f(getattr(order, "leaves_qty", 0.0))
                    if leaves <= 1e-12:
                        continue
                    if otype == "MARKET" and getattr(order, "is_reduce_only", False):
                        cid = _cid(getattr(order, "client_order_id", None))
                        if cid:
                            live_close_ids.add(cid)
                        working_close_qty += leaves
                    elif otype == "STOP_MARKET" or "RTB-LEG:stop_loss" in (
                        getattr(order, "tags", None) or ()
                    ):
                        accepted = bool(getattr(order, "_accepted", False))
                        if not accepted:
                            accepted = getattr(order, "venue_order_id", None) is not None
                        if not accepted:
                            status = getattr(order, "status", None)
                            status_name = getattr(
                                status, "name", str(status or ""),
                            ).upper()
                            accepted = status_name in {
                                "ACCEPTED", "TRIGGERED", "PARTIALLY_FILLED",
                                "PENDING_UPDATE", "PENDING_CANCEL",
                            }
                        if accepted:
                            live_stop_qty += leaves
                        else:
                            # A stop already submitted and waiting for its
                            # acceptance is cover in flight; the fallback must
                            # not stack a second stop of its own on it.
                            live_stop_qty += leaves
                except Exception:
                    continue
            # Repair stale close bookkeeping from what really exists.
            self.active_close_ids = set(live_close_ids)
            self.close_in_flight = bool(live_close_ids) and working_close_qty > 1e-12
            try:
                self.stop_replacement = None
            except Exception:
                pass
            if open_qty <= 1e-12:
                self.pending_stop_exit = None
                self.close_retry_at_ms = None
                return
            if working_close_qty + 1e-9 >= open_qty:
                # A real working close already covers the exposure.
                self.pending_stop_exit = None
                return
            try:
                last_price = float(getattr(s, "_last_trade_price", None) or 0.0)
            except (TypeError, ValueError):
                last_price = 0.0
            if last_price <= 0.0:
                last_price = _f(trade.get("entry_price"))
            sl = getattr(pos, "current_sl", None)
            # Schedule the protective close intent regardless of stale flags.
            if self.pending_stop_exit is None:
                self.pending_stop_exit = {
                    "stop": (float(sl) if sl is not None else None),
                    "ts_event": int(now * 1_000_000.0),
                }
            # Keep a direct fallback stop covering the open quantity when no
            # accepted/executing stop is alive at the venue. Inline primitives
            # only: the faulting owner method may be one of our own helpers.
            stop_needed = max(open_qty - live_stop_qty, 0.0)
            if stop_needed > 1e-9 and sl is not None:
                retry_at = self.stop_retry_at_ms
                stop_due = retry_at is None or now >= float(retry_at) - 1e-9
                recent_stops = [
                    t for t in self.stop_submit_times if 0.0 <= now - t < 1000.0
                ]
                last_stop_at = max(self.stop_submit_times or [now - _STOP_RETRY_SPACING_MS])
                stop_interval_ok = (
                    now - last_stop_at >= _STOP_RETRY_SPACING_MS - 1e-9
                )
                budget_ok = self._request_allowed(
                    now, first_uncovered=True, essential=True, new_order=True,
                )
                if not budget_ok:
                    self.stop_retry_at_ms = self._next_request_slot(
                        now, first_uncovered=True, essential=True, new_order=True,
                    )
                if (
                    stop_due and stop_interval_ok and len(recent_stops) < 4
                    and budget_ok
                ):
                    try:
                        _qty = s._safe_native_quantity(float(stop_needed))
                        if _qty is not None:
                            try:
                                _trigger = s._stop_trigger_price(sl)
                            except Exception:
                                _trigger = sl
                            stop_side = (
                                OrderSide.SELL
                                if getattr(pos, "direction", None) == "LONG"
                                else OrderSide.BUY
                            )
                            _order = s.order_factory.stop_market(
                                instrument_id=iid or getattr(s, "_instrument_id", None),
                                order_side=stop_side,
                                quantity=_qty,
                                trigger_price=_trigger,
                                trigger_type=TriggerType.LAST_PRICE,
                                reduce_only=True,
                                tags=["RTB-LEG:stop_loss"],
                            )
                            stop_cid = _cid(getattr(_order, "client_order_id", None))
                            try:
                                s._record_fresh_order_role(_order, "exit")
                            except Exception:
                                pass
                            if stop_cid:
                                self.stop_ids.add(stop_cid)
                            try:
                                s._record_submitted_client_order_id(_order)
                            except Exception:
                                pass
                            if s.submit_order(_order) is not False:
                                if stop_cid:
                                    s._bracket_sl_id = stop_cid
                                self._record_request(float(now), new_order=True)
                                self.stop_submit_times.append(float(now))
                                if len(self.stop_submit_times) > 32:
                                    self.stop_submit_times = self.stop_submit_times[-32:]
                                self.stop_retry_at_ms = float(now) + _STOP_RETRY_SPACING_MS
                            else:
                                if stop_cid:
                                    self.stop_ids.discard(stop_cid)
                                self.stop_retry_at_ms = float(now) + _STOP_RETRY_SPACING_MS
                    except Exception:
                        self.stop_retry_at_ms = float(now) + _STOP_RETRY_SPACING_MS
            # Direct close dispatch (still spaced) when no stop covers and no
            # close is working.
            recent_closes = [
                t for t in self.close_submit_times if 0.0 <= now - t < 1000.0
            ]
            due = True
            for gate in (self.close_retry_at_ms, self.close_next_allowed_ms):
                if gate is not None and now < float(gate) - 1e-9:
                    due = False
            if live_close_ids:
                due = False
            if recent_closes:
                due = False
                if self.close_retry_at_ms is None:
                    self.close_retry_at_ms = max(recent_closes) + _CLOSE_RETRY_BASE_MS
            stop_covers = live_stop_qty + 1e-9 >= open_qty
            close_budget_ok = self._request_allowed(
                now, first_uncovered=True, essential=True, new_order=True,
            )
            if due and not stop_covers and close_budget_ok:
                try:
                    sent = bool(s._submit_native_exit_raw(
                        ExitSignal(
                            "stop_loss",
                            float(sl) if sl is not None else last_price,
                        ),
                        float(last_price),
                        float(now),
                        cancel_entry=True,
                    ))
                except Exception:
                    sent = False
                if sent:
                    self._record_request(float(now), new_order=True)
                    self.pending_stop_exit = None
                    self.close_in_flight = True
                    self.close_next_allowed_ms = max(
                        float(self.close_next_allowed_ms or 0.0),
                        float(now) + _CLOSE_RETRY_BASE_MS,
                    )
                    self.close_submit_times.append(float(now))
                    if len(self.close_submit_times) > 32:
                        self.close_submit_times = self.close_submit_times[-32:]
                else:
                    self.close_retry_at_ms = max(
                        float(self.close_retry_at_ms or 0.0),
                        float(now) + _CLOSE_RETRY_BASE_MS,
                    )
            if not stop_covers and self.stop_retry_at_ms is None:
                self.stop_retry_at_ms = float(now) + _STOP_RETRY_SPACING_MS
        except Exception:
            pass
