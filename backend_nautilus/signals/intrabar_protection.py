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
from typing import Any, Optional

from nautilus_trader.model.enums import OrderSide, TriggerType
from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.utils.logger import get_logger

logger = get_logger("signals.yaml_signal_strategy")

_MAX_STOP_RETRIES = 3
_STOP_RETRY_SPACING_MS = 1000.0
_CLOSE_RETRY_BASE_MS = 1000.0
_CLOSE_RETRY_MAX_MS = 30000.0
_CLOSE_UNCOVERED_MAX_MS = 2000.0
_MAX_CLOSES_PER_SECOND = 3
_MAX_EXIT_REJECTION_RETRIES = 3
_MAX_RECORDED_FAULTS = 10


def _cid(value: Any) -> Optional[str]:
    if value is None:
        return None
    if hasattr(value, "value"):
        value = value.value
    text = str(value)
    if text.startswith("ClientOrderId('") and text.endswith("')"):
        return text[len("ClientOrderId('"):-2]
    return text or None


def _f(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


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
        self.corrective_retry_at_ms: Optional[float] = None
        self.corrective_retry_count = 0
        self.corrective_notified = False
        # Episode identity: protection state belongs to one entry order.
        self.episode_entry_cid: Optional[str] = None
        self.episode_intended_qty = 0.0
        self.stop_beyond_rejected = False
        self.close_rejection_base_ms: Optional[float] = None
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

    def _order(self, cid: Any):
        try:
            return self.s._cached_order(cid)
        except Exception:
            return None

    def _order_text(self, order: Any) -> Optional[str]:
        return _cid(getattr(order, "client_order_id", None)) if order is not None else None

    def _live(self) -> bool:
        try:
            return bool(self.s._live_intrabar_protection_active())
        except Exception:
            return False

    def _venue_net(self) -> Optional[float]:
        iid = getattr(self.s, "_instrument_id", None)
        pf = getattr(self.s, "portfolio", None)
        if iid is None or pf is None:
            return None
        try:
            value = float(pf.net_position(iid))
        except Exception:
            return None
        return value if math.isfinite(value) else None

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
        entry_side = str(row.get("entry_side") or "").upper()
        direction = getattr(getattr(self.s, "_current_position", None), "direction", None)
        same_side = (
            (entry_side in ("BUY", "LONG") and direction == "LONG")
            or (entry_side in ("SELL", "SHORT") and direction == "SHORT")
        )
        return amt if same_side else 0.0

    def _open_qty(self, trade: Optional[dict] = None) -> float:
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
        return value / 1_000_000.0 if value > 1e13 else value

    def _now_ms(self, supplied: Optional[float] = None) -> float:
        if supplied is not None:
            try:
                value = float(supplied)
                if math.isfinite(value) and value > 0:
                    return value
            except (TypeError, ValueError):
                pass
        try:
            value = float(self.s._intrabar_event_now_ms())
            if math.isfinite(value) and value > 0:
                return value
        except Exception:
            pass
        return 0.0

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
        self.s._bracket_sl_id = value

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
        stop_ids = set(self.stop_ids)
        primary = _cid(getattr(self.s, "_bracket_sl_id", None))
        if primary:
            stop_ids.add(primary)
        executing_stops = []
        accepted_stops = []
        pending_stops = []
        for oid in sorted(stop_ids):
            order = self._order(oid)
            if order is None:
                continue
            try:
                if getattr(order, "is_closed", False):
                    continue
            except Exception:
                continue
            try:
                leaves = float(getattr(order, "leaves_qty", 0.0) or 0.0)
            except (TypeError, ValueError):
                leaves = 0.0
            if not math.isfinite(leaves) or leaves <= eps:
                continue
            entry = {
                "client_order_id": oid,
                "leaves_qty": leaves,
                "order": order,
                "pending_cancel": bool(getattr(order, "is_pending_cancel", False)),
            }
            if self._executing(order):
                executing_stops.append(entry)
            elif self._accepted(order):
                accepted_stops.append(entry)
            else:
                pending_stops.append(entry)

        close_in_flight = False
        close_qty = 0.0
        pending_exit = getattr(self.s, "_pending_native_exit", None)
        # Any tracked dispatched close order that is still working is in flight.
        working_close_ids: list[str] = []
        for cid in list(self.active_close_ids):
            order = self._order(cid)
            if order is None:
                continue
            try:
                if getattr(order, "is_closed", False):
                    continue
            except Exception:
                continue
            working_close_ids.append(cid)
        if working_close_ids:
            close_in_flight = True
            close_qty = open_qty
            if isinstance(pending_exit, dict):
                recorded = pending_exit.get("quantity")
                if recorded is not None:
                    try:
                        q = float(recorded)
                        if math.isfinite(q) and q > eps:
                            close_qty = min(open_qty, q)
                    except (TypeError, ValueError):
                        pass
        elif (
            isinstance(pending_exit, dict)
            and pending_exit.get("source") != "bracket_fill"
            and not pending_exit.get("_dispatch_rejected", False)
            and self.close_in_flight
        ):
            close_in_flight = True
            recorded_qty = pending_exit.get("quantity")
            try:
                q = float(recorded_qty) if recorded_qty is not None else 0.0
            except (TypeError, ValueError):
                q = 0.0
            close_qty = min(open_qty, q) if math.isfinite(q) and q > eps else open_qty

        executing_qty = sum(item["leaves_qty"] for item in executing_stops)
        accepted_qty = sum(item["leaves_qty"] for item in accepted_stops)
        covered_qty = close_qty + executing_qty + accepted_qty
        uncovered_qty = max(open_qty - covered_qty, 0.0)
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
            "executing_qty": executing_qty,
            "accepted_qty": accepted_qty,
            "covered_qty": covered_qty,
            "uncovered_qty": uncovered_qty,
        }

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
        # Late-entry corrective close (base position already flat or alongside
        # a newer position episode).
        self.service_corrective(now, price)
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            # Still allow queued close retries if the venue position exists.
            if pos is None and self.pending_stop_exit is None:
                self.pending_protection = None
                return
            if pos is None:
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
        direction = getattr(pos, "direction", None)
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
        if not self._stop_passed(direction, sl, float(last_price)):
            return
        self.pending_protection = None
        self.schedule_stop_close(sl, last_ts or int(now * 1_000_000))
        # The first close of an episode is immediate; otherwise the scheduled
        # close waits for its exchange-time slot.
        if self._close_due(now):
            self._dispatch_scheduled_close(now, float(last_price))

    def schedule_stop_close(self, stop: Any, ts_event: int = 0) -> None:
        if self.pending_stop_exit is None:
            self.pending_stop_exit = {
                "stop": self._trigger_float(stop),
                "ts_event": int(ts_event or 0),
            }
        else:
            # Keep the earliest scheduled stop close; refresh the level if set.
            if self.pending_stop_exit.get("stop") is None:
                self.pending_stop_exit["stop"] = self._trigger_float(stop)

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
        signal = ExitSignal("stop_loss", stop)
        exit_price = price if price and price > 0 else self._safe_last_price_fallback()
        sent = self._request_close_impl(
            signal, float(exit_price), now, cancel_entry=True, from_stop=True,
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
        cover = state["executing_qty"] + sum(
            item["leaves_qty"] for item in state["accepted_stops"]
            if not item.get("pending_cancel")
        )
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
        force_now = False
        if source == "quote":
            force_now = self._maybe_retry_stop_on_safe_quote(now, bid, ask)
        state = self.classification()
        if state["open_qty"] <= 1e-12:
            self.stop_retry_at_ms = None
            return
        stop_cover = state["executing_qty"] + sum(
            item["leaves_qty"] for item in state["accepted_stops"]
            if not item.get("pending_cancel")
        )
        if stop_cover + 1e-9 >= state["open_qty"]:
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
            need_total = max(
                state["open_qty"]
                - state["close_in_flight_qty"]
                - state["executing_qty"]
                - state["accepted_qty"],
                0.0,
            )
            if need_total > 1e-9 and not state["dispatched_close_covers_open"]:
                pending = self._make_pending_protection(
                    trade, intended_qty=need_total,
                )
                pending["stage"] = "waiting"
                self.pending_protection = pending
                self._submit_stop_for_pending(
                    pending, now, ignore_passed=True, ignore_close=force_now,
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
    ) -> Optional[str]:
        from nautilus_trader.model.enums import OrderSide  # noqa: F401

        qty = self.s._safe_native_quantity(
            float(quantity) if not hasattr(quantity, "as_double") else quantity
        )
        if qty is None:
            return None
        cid = None
        try:
            order = self.s.order_factory.stop_market(
                instrument_id=self.s._instrument_id,
                order_side=side,
                quantity=qty,
                trigger_price=trigger_price,
                trigger_type=TriggerType.LAST_PRICE,
                reduce_only=True,
                tags=["RTB-LEG:stop_loss"],
            )
            self.s._record_fresh_order_role(order, "exit")
            cid = _cid(order.client_order_id)
            if cid:
                self.stop_ids.add(cid)
                self.expected_stop_cancels.discard(cid)
            if replacement_for is not None and cid:
                old_cid = _cid(getattr(replacement_for, "client_order_id", None))
                pending_record = {
                    "client_order_id": cid,
                    "target_quantity": float(qty),
                    "old_order_id": str(old_cid),
                }
                self.stop_replacement = pending_record
            self.s._record_submitted_client_order_id(order)
            if self.s.submit_order(order) is False:
                raise RuntimeError("STOP_MARKET dispatch refused")
            if replacement_for is None and cid:
                self.s._bracket_sl_id = cid
            submitted_at = self._now_ms(now_ms)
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
            handled = False
            if self._live():
                handled = self._stop_failure(
                    self._now_ms(None),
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

    def _submit_replacement_stop(self, base_order: Any, desired_qty: float) -> bool:
        if self._executing(base_order):
            return True
        _now = self._now_ms(None)
        if not self._stop_burst_allowed(_now):
            self._defer_stop_for_burst(_now)
            return True
        side = getattr(base_order, "side", None)
        trigger = getattr(base_order, "trigger_price", None)
        if side is None or trigger is None:
            return False
        try:
            base_leaves = float(getattr(base_order, "leaves_qty", 0.0) or 0.0)
        except (TypeError, ValueError):
            base_leaves = 0.0
        if base_leaves > float(desired_qty) + 1e-9:
            self.last_shrink_submit_ms = self._now_ms(None)
        cid = self._submit_stop_order(
            side, desired_qty, trigger, replacement_for=base_order, now_ms=_now,
        )
        if cid:
            logger.info(
                "[native][bracket] stop replacement %s submitted for %s (old stays until accepted)",
                cid, base_order.client_order_id,
            )
            return True
        return False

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
            if self._submit_replacement_stop(chosen["order"], desired) and bypassing_retry:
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
        cid = getattr(order, "client_order_id", None)
        if cid is None:
            return
        qty = self.s._safe_native_quantity(float(total_qty))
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
        if qty is None:
            self.pending_protection = None
            self.schedule_stop_close(sl, int(now * 1_000_000))
            if self._close_due(now):
                self._dispatch_scheduled_close(now, self._safe_last_price_fallback())
            return
        trigger = self._trigger_price(sl)
        if trigger is None:
            return
        # Re-check stop passed from the fill onward before submitting.
        fill = pending.get("fill") or {}
        fill_ts = int(fill.get("ts_event") or 0)
        last_price = getattr(self.s, "_last_trade_price", None)
        last_ts = int(getattr(self.s, "_last_trade_ts_ns", 0) or 0)
        if not ignore_passed and last_price is not None and (
            not fill_ts or not last_ts or last_ts >= fill_ts
        ) and self._stop_passed(getattr(pos, "direction", None), sl, float(last_price)):
            self.pending_protection = None
            self.schedule_stop_close(sl, last_ts or int(now * 1_000_000))
            if self._close_due(now):
                self._dispatch_scheduled_close(now, float(last_price))
            return
        exit_side = OrderSide.SELL if getattr(pos, "direction", None) == "LONG" else OrderSide.BUY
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
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return
        fill = dict(fill or {})
        fill_ts = int(fill.get("ts_event") or 0)
        now = self._now_ms(fill_ts / 1_000_000.0 if fill_ts > 0 else None)
        entry_cid = _cid(trade.get("entry_client_order_id"))
        if entry_cid and self.episode_entry_cid != entry_cid:
            # A new position episode starts with this entry order; keep any
            # pending corrective state of an older entry separate.
            self.reset()
            self.episode_entry_cid = entry_cid
        elif entry_cid and not self.episode_entry_cid:
            self.episode_entry_cid = entry_cid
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
            if fill_price > 0 and self._stop_passed(direction, sl, fill_price):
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
    def on_stop_accepted(self, cid: Any) -> bool:
        text = _cid(cid)
        if not text or not self._live():
            return False
        if text not in self.stop_ids and text != _cid(getattr(self.s, "_bracket_sl_id", None)):
            rep = self.stop_replacement
            if not (isinstance(rep, dict) and text == str(rep.get("client_order_id"))):
                return False
        now = self._now_ms(None)
        order = self._order(text)
        # Replacement acceptance?
        rep = self.stop_replacement
        if isinstance(rep, dict) and text == str(rep.get("client_order_id")):
            self.stop_replacement = None
            self.stop_ids.add(text)
            self.s._bracket_sl_id = order.client_order_id if order is not None else text
            self._on_replacement_accepted(text, order, rep, now)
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
            if order is not None and not getattr(order, "is_closed", False):
                self._cancel_stop(order)
            return True
        if state["dispatched_close_covers_open"]:
            # A working close already covers the position; cancel the redundant
            # untriggered stop rather than arming a second exit. A merely
            # scheduled close waiting for its retry slot does not cancel a stop.
            if order is not None and not getattr(order, "is_closed", False):
                self._cancel_stop(order)
            self.s._bracket_sl_id = None
            return True
        self._reset_stop_retry()
        if order is not None and text != _cid(getattr(self.s, "_bracket_sl_id", None)):
            self.s._bracket_sl_id = order.client_order_id
        self._extend_close_retry_when_covered()
        pending_total = self.s._limit_pending_bracket_totals.pop(
            getattr(order, "client_order_id", None), None
        )
        if pending_total is not None and order is not None:
            try:
                target = float(pending_total)
                if abs(target - float(order.quantity)) > 1e-9:
                    self._ensure_stop_cover(now, resize_to_open=True, resize_basis=target)
            except Exception:
                pass
        # First accepted stop arms the one target set for this position.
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
                if self._executing(order):
                    continue
                if not getattr(order, "is_pending_cancel", False):
                    self._cancel_stop(order)
            desired_changed = desired > 1e-9 and abs(desired - new_qty) > 1e-9
            if (
                desired_changed
                and desired < new_qty - 1e-9
                and (new_qty - desired) > new_qty * 0.05 + 1e-9
                and self._shrink_burst_allowed(now)
            ):
                self.stop_queued_target = desired
                # Schedule a shrink replacement after this acceptance.
                self._submit_replacement_stop(new_order, desired)
                self.stop_queued_target = None
            elif desired_changed and desired > new_qty + 1e-9:
                self._submit_replacement_stop(new_order, desired)
            return
        # Growth raced acceptance: keep older stops until the next replacement
        # covers the full needed quantity.
        if desired > 0 and need_without_new + 1e-9 < new_qty:
            return
        if need_without_new > new_qty + 1e-9:
            self._submit_replacement_stop(new_order, need_without_new)

    def on_stop_terminal(
        self, cid: Any, kind: str, ts_event: Any = None, reason: Any = None,
    ) -> bool:
        text = _cid(cid)
        if not text or not self._live():
            return False
        now = self._event_ms(ts_event, self._now_ms(None))
        # Our own cancel confirmation is never a lost stop.
        if text in self.expected_stop_cancels:
            self.expected_stop_cancels.discard(text)
            self.stop_ids.discard(text)
            if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                # Promote another live stop if one exists.
                remaining = [
                    oid for oid in self.stop_ids
                    if (lambda o: o is not None and not getattr(o, "is_closed", False))(self._order(oid))
                ]
                self.s._bracket_sl_id = remaining[-1] if remaining else None
            return True
        if text not in self.stop_ids and text != _cid(getattr(self.s, "_bracket_sl_id", None)):
            rep = self.stop_replacement
            if not (isinstance(rep, dict) and text == str(rep.get("client_order_id"))):
                return False
        # A reject with -2021 means price already beyond the stop: scheduled
        # close, never a retry storm.
        reason_text = str(reason or "")
        lower_reason = reason_text.lower()
        is_2021 = (
            kind in ("rejected", "denied")
            and (
                "-2021" in reason_text
                or "would immediately trigger" in lower_reason
                or "was in the market" in lower_reason
            )
        )
        rep = self.stop_replacement
        if isinstance(rep, dict) and text == str(rep.get("client_order_id")):
            self.stop_replacement = None
            self.stop_ids.discard(text)
            if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                self.s._bracket_sl_id = None
            if is_2021:
                self.stop_beyond_rejected = True
                pos = getattr(self.s, "_current_position", None)
                sl = getattr(pos, "current_sl", None)
                if sl is not None:
                    self._queue_stop_retry_after_2021(now, trade=getattr(self.s, "_native_open_trade", None))
                    self._schedule_and_try_close(sl, now)
                return True
            # Replacement rejected: old accepted stop stays; retry under the
            # stop failure schedule.
            self._stop_failure(now, f"stop replacement {text} {kind}")
            return True
        # A primary / initial stop terminal event.
        self.stop_ids.discard(text)
        if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
            self.s._bracket_sl_id = None
        # An older stop died while a replacement is still in flight: that
        # replacement owns the cover; never stack another stop on top of it.
        if isinstance(rep, dict) and rep.get("client_order_id") is not None:
            rep_order = self._order(rep.get("client_order_id"))
            if rep_order is not None and not getattr(rep_order, "is_closed", False):
                return True
            self.stop_replacement = None
        if is_2021:
            self.stop_beyond_rejected = True
            pos = getattr(self.s, "_current_position", None)
            sl = getattr(pos, "current_sl", None)
            if sl is not None:
                self.pending_protection = None
                self._queue_stop_retry_after_2021(now, trade=getattr(self.s, "_native_open_trade", None))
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
        # A stop lost while a close retry waits is still replaced under the
        # stop retry spacing (not only at the next close retry).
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
        text = _cid(cid)
        if not text or not self._live():
            return False
        order_ev = self._order(text)
        tags = getattr(order_ev, "tags", None) or () if order_ev is not None else ()
        is_stop_tag = "RTB-LEG:stop_loss" in tags
        pos_now = getattr(self.s, "_current_position", None)
        open_now = self._open_qty(getattr(self.s, "_native_open_trade", None))
        if is_stop_tag and (pos_now is None or open_now <= 1e-12):
            if order_ev is not None and not getattr(order_ev, "is_closed", False):
                self._cancel_stop(order_ev)
            self.stop_ids.discard(text)
            if _cid(getattr(self.s, "_bracket_sl_id", None)) == text:
                self.s._bracket_sl_id = None
            return True
        if text in self.stop_ids or text == _cid(getattr(self.s, "_bracket_sl_id", None)):
            return self.on_stop_accepted(cid)
        rep = self.stop_replacement
        if isinstance(rep, dict) and text == str(rep.get("client_order_id")):
            return self.on_stop_accepted(cid)
        # Close order accepted: keep tracking the live close id.
        if text in self.active_close_ids or text in self.corrective_close_ids:
            return True
        pending = getattr(self.s, "_pending_native_exit", None)
        if isinstance(pending, dict) and pending.get("source") != "bracket_fill":
            order = self._order(text)
            try:
                otype = getattr(getattr(order, "order_type", None), "name",
                                str(getattr(order, "order_type", ""))).upper()
            except Exception:
                otype = ""
            if order is not None and otype == "MARKET" and getattr(order, "is_reduce_only", False):
                self.active_close_ids.add(text)
                return True
        if self._is_protection_target_cid(text):
            order = self._order(text)
            if order is not None:
                tag = " ".join(str(t) for t in (getattr(order, "tags", None) or ()))
                for leg in (1, 2):
                    if f"take_profit_{leg}" in tag:
                        attr = f"_bracket_tp{leg}_id"
                        setattr(self.s, attr, order.client_order_id)
                        pending_total = self.s._limit_pending_bracket_totals.pop(
                            order.client_order_id, None,
                        )
                        if pending_total is not None:
                            self.apply_target_total(order, float(pending_total))
                        return True
            return True
        return False

    def on_order_event(
        self, kind: str, cid: Any, reason: Any = None, ts_event: Any = None,
        *, due_post_only: bool = False,
    ) -> bool:
        text = _cid(cid)
        if not text or not self._live():
            return False
        if self._is_entry_cid(text):
            return False
        if (
            text in self.stop_ids
            or text == _cid(getattr(self.s, "_bracket_sl_id", None))
            or (
                isinstance(self.stop_replacement, dict)
                and text == str(self.stop_replacement.get("client_order_id"))
            )
            or text in self.expected_stop_cancels
        ):
            return self.on_stop_terminal(text, kind, ts_event, reason)
        if text in self.corrective_close_ids or text in self.active_close_ids:
            return self.on_close_terminal(kind, text, reason, ts_event)
        if self._is_protection_target_cid(text):
            if due_post_only:
                return False
            order = self._order(text)
            if order is None or getattr(order, "is_closed", False):
                for attr in ("_bracket_tp1_id", "_bracket_tp2_id"):
                    if _cid(getattr(self.s, attr, None)) == text:
                        setattr(self.s, attr, None)
            return True
        pending_entry = getattr(self.s, "_pending_native_entry", None)
        if isinstance(pending_entry, dict) and _cid(pending_entry.get("client_order_id")) != text:
            pass
        return self.on_close_terminal(kind, text, reason, ts_event)

    def on_cancel_rejected_event(self, cid: Any, event: Any = None) -> bool:
        text = _cid(cid)
        if not text or not self._live():
            return False
        if (
            text in self.stop_ids
            or text == _cid(getattr(self.s, "_bracket_sl_id", None))
            or text in self.expected_stop_cancels
        ):
            self.expected_stop_cancels.discard(text)
            order = self._order(text)
            if order is not None and not getattr(order, "is_closed", False):
                if self._executing(order):
                    return True
                self._cancel_stop(order)
            return True
        if self._is_protection_target_cid(text):
            order = self._order(text)
            if order is not None and not getattr(order, "is_closed", False):
                self._cancel_target(order)
            return True
        return False

    def on_order_modify_rejected_event(self, cid: Any, event: Any = None) -> bool:
        text = _cid(cid)
        if not text or not self._live():
            return False
        if (
            text in self.stop_ids
            or text == _cid(getattr(self.s, "_bracket_sl_id", None))
        ):
            # Live intrabar stops replace instead of modifying; a rejected
            # modify still leaves the accepted stop protecting the position.
            return True
        if self._is_protection_target_cid(text):
            return True
        return False

    def _on_close_rejection_event(self, kind: str, reason: Any, ts_event: Any = None) -> bool:
        now = self._event_ms(ts_event, self._now_ms(None))
        self._close_terminal_schedule(now, kind, reason, restore_stop=True)
        return True

    def on_order_filled_event(self, fill: dict) -> None:
        if not self._live():
            return
        cid = _cid(fill.get("client_order_id"))
        if cid and cid in self.corrective_close_ids:
            order = self._order(cid)
            if order is None or getattr(order, "is_closed", False):
                self.corrective_close_ids.discard(cid)
                if self.corrective_row is None or self._corrective_desired_qty() <= 1e-12:
                    self.corrective_retry_at_ms = None
        if cid and cid in self.active_close_ids:
            order = self._order(cid)
            if order is None or getattr(order, "is_closed", False):
                self.active_close_ids.discard(cid)
                if not self.active_close_ids:
                    self.close_in_flight = False
                    trade = getattr(self.s, "_native_open_trade", None)
                    if self._open_qty(trade) > 1e-12:
                        # The dispatched close completed (possibly only its
                        # original quantity while a late slice added exposure):
                        # it was not rejected, so the continuation for the
                        # remaining excess starts a fresh immediate episode.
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
        try:
            if getattr(order, "is_closed", False):
                return False
        except Exception:
            return False
        if self._executing(order) and getattr(self.s, "_current_position", None) is not None:
            # Never touch a stop that is executing (protecting).
            return False
        cid = _cid(order.client_order_id)
        if cid:
            self.expected_stop_cancels.add(cid)
        if getattr(order, "is_pending_cancel", False):
            return True
        try:
            ok = self.s._cancel_routine_bracket_order(order)
        except Exception:
            ok = False
        if not ok and cid:
            self.expected_stop_cancels.discard(cid)
        return bool(ok)

    def _cancel_target(self, order: Any, tp_attr: Optional[str] = None) -> bool:
        if order is None:
            return False
        try:
            if getattr(order, "is_closed", False):
                return False
        except Exception:
            return False
        if getattr(order, "is_pending_cancel", False):
            return True
        cid = _cid(order.client_order_id)
        if cid:
            self.expected_target_cancels.add(cid)
        try:
            ok = self.s._cancel_routine_bracket_order(order)
        except Exception:
            ok = False
        if not ok and cid:
            self.expected_target_cancels.discard(cid)
        return bool(ok)

    def cancel_brackets(self, exclude_cid: Any = None) -> None:
        if not self._live():
            return
        exclude = _cid(exclude_cid) if exclude_cid is not None else None
        position_open = getattr(self.s, "_current_position", None) is not None
        ids = set(self.stop_ids)
        primary = _cid(getattr(self.s, "_bracket_sl_id", None))
        if primary:
            ids.add(primary)
        for oid in sorted(ids):
            if oid == exclude:
                continue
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

    def apply_target_total(self, order: Any, total_qty: float) -> None:
        """Apply a recorded target resize total through the owner target path."""
        if not self._live() or order is None:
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
        )

    def _target_leg_order(self, leg: int) -> Optional[Any]:
        attr = f"_bracket_tp{leg}_id"
        cid = getattr(self.s, attr, None)
        order = self._order(cid) if cid is not None else None
        if order is not None and not getattr(order, "is_closed", False):
            return order
        found = self._find_open_target(leg)
        if found is not None:
            setattr(self.s, attr, found.client_order_id)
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
        state = self.classification()
        if state["open_qty"] <= 1e-12:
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
        allow_new = not self.targets_armed
        self._apply_target_leg(
            1, tp1_order, tp1_leaves_val, tp1_level, exit_side, inst, post_only,
            allow_new=allow_new,
        )
        if partial and tp2_level is not None:
            self._apply_target_leg(
                2, self._target_leg_order(2), tp2_leaves_val, tp2_level,
                exit_side, inst, post_only, allow_new=allow_new,
            )

    def _target_order_is_canceling(self, order: Any) -> bool:
        if order is None:
            return False
        if getattr(order, "is_pending_cancel", False):
            return True
        cid = _cid(getattr(order, "client_order_id", None))
        if cid and cid in self.expected_target_cancels:
            return True
        if cid and cid in getattr(self.s, "_native_routine_cancel_ids", set()):
            return True
        return False

    def _other_target_leaves(self, leg: int, order: Any) -> float:
        other_leg = 2 if leg == 1 else 1
        other = self._target_leg_order(other_leg)
        if other is None or other is order:
            return 0.0
        if getattr(other, "is_closed", False):
            return 0.0
        return max(_f(getattr(other, "leaves_qty", 0.0)), 0.0)

    def _apply_target_leg(
        self, leg: int, order: Optional[Any], desired_leaves: Any,
        level: Any, side: Any, inst: Any, post_only: bool,
        *, allow_new: bool = True,
    ) -> None:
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
        if open_qty > 0.0:
            other_leaves = self._other_target_leaves(leg, order)
            desired = min(desired, max(open_qty - other_leaves, 0.0))
        attr = f"_bracket_tp{leg}_id"
        if order is not None and not getattr(order, "is_closed", False):
            if self._target_order_is_canceling(order):
                return
            current = _f(getattr(order, "leaves_qty", 0.0))
            if desired <= 1e-9:
                if desired_raw <= 1e-9 or open_qty > 0.0:
                    self._cancel_target(order, attr)
                return
            qty_des = self.s._safe_native_quantity(desired)
            if qty_des is None:
                # Sub-minimum calculated size: keep the live working order
                # rather than cancelling or resizing it to an invalid qty.
                return
            desired = float(qty_des)
            if abs(current - desired) <= 1e-9:
                return
            filled = _f(getattr(order, "filled_qty", 0.0))
            total = self.s._safe_native_quantity(filled + desired)
            if total is None:
                return
            if getattr(order, "venue_order_id", None) is None or getattr(order, "is_pending_update", False):
                self.s._limit_pending_bracket_totals[order.client_order_id] = total
                return
            try:
                self.s.modify_order(order, quantity=total)
            except Exception as exc:
                logger.warning(
                    "[native][bracket] TP%d resize modify failed: %s: %s",
                    leg, type(exc).__name__, exc,
                )
            return
        if desired <= 1e-9 or not allow_new:
            return
        qty = self.s._safe_native_quantity(desired)
        if qty is None:
            return
        self.targets_armed = True
        price = inst.make_price(float(level)) if inst is not None else level
        try:
            order = self.s.order_factory.limit(
                instrument_id=self.s._instrument_id,
                order_side=side,
                quantity=qty,
                price=price,
                reduce_only=True,
                tags=[f"RTB-LEG:take_profit_{leg}"],
                **({"post_only": True} if post_only else {}),
            )
            self.s._record_fresh_order_role(order, "exit")
            setattr(self.s, attr, order.client_order_id)
            self.s._record_submitted_client_order_id(order)
            self.s.submit_order(order)
        except Exception as exc:
            if _cid(getattr(self.s, attr, None)) == _cid(getattr(order, "client_order_id", None)):
                setattr(self.s, attr, None)
            logger.critical(
                "[native][bracket] TP%d submit failed: %s: %s; position protection incomplete",
                leg, type(exc).__name__, exc,
            )

    # ── close scheduling / dispatch ───────────────────────────────────────
    def request_close(
        self, exit_signal: ExitSignal, price: float, now_ms: float, *,
        cancel_entry: bool = True,
    ) -> bool:
        if not self._live():
            return bool(self.s._submit_native_exit_raw(
                exit_signal, price, now_ms, cancel_entry=cancel_entry,
            ))
        return self._request_close_impl(
            exit_signal, price, now_ms, cancel_entry=cancel_entry,
        )

    def _request_close_impl(
        self, exit_signal: ExitSignal, price: float, now_ms: float, *,
        cancel_entry: bool = True, from_stop: bool = False,
    ) -> bool:
        pos = getattr(self.s, "_current_position", None)
        trade = getattr(self.s, "_native_open_trade", None)
        if pos is None or trade is None:
            return False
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
                    }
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
                }
            return False
        before = self._open_market_reduce_ids()
        self._dispatching_close = True
        try:
            if cancel_entry:
                sent = bool(self.s._submit_native_exit(
                    exit_signal, float(price), float(now),
                ))
            else:
                sent = bool(self.s._submit_native_exit(
                    exit_signal, float(price), float(now), cancel_entry=False,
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
        try:
            orders = cache.orders_open(instrument_id=getattr(self.s, "_instrument_id", None))
        except Exception:
            try:
                orders = cache.orders_open()
            except Exception:
                return out
        for order in orders or []:
            try:
                otype = getattr(getattr(order, "order_type", None), "name",
                                str(getattr(order, "order_type", ""))).upper()
                if otype == "MARKET" and getattr(order, "is_reduce_only", False):
                    cid = _cid(getattr(order, "client_order_id", None))
                    if cid:
                        out.add(cid)
            except Exception:
                continue
        return out

    def on_close_terminal(
        self, kind: str, cid: Any, reason: Any = None, ts_event: Any = None,
    ) -> bool:
        text = _cid(cid)
        if not self._live():
            return False
        if text is not None and text in self.stale_close_ids:
            self.stale_close_ids.discard(text)
            return True
        is_corrective = text is not None and text in self.corrective_close_ids
        is_active = text is not None and text in self.active_close_ids
        pending = getattr(self.s, "_pending_native_exit", None)
        pending_cid = _cid(pending.get("exit_client_order_id")) if isinstance(pending, dict) else None
        matches_pending = (
            isinstance(pending, dict)
            and pending.get("source") != "bracket_fill"
            and (pending_cid == text or (pending_cid is None and self.close_in_flight))
        )
        if not (is_corrective or is_active or matches_pending):
            return False
        now = self._event_ms(ts_event, self._now_ms(None))
        if is_corrective:
            self.corrective_close_ids.discard(text)
            self._corrective_close_terminal_schedule(now, kind, reason)
            return True
        if text in self.active_close_ids:
            self.active_close_ids.discard(text)
        # Flat / harmless rejection (e.g. accepted stop already flattened).
        open_qty = self._open_qty(getattr(self.s, "_native_open_trade", None))
        pos = getattr(self.s, "_current_position", None)
        if pos is None or open_qty <= 1e-12:
            self.close_in_flight = False if not self.active_close_ids else self.close_in_flight
            return True
        if self.active_close_ids:
            # Another close order is still working; do not schedule a duplicate.
            return True
        self.close_in_flight = False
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

    def _apply_corrective_fill(self, fill: dict) -> bool:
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
        row["exit_reason"] = "reconcile_stale_fill"
        remaining = max(entry_qty - new_exit_qty, 0.0)
        row["remaining_quantity"] = remaining
        active_trade = getattr(self.s, "_native_open_trade", None)
        separate_from_active = (
            active_trade is not row
            and getattr(self.s, "_current_position", None) is not None
        )
        if not separate_from_active:
            self.s._pending_native_exit_reason = "reconcile_stale_fill"
            return True
        # The active position episode owns _native_open_trade; this row is a
        # late slice of an older entry booked on its own and closed here.
        sign = (
            1.0 if str(row.get("entry_side") or "").upper() in ("BUY", "LONG")
            else -1.0
        )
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
            row["exit_source"] = "late_entry_corrective_close"
            self.corrective_close_ids.clear()
            self.corrective_retry_at_ms = None
            self.corrective_retry_count = 0
            self.corrective_notified = False
            self.corrective_row = None
            self.corrective_entry_cid = None
        return True

    def on_corrective_close_fill(self, fill: dict) -> bool:
        if not self._live():
            return False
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
        row = self.corrective_row
        if row is None or row.get("status") != "OPEN":
            return False
        return self._apply_corrective_fill(fill)

    def is_corrective_close_cid(self, cid: Any) -> bool:
        text = _cid(cid)
        return bool(text and text in self.corrective_close_ids)

    def reset(self) -> None:
        self.stop_ids = set()
        self.expected_stop_cancels = set()
        self.pending_protection = None
        self.stop_replacement = None
        self.stop_queued_target = None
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
        self.close_rejection_base_ms = None
        self.stop_beyond_rejected = False
        self.episode_entry_cid = None
        self.episode_intended_qty = 0.0
        self.fault_logged = False

    def on_position_closed(self) -> None:
        if not self._live():
            return
        # Cancel any still-working protection/target/close order that is not
        # already canceling; once flat nothing may stay active.
        self.cancel_brackets()
        for cid in list(self.active_close_ids):
            order = self._order(cid)
            if order is not None and not getattr(order, "is_closed", False):
                self.stale_close_ids.add(cid)
                if not getattr(order, "is_pending_cancel", False):
                    try:
                        self.s._cancel_routine_bracket_order(order)
                    except Exception:
                        pass
        if self.corrective_row is not None and self.corrective_row.get("status") == "CLOSED":
            self.corrective_row = None
            self.corrective_close_ids.clear()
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
            "[native] on_stop during a bracket fill (%s): cancelling protective orders "
            "and closing the remainder.", pending.get("reason"),
        )
        self.cancel_brackets()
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
    def on_late_entry_fill(self, fill: dict, event: Any = None) -> bool:
        if not self._live():
            return False
        fill = dict(fill or {})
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
        now = self._event_ms(fill.get("ts_event"), self._now_ms(None))
        commission = _f(fill.get("commission"))
        qty = _f(fill.get("quantity"))
        price = _f(fill.get("price"))
        side = fill.get("order_side")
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
        sign = (
            1.0 if str(row.get("entry_side") or "").upper() in ("BUY", "LONG")
            else -1.0
        )
        return sign * self._corrective_desired_qty()

    def _ensure_corrective_close(self, now: float, price: float) -> None:
        row = self.corrective_row
        if row is None or row.get("status") != "OPEN":
            return
        qty_wanted = self._corrective_desired_qty()
        if qty_wanted <= 1e-12:
            return
        if self.corrective_close_ids:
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

        entry_side = str(row.get("entry_side") or "").upper()
        side = OrderSide.SELL if entry_side in ("BUY", "LONG") else OrderSide.BUY
        qty = self.s._safe_native_quantity(qty_wanted)
        if qty is None:
            return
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
            return
        self._ensure_corrective_close(now, price)

    def on_corrective_filled(self, cid: Any) -> bool:
        text = _cid(cid)
        if text is None or text not in self.corrective_close_ids:
            return False
        self.corrective_close_ids.discard(text)
        if self.corrective_row is not None and self._corrective_desired_qty() <= 1e-12:
            self.corrective_retry_at_ms = None
        return True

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
                if stop_due and stop_interval_ok and len(recent_stops) < 4:
                    try:
                        _qty = s._safe_native_quantity(float(stop_needed))
                        if _qty is not None:
                            try:
                                _trigger = s._stop_trigger_price(sl)
                            except Exception:
                                _trigger = sl
                            _side = (
                                OrderSide.SELL
                                if getattr(pos, "direction", None) == "LONG"
                                else OrderSide.BUY
                            )
                            _order = s.order_factory.stop_market(
                                instrument_id=iid or getattr(s, "_instrument_id", None),
                                order_side=_side,
                                quantity=_qty,
                                trigger_price=_trigger,
                                trigger_type=TriggerType.LAST_PRICE,
                                reduce_only=True,
                                tags=["RTB-LEG:stop_loss"],
                            )
                            _cid = _cid(getattr(_order, "client_order_id", None))
                            try:
                                s._record_fresh_order_role(_order, "exit")
                            except Exception:
                                pass
                            if _cid:
                                self.stop_ids.add(_cid)
                            try:
                                s._record_submitted_client_order_id(_order)
                            except Exception:
                                pass
                            if s.submit_order(_order) is not False:
                                if _cid:
                                    try:
                                        s._bracket_sl_id = _order.client_order_id
                                    except Exception:
                                        s._bracket_sl_id = _cid
                                self.stop_submit_times.append(float(now))
                                if len(self.stop_submit_times) > 32:
                                    self.stop_submit_times = self.stop_submit_times[-32:]
                                self.stop_retry_at_ms = float(now) + _STOP_RETRY_SPACING_MS
                            else:
                                if _cid:
                                    self.stop_ids.discard(_cid)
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
            if due and not stop_covers:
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
