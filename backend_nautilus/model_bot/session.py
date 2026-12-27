"""Per-account paper session: decisions, orders, ledger, limits, restart."""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
import math
import time
from typing import Any, Callable, Protocol
import json
import urllib.parse
import urllib.request

from .config import AccountConfig, BotConfig
from .decisions import (
    DECISION_PERIOD_MS,
    HISTORY_WAIT_MS,
    decisions_between,
    parse_iso_ms,
    validate_decision,
)
from .freshness import MarketGate
from .rules import (
    SIZE_EPS,
    apply_fill_ledger,
    choose_limit_price,
    due_funding_settlements,
    equity_from_ledger,
    evaluate_limits,
    funding_charge_usdt,
    is_reduction,
    plan_delta,
    round_price,
    safety_allows_change,
    target_signed_quantity,
    utc_date,
    worsen,
)
from .state import PaperStateStore, equity_mark, new_state, normalize_state, read_records

# Taker close: 1.5 bps worse than each trade (the study's slippage), and after
# 10 seconds the rest at the last trade 5 bps worse.
CLOSE_SLIP_BPS = 1.5
CLOSE_FALLBACK_BPS = 5.0
CLOSE_FALLBACK_MS = 10_000
QUOTE_MAX_AGE_MS = 10_000
RETRY_AFTER_REJECT_MS = 5_000
LOG_RETRY_DELAYS_S = (0.1, 0.2, 0.4, 0.8)
LOG_PAUSE_AFTER_MS = 1500
# A decision stays in force until the next one is published, at most 60 minutes late.
DECISION_LIFE_MS = DECISION_PERIOD_MS + 3_600_000
MAX_QUEUED_SAMPLES = 500


class ExecutionPort(Protocol):
    def submit_limit(self, *, client_order_id: str, side: str, quantity: float,
                     price: float, tags: tuple[str, ...] = ()) -> None: ...
    def submit_market(self, *, client_order_id: str, side: str, quantity: float,
                      tags: tuple[str, ...] = (), price: float | None = None) -> None: ...
    def cancel(self, client_order_id: str) -> None: ...
    def adjust_cash(self, delta_usdt: float, ts_ms: int | None = None) -> None: ...
    def prepare_restore(self, price: float, quantity: float) -> None: ...


def _public_json(path: str, params: dict) -> Any:
    url = "https://fapi.binance.com" + path + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=5.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def default_price_provider(published_ms: int) -> float | None:
    """Open of the first 1m candle at or after a publication (public data)."""
    start = -(-int(published_ms) // 60_000) * 60_000
    rows = _public_json("/fapi/v1/klines",
                        {"symbol": "BTCUSDT", "interval": "1m", "startTime": start, "limit": 1})
    return float(rows[0][1]) if rows else None


def default_funding_provider(ts_ms: int):
    """Public Binance USD-M fundingRate at a settlement time (same source as scorer)."""
    start = int(ts_ms) - 60_000
    end = int(ts_ms) + 60_000
    query = urllib.parse.urlencode(
        {"symbol": "BTCUSDT", "startTime": start, "endTime": end, "limit": 10}
    )
    url = "https://fapi.binance.com/fapi/v1/fundingRate?" + query
    try:
        with urllib.request.urlopen(url, timeout=5.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    best: tuple[int, float, float | None] | None = None
    for row in data:
        try:
            ft = int(row["fundingTime"])
            rate = float(row["fundingRate"])
        except Exception:
            continue
        if not math.isfinite(rate):
            continue
        dist = abs(ft - int(ts_ms))
        if dist <= 60_000 and (best is None or dist < best[0]):
            try:
                mark = float(row["markPrice"]) or None
            except (KeyError, TypeError, ValueError):
                mark = None
            best = (dist, rate, mark)
    return (best[1], best[2]) if best is not None else None


class PaperSession:
    """Deterministic per-account state machine used by the live strategy and tests."""

    def __init__(
        self,
        config: BotConfig,
        account: AccountConfig,
        store: PaperStateStore,
        port: ExecutionPort,
        *,
        now_fn: Callable[[], int] | None = None,
        funding_provider: Callable[[int], float | None] | None = None,
        dry_run: bool = False,
    ) -> None:
        self.config = config
        self.account = account
        self.store = store
        self.port = port
        self.now_fn = now_fn if now_fn is not None else (lambda: int(time.time() * 1000))
        self.funding_provider = funding_provider if funding_provider is not None else default_funding_provider
        self.dry_run = bool(dry_run)
        self.price_provider: Callable[[int], float | None] = default_price_provider
        self.fetch_pool = None  # set by the live runner so requests never block the loop
        self._fetches: dict = {}
        self._backoff: dict = {}
        self.state: dict[str, Any] | None = None
        self._crash_hook: Callable[[str], None] | None = None
        self._pending_restore_fill: dict[str, Any] | None = None
        self.on_since_ms: int | None = None
        self.gate = MarketGate(config.market_data_stale_ms, now_fn=lambda: self.now_fn())
        self._history_wait: tuple[int, int] | None = None
        self.schedule: Callable[[float], None] | None = None  # set by the live runner
        self._log_failed_ms: int | None = None
        self._log_tries = 0
        self._last_tick_persist: int | None = None
        self._steps_seen = 0

    # ── persistence helpers ──────────────────────────────────────────────

    def _now(self, now_ms: int | None = None) -> int:
        return int(now_ms if now_ms is not None else self.now_fn())

    def _rebase_after_a_step(self, now_ms: int) -> None:
        """A clock that went backwards must not leave anything waiting for the old time."""
        if self.gate.steps == self._steps_seen:
            return
        self._steps_seen = self.gate.steps
        state = self.state
        state["retry_after_ms"] = min(int(state.get("retry_after_ms") or 0), now_ms)
        if state.get("closing"):
            state["closing"]["traded_ms"] = None
        if state.get("open_order"):
            state["open_order"]["posted_ts_ms"] = min(
                int(state["open_order"].get("posted_ts_ms") or now_ms), now_ms)
        state["last_equity_log_ts"] = self._last_tick_persist = self._history_wait = None
        self.on_since_ms = min(int(self.on_since_ms or now_ms), now_ms)
        if self._log_failed_ms is not None:
            self._log_failed_ms = min(self._log_failed_ms, now_ms)
        self._backoff.clear()

    def _persist(self, label: str) -> None:
        assert self.state is not None
        self.state["simulated"] = True
        self.state["approved_for_trading"] = False
        self.store.save(self.state)
        hook = self._crash_hook
        if hook is not None:
            hook(label)

    def _log(self, kind: str, record: dict[str, Any]) -> None:
        payload = dict(record)
        payload.setdefault("ts_ms", self._now())
        payload.setdefault("account_id", self.account.account_id)
        payload.setdefault("bot_id", self.config.bot_id)
        state = self.state
        if state is not None:  # fixed before the first write attempt
            state["log_seq"] = int(state.get("log_seq") or 0) + 1
            payload["id"] = f"{self.account.account_id}-{state['log_seq']}"
        backlog = state.setdefault("log_backlog", []) if state is not None else []
        if all(queued != kind for queued, _ in backlog):  # keep each file in order
            try:
                self.store.append(kind, payload)
                return
            except OSError:
                pass
        if state is None:
            return
        backlog.append([kind, payload])
        samples = [i for i, (queued, _) in enumerate(backlog) if queued == "equity"]
        if len(samples) > MAX_QUEUED_SAMPLES:  # everything else is kept
            for index in reversed(samples[1::2]):
                del backlog[index]
        if self._log_failed_ms is None:
            self._log_failed_ms, self._log_tries = self._now(), 0
            self._schedule_log_retry(self._log_failed_ms)

    def _schedule_log_retry(self, now_ms: int) -> None:
        done = self._log_tries
        due = self._log_failed_ms + round(sum(LOG_RETRY_DELAYS_S[:done]) * 1000)
        if self.schedule and done < len(LOG_RETRY_DELAYS_S) and now_ms >= due:
            self._log_tries += 1
            self.schedule(LOG_RETRY_DELAYS_S[done])

    def flush_logs(self, now_ms: int | None = None) -> None:
        """Write the queued lines; pause after 1.5 s of failures, resume once written."""
        state = self.state
        if state is None:
            return
        now = self._now(now_ms)
        backlog = state.get("log_backlog") or []
        failed: set = set()
        left = []
        for kind, payload in backlog:
            if kind not in failed:
                try:
                    # A crash after the append leaves the line queued: never twice.
                    if not self.store.written(kind, payload.get("id")):
                        self.store.append(kind, payload)
                    continue
                except OSError:
                    failed.add(kind)
            left.append([kind, payload])
        state["log_backlog"] = left
        if left:
            if self._log_failed_ms is None:
                self._log_failed_ms, self._log_tries = now, 0
            self._schedule_log_retry(now)
            if now - self._log_failed_ms >= LOG_PAUSE_AFTER_MS and state["status"] == "running":
                state["status"] = "paused"
                state["pause_reason"] = "log_write_failed"
                state["pause_breaches"] = []
                if state.get("open_order"):
                    state["retry_change"], state["retry_after_ms"] = True, 0
                    self._drop_held_order()
                self._persist("log_pause")
            return
        self._log_failed_ms = None
        self._release_held_order(now)
        if (state["status"] == "paused" and state.get("pause_reason") == "log_write_failed"
                and not state["engine"].get("mismatch")
                and abs(self._position_at(-1)) <= SIZE_EPS):  # position equals the fill records
            state["status"] = "running"
            state["pause_reason"] = None
            state["last_target_handled_exposure"] = None
            self._log("events", {"event": "resumed", "reason": "log_written"})
            self._persist("log_resume")
        elif backlog:
            self._persist("log_flushed")

    def _drop_held_order(self) -> None:
        """Forget an order that was never sent because it could not be recorded."""
        state = self.state
        order = state.get("open_order")
        if not order or not order.get("held"):
            return
        state["open_order"] = None
        state["last_target_handled_exposure"] = None
        state["retry_change"], state["retry_after_ms"] = True, 0
        self._log("orders", {"event": "withheld", "client_order_id": order["client_order_id"]})

    def _release_held_order(self, now_ms: int) -> None:
        state = self.state
        order = state.get("open_order")
        if not order or not order.get("held"):
            return
        current = float(state.get("position_qty", 0.0))
        signed = float(order["quantity"]) * (1 if order["side"] == "BUY" else -1)
        # Its price is from when it was planned: not sent after an interruption.
        if (state["status"] != "running" or int(order.get("posted_ts_ms") or 0) + 60_000 < now_ms
                or not self.gate.may_submit(now_ms, current, current + signed)
                or not (self._may_increase(now_ms) or is_reduction(current, current + signed))):
            self._drop_held_order()
            self._persist("order_withheld")
            return
        del order["held"]
        self._submit_resting(order, now_ms)

    def _submit_resting(self, order: dict, now_ms: int) -> None:
        state = self.state
        if not self.gate.submit_limit(self.port, now_ms, float(state.get("position_qty", 0.0)),
                                      order, float(order["quantity"])):
            state["open_order"] = None
            state["retry_change"], state["retry_after_ms"] = True, 0
            state["last_target_handled_exposure"] = None
            self._log("orders", {"event": "withheld", "client_order_id": order["client_order_id"]})
            self._persist("order_withheld")
            return
        order["status"] = "submitted"
        state["counters"]["orders_posted"] += 1
        state["blocked_change"] = None
        if state.get("unfilled_since_ms") is None:
            state["unfilled_since_ms"] = int(now_ms)
        self._log(
            "orders",
            {
                "event": "submitted",
                "client_order_id": order["client_order_id"],
                "order_type": "LIMIT",
                "side": order["side"],
                "quantity": float(order["quantity"]),
                "price": float(order["price"]),
                "decision_ts_ms": order["decision_ts_ms"],
                "status": "submitted",
            },
        )
        self._persist("order_submitted")

    def _count_unfilled(self, order: dict) -> None:
        """An unfilled change counts once, however many decisions it stays open."""
        state = self.state
        target = float(order.get("target_exposure") or 0.0)
        counted = state.get("unfilled_target")
        if counted is None or abs(counted - target) > 1e-12:
            state["counters"]["orders_merged"] += 1
            state["unfilled_target"] = target

    # ── start / restart reconstruction ───────────────────────────────────

    def start(self, now_ms: int | None = None) -> dict[str, Any]:
        now = self._now(now_ms)
        if self.store.exists():
            raw = json.loads(self.store.paths.state_path.read_text(encoding="utf-8"))
            state = normalize_state(raw, self.config, self.account)
        else:
            state = new_state(self.config, self.account, now)
        self.state = state
        self.on_since_ms = now
        state.setdefault("last_target_handled_exposure", None)
        state["simulated"] = True
        state["approved_for_trading"] = False
        state["decision_source"] = str(self.config.decision_source)
        if state.get("first_start_ts") is None:
            state["first_start_ts"] = now
        if state.get("funding", {}).get("last_settlement_ts") is None:
            state["funding"]["last_settlement_ts"] = int(now)
        previous_status = state.get("status") or "running"
        if previous_status == "restoring":
            previous_status = state.get("restore", {}).get("previous_status") or "running"
        if previous_status in (None, "stopped", "starting"):
            state["status"] = "running"
            previous_status = "running"

        self.gate.bind(state)
        self._steps_seen = 0
        # Times left by a clock that was ahead must not make anything wait.
        state["retry_after_ms"] = min(int(state.get("retry_after_ms") or 0), now)
        if int(state.get("last_equity_log_ts") or 0) > now:
            state["last_equity_log_ts"] = None
        if state.get("closing"):  # any trade of this run is after the request
            closing = state["closing"]
            closing["requested_ms"] = min(int(closing.get("requested_ms") or now), now)
            closing["steps"] = 0
            if int(closing.get("traded_ms") or 0) > now:
                closing["traded_ms"] = None
        self.store.repair_logs()
        state["log_seq"] = max(int(state.get("log_seq") or 0), self.store.last_log_seq())
        qty = float(state.get("position_qty", 0.0) or 0.0)
        if abs(qty) > SIZE_EPS:
            price = self.gate.mark()
            if price > 0.0:
                cash = float(state.get("cash_usdt", 0.0))
                avg = float(state.get("avg_entry_price", price))
                equity_now = cash + qty * (price - avg)
                state["equity"] = equity_now
                restore_cid = state.get("restore", {}).get("restore_cid")
                if not restore_cid:
                    restore_cid = f"RESTORE-{self.account.account_id}-{int(state.get('created_ts') or now)}"
                state["restore"] = {
                    "pending": True,
                    "restore_cid": restore_cid,
                    "restore_price": price,
                    "restore_qty": abs(qty),
                    "restore_side": "BUY" if qty > 0 else "SELL",
                    "previous_status": previous_status,
                    "completed_ts": None,
                }
                state["status"] = "restoring"
                self._log(
                    "events",
                    {
                        "event": "restart_restore",
                        "price": price,
                        "position_qty": qty,
                        "equity": equity_now,
                    },
                )
                self._persist("restore_prepare")
                self.gate.submit_restore(self.port, restore_cid, qty, price)
                self._persist("restore_submit")
                return state

        state["status"] = previous_status
        self._restore_open_order(now)
        self._persist("start")
        return state

    def _restore_open_order(self, now: int) -> None:
        state = self.state
        assert state is not None
        order = state.get("open_order")
        if order and order.get("held"):
            self._drop_held_order()
            order = None
        if order and order.get("order_type") == "MARKET":
            # A close continues from the position on the next trade; never resent.
            state["open_order"] = order = None
            self._persist("close_child_dropped")
        if state["status"] in ("closing", "paused", "ended", "stopped"):
            if order:
                state["open_order"] = None
                state["pending_decision"] = None
                state["last_target_handled_exposure"] = None
                self._persist("order_dropped")
            return
        if not order:
            return  # A pending decision is posted on the first trade.
        status = order.get("status")
        if status == "canceling":
            self._finalize_cancel(order.get("client_order_id"), now, restored=True)
            return
        if float(order.get("remaining_qty", 0.0)) <= SIZE_EPS:
            state["open_order"] = None
            self._persist("order_clear")
            return
        # Nothing is posted until a fresh trade: the change is planned again then.
        state["open_order"] = None
        state["retry_change"], state["retry_after_ms"] = True, 0
        state["last_target_handled_exposure"] = None
        state["interrupted_change"] = order.get("target_exposure")
        self._log("orders", {"event": "withdrawn", "reason": "restart",
                             "client_order_id": order["client_order_id"]})
        self._persist("order_withdrawn")

    # ── market data and equity ───────────────────────────────────────────

    def on_quote(self, bid: float | None, ask: float | None, ts_ms: int,
                 now_ms: int | None = None) -> None:
        if self.state is None:
            return
        self.gate.observe_quote(bid, ask, ts_ms, int(ts_ms if now_ms is None else now_ms))

    def _update_data_safety_market(self, now_ms: int) -> None:
        self.state["data_safety"].update(self.gate.report(now_ms))

    def on_tick(self, price: float, ts_ms: int, now_ms: int | None = None,
                size: float | None = None, *, trade_id: str | None = None,
                side: str | None = None) -> None:
        state = self.state
        if state is None:
            return
        now = self._now(now_ms)
        trade = self.gate.observe_trade(price, size, ts_ms, now, trade_id=trade_id, side=side)
        if not trade.accepted:
            return  # older than the last one seen, or repeated
        self._rebase_after_a_step(now)
        self._withdraw_broken_order(now, increases_only=True)  # before the trade counts
        was_closing = state["status"] == "closing"
        self._update_data_safety_market(now)
        self._refresh_equity(now, allow_action=True, reason="tick")
        # fsync per trade would stall the event loop; actions persist themselves.
        if self._last_tick_persist is None or now - self._last_tick_persist >= 1000:
            self._last_tick_persist = now
            self.flush_logs(now)
            self._persist("tick")
        if was_closing:
            self.advance_close(now, price=float(price) if trade.fresh else None, size=size)
        if trade.fresh:
            self._withdraw_broken_order(now)
        pending = state.get("pending_decision")
        if pending and not state.get("open_order") and state["status"] == "running":
            self._post_target_for_decision(pending.get("decision_ts_ms"), now)
        elif (state.get("retry_change") and not state.get("open_order")
              and state["status"] == "running" and now >= int(state.get("retry_after_ms") or 0)
              and state["data_safety"]["decision_status"] == "ok"
              and (state.get("blocked_change") is None or self.gate.fresh(now))):
            state["retry_change"] = False
            self._post_target_for_decision(state.get("last_decision_ts"), now)

    def _resting_increase(self, order: dict) -> bool:
        current = float(self.state.get("position_qty", 0.0))
        remaining = float(order.get("remaining_qty", 0.0))
        after = current + (remaining if order["side"] == "BUY" else -remaining)
        return not is_reduction(current, after)

    def _withdraw(self, reason: str, now_ms: int) -> None:
        """Cancel the resting order now; post the change again with current data."""
        state = self.state
        order = state["open_order"]
        state["retry_change"], state["retry_after_ms"] = True, 0
        state["interrupted_change"] = order.get("target_exposure")
        self._begin_cancel_open_order(reason, now_ms, merge=False)

    def _withdraw_broken_order(self, now_ms: int, *, increases_only: bool = False) -> None:
        order = self.state.get("open_order")
        if (not order or order.get("order_type") != "LIMIT" or order.get("held")
                or order.get("status") == "canceling"
                or not self.gate.lived_through_a_break(order["client_order_id"])):
            return
        if not increases_only or self._resting_increase(order):
            self._withdraw("market_data_stale", now_ms)

    def log_equity(self, now_ms: int) -> None:
        state = self.state
        assert state is not None
        last = state.get("last_equity_log_ts")
        if last is not None and int(now_ms) - int(last) < 60_000:
            return
        state["last_equity_log_ts"] = int(now_ms)
        self._log("equity", {
            "ts_ms": int(now_ms), "equity": state["equity"],
            "position_qty": state["position_qty"], "price": self.gate.mark(),
            "status": state["status"], "shadow_equity": state["shadow"]["equity"],
        })

    def _refresh_equity(self, now_ms: int, *, allow_action: bool = True,
                        reason: str = "mark") -> dict[str, Any]:
        state = self.state
        assert state is not None
        price = self.gate.mark()
        if not self.gate.fresh(now_ms):  # limits, peak and day wait for a current mark
            state["equity"] = equity_mark(state, price)
            return {}
        today = utc_date(self.gate.exchange_time(now_ms))
        if not state.get("day_from_exchange"):
            # The first date came from the computer clock: correct it, losses untouched.
            state["first_start_ts"] = self._first_start()
            state["day_date"], state["day_from_exchange"] = today, True
        today = max(today, state["day_date"])
        if state["day_date"] != today:
            eq_now = equity_mark(state, price)
            state["day_date"] = today
            state["day_start_equity"] = eq_now
            state["limits"]["warning_active"] = False
        equity = equity_mark(state, price)
        state["equity"] = equity
        if equity > float(state.get("peak_equity") or 0.0):
            state["peak_equity"] = equity
        peak = float(state.get("peak_equity") or equity)
        day_start = float(state.get("day_start_equity") or equity)
        limits = evaluate_limits(
            self.account,
            equity=equity,
            day_start_equity=day_start,
            peak_equity=peak,
        )
        state["limits"].update(
            {
                "day_loss_pct": limits["day_loss_pct"],
                "drawdown_pct": limits["drawdown_pct"],
                "last_evaluated_ts": int(now_ms),
            }
        )
        if limits["action"] == "warn" and not state["limits"]["warning_active"]:
            state["limits"]["warning_active"] = True
            state["limits"]["last_warning_ts"] = int(now_ms)
            self._log(
                "limits",
                {
                    "event": "warning",
                    "drawdown_pct": limits["drawdown_pct"],
                    "day_loss_pct": limits["day_loss_pct"],
                    "reasons": limits["reasons"],
                },
            )
        action = limits["action"]
        reasons = list(limits["reasons"])
        ack = state.get("resume_ack")
        if ack:
            # A manual resume accepts the breach it was paused for; the end rule stays.
            if ack["drawdown"] and limits["drawdown_pct"] < self.account.drawdown_pause_pct:
                ack["drawdown"] = False
            if action == "pause":
                if ack["day"] == today:
                    reasons = [r for r in reasons if r != "day_loss_pause"]
                if ack["drawdown"]:
                    reasons = [r for r in reasons if r != "drawdown_pause"]
                if not reasons:
                    action = "none"
        then = (state.get("closing") or {}).get("then")
        applies = (
            (state["status"] == "running" and action in ("pause", "end"))
            or (state["status"] == "paused" and action == "end")
            or (state["status"] == "closing" and then != "ended"
                and (action == "end" or (action == "pause" and then == "running")))
        )
        if allow_action and applies:
            if action == "end":
                final = "ended"
                state["end_reason"] = "drawdown_end"
                pause_reason = "drawdown_end"
            else:
                final = "paused"
                pause_reason = "drawdown_pause" if "drawdown_pause" in reasons else "day_loss_pause"
                state["pause_reason"] = pause_reason
                state["pause_breaches"] = reasons
                state["pause_day"] = today
            self._log(
                "limits",
                {
                    "event": action,
                    "reason": pause_reason,
                    "equity": equity,
                    "drawdown_pct": limits["drawdown_pct"],
                    "day_loss_pct": limits["day_loss_pct"],
                    "reasons": reasons,
                },
            )
            self._request_close(pause_reason, final, now_ms)
        return limits

    # ── taker close ──────────────────────────────────────────────────────

    def _request_close(self, reason: str, then: str, now_ms: int) -> None:
        """Cancel the resting order, sell or buy until flat, then become ``then``."""
        state = self.state
        self.gate.see(now_ms)
        self._rebase_after_a_step(now_ms)
        state["pending_decision"] = None
        state["retry_change"] = False
        state["last_target_handled_exposure"] = state["interrupted_change"] = None
        state["expected_position_qty"] = 0.0
        if state["status"] == "closing":
            state["closing"].update(then=then, reason=reason)
        else:
            # Only trades from after this moment can close.
            state["closing"] = {
                "then": then, "reason": reason, "requested_ms": int(now_ms),
                "after_ts": self.gate.newest_ts(),
                "steps": self.gate.steps,
                "traded_ms": None, "waiting": "waiting_for_data",
            }
            state["status"] = "closing"
        state["unfilled_since_ms"] = state["unfilled_target"] = state["blocked_change"] = None
        order = state.get("open_order")
        if order and order.get("order_type") == "LIMIT":
            self._begin_cancel_open_order(reason, now_ms, merge=False)
        if not state.get("open_order") and abs(float(state.get("position_qty", 0.0))) <= SIZE_EPS:
            self._complete_close(now_ms)
        self._persist("close_requested")

    def _complete_close(self, now_ms: int) -> None:
        state = self.state
        closing = state.get("closing") or {}
        state["status"] = closing.get("then") or "paused"
        state["closing"] = None
        self._log("events", {
            "event": "closed", "reason": closing.get("reason"), "then": state["status"],
            "seconds": (int(now_ms) - int(closing.get("requested_ms") or now_ms)) / 1000.0,
        })

    def advance_close(self, now_ms: int, price: float | None = None,
                      size: float | None = None) -> None:
        """One step of a close: at most one taker order per trade, never more than it."""
        state = self.state
        if state is None or state["status"] != "closing":
            return
        closing = state["closing"]
        self.gate.see(now_ms)
        self._rebase_after_a_step(now_ms)
        requested_ex = int(closing.get("after_ts") or 0)
        if closing.get("steps") == self.gate.steps:  # else the request's clock was wrong
            requested_ex = max(requested_ex,
                               self.gate.to_exchange(closing.get("requested_ms") or now_ms))
        if price is not None and not self.gate.after(requested_ex):
            price = None
        if price is not None and closing.get("traded_ms") is None:
            closing["traded_ms"] = int(now_ms)
        fresh = closing.get("traded_ms") is not None and self.gate.fresh(now_ms)
        waiting = None if fresh else "waiting_for_data"
        if waiting != closing.get("waiting"):
            closing["waiting"] = waiting
            self._persist("close_waiting")
        order = state.get("open_order")
        if order:
            if order.get("order_type") == "LIMIT":
                if order.get("status") != "canceling":
                    self._begin_cancel_open_order(closing["reason"], now_ms, merge=False)
                return
            if (order.get("status") != "pending_submit"
                    and int(now_ms) - int(order.get("posted_ts_ms") or 0) < CLOSE_FALLBACK_MS):
                return
            state["open_order"] = None
        qty = float(state.get("position_qty", 0.0))
        if abs(qty) <= SIZE_EPS:
            self._complete_close(now_ms)
            self._persist("close_complete")
            return
        side = "SELL" if qty > 0 else "BUY"
        if not (fresh and self.gate.after(requested_ex)):
            return  # no current trade from after the request (also after a restart)
        # The clock runs from the first trade of the close.
        if int(now_ms) - int(closing["traded_ms"]) >= CLOSE_FALLBACK_MS:
            limit = worsen(self.gate.price(now_ms), side, CLOSE_FALLBACK_BPS,
                           self.config.price_increment)
            quantity = abs(qty)
        elif price is not None:
            limit = worsen(price, side, CLOSE_SLIP_BPS, self.config.price_increment)
            quantity = abs(qty) if size is None else min(abs(qty), float(size))
        else:
            return
        quantity = round(quantity, 9)
        if quantity <= SIZE_EPS:
            return
        state["order_seq"] += 1
        cid = f"MP-{self.account.account_id}-CLOSE-{int(now_ms)}-n{state['order_seq']}"
        order = {
            "client_order_id": cid, "order_type": "MARKET", "decision_ts_ms": None,
            "side": side, "quantity": quantity, "remaining_qty": quantity, "filled_qty": 0.0,
            "price": limit, "status": "pending_submit", "reason": closing["reason"],
            "posted_ts_ms": int(now_ms),
            "tags": ["model-paper", f"close:{closing['reason']}"],
        }
        state["open_order"] = order
        intent = {"event": "intent", "client_order_id": cid, "order_type": "MARKET",
                  "side": side, "quantity": quantity, "price": limit,
                  "trade_price": price, "reason": closing["reason"]}
        self._log("orders", intent)
        self._persist("close_intent")
        order["status"] = "submitted"
        state["counters"]["taker_closes"] += 1
        self.gate.submit_close(self.port, now_ms, requested_ex, order)
        self._persist("close_submitted")

    def maintain(self, now_ms: int) -> None:
        """Work that must progress even when no trade arrives."""
        state = self.state
        self._update_data_safety_market(now_ms)
        self.flush_logs(now_ms)
        order = state.get("open_order")
        if (order and order.get("order_type") == "LIMIT" and not order.get("held")
                and order.get("status") != "canceling" and not self.gate.fresh(now_ms)
                and self._resting_increase(order)):
            self._withdraw("market_data_stale", now_ms)
        if state["status"] == "paused" and state.get("pause_reason") == "log_write_failed":
            self._begin_cancel_open_order("log_write_failed", now_ms, merge=False)
        self.advance_close(now_ms)
        self.process_price_requests(now_ms)

    # ── values fetched without blocking, with backoff ────────────────────

    def _fetch(self, key: str, provider: Callable, arg: int, now_ms: int) -> tuple[bool, Any]:
        """(finished, value); a failed request waits longer each time."""
        future = self._fetches.get(key)
        if future is None:
            if int(now_ms) < self._backoff.get(key, (0, 0))[0]:
                return False, None
            if self.fetch_pool is not None:
                self._fetches[key] = self.fetch_pool.submit(provider, arg)
                return False, None
        elif not future.done():
            return False, None
        try:
            value = self._fetches.pop(key).result() if future is not None else provider(arg)
        except Exception:
            value = None
        if value is None:
            tries = self._backoff.get(key, (0, 0))[1]
            wait = min(60_000 * 2 ** tries, 1_800_000)
            self._backoff[key] = (int(now_ms) + wait, tries + 1)
        else:
            self._backoff.pop(key, None)
        return True, value

    def _publication(self, decision_ts_ms: int, published_ms: int | None,
                     now_ms: int) -> float | None:
        """Price at a decision's publication; asked for later if it was not seen live."""
        state = self.state
        if published_ms is None:
            return None
        price = self.gate.price(now_ms)
        if price is not None and self.gate.exchange_time(now_ms) - int(published_ms) <= 60_000:
            return price
        requests = state.setdefault("price_requests", [])
        if all(r[0] != int(decision_ts_ms) for r in requests):
            requests.append([int(decision_ts_ms), int(published_ms)])
            del requests[:-200]
        return None

    def process_price_requests(self, now_ms: int) -> None:
        state = self.state
        requests = state.get("price_requests") or []
        if not requests:
            return
        decision_ts, published = requests[0]
        finished, price = self._fetch(f"price:{decision_ts}", self.price_provider, published, now_ms)
        if finished and price:
            self._log("decisions", {"event": "publication_price", "decision_ts_ms": decision_ts,
                                    "publication_price": float(price)})
            requests.pop(0)
            self._persist("publication_price")

    def check_engine_position(self, engine_qty: float, now_ms: int | None = None) -> bool:
        state = self.state
        assert state is not None
        now = self._now(now_ms)
        expected = float(state.get("position_qty", 0.0))
        actual = float(engine_qty)
        tol = max(float(self.config.size_increment) * 0.5, SIZE_EPS)
        mismatch = abs(actual - expected) > tol
        state["engine"]["position_qty"] = actual
        state["engine"]["last_check_ts"] = int(now)
        state["engine"]["mismatch"] = mismatch
        if mismatch:
            if state["status"] == "running" or (
                    state["status"] == "paused" and state.get("pause_reason") == "log_write_failed"):
                state["counters"]["position_mismatches"] += 1
                state["status"] = "paused"
                state["pause_reason"] = "position_mismatch"
                state["pending_decision"] = None
                self._log(
                    "limits",
                    {
                        "event": "pause",
                        "reason": "position_mismatch",
                        "expected_position": expected,
                        "engine_position": actual,
                    },
                )
                self._begin_cancel_open_order("position_mismatch", now, merge=False)
            self._persist("mismatch")
        else:
            self._persist("position_ok")
        return mismatch

    # ── decisions and shadow ─────────────────────────────────────────────

    def _judge(self, loaded: dict[str, Any], now_ms: int) -> tuple[dict, str | None]:
        """The validation of every read, consumed or not: (check, why not to act on it)."""
        state = self.state
        score = loaded.get("score")
        stamp = parse_iso_ms(score.get("decision_ts")) if isinstance(score, dict) else None
        judged_at = self.gate.exchange_time(now_ms)
        untrusted = self.gate.untrusted(now_ms)
        if untrusted:  # a wrong clock cannot say what is in the future
            judged_at = max(judged_at, stamp or 0)
        check = validate_decision(loaded, judged_at, max_age_ms=self.config.decision_max_age_ms)
        dms = check.get("decision_ts_ms")
        last = state.get("last_processed_decision_ts")
        if dms is None or not check["usable"]:
            return check, check["reason"]
        if last is None or dms > last:
            return check, None
        if dms < last:
            return check, "older_decision"
        if dms != state.get("last_consumed_decision_ts"):
            return check, state.get("missed_reason")  # seen before and not taken
        if abs(check["target_exposure"] - float(state["target_exposure"])) > 1e-12:
            return check, "target_changed"
        if not untrusted and judged_at - dms > DECISION_LIFE_MS:
            return check, "no_new_decision"
        return check, None

    def consume_source(self, loaded: dict[str, Any], now_ms: int | None = None) -> str:
        """Act on one read of the decision source."""
        state = self.state
        assert state is not None
        now = self._now(now_ms)
        self.gate.see(now)
        self._rebase_after_a_step(now)
        check, problem = self._judge(loaded, now)
        dms = check.get("decision_ts_ms")
        last = state.get("last_processed_decision_ts")
        if dms is None or (last is not None and dms <= int(last)):
            if problem:
                self._decision_invalid(problem, now)
            else:
                self._decision_valid()
            return "unavailable" if dms is None else "already_processed"
        # A newer decision supersedes the one in force, also while it cannot be taken yet.
        superseding = check["reason"] or "new_decision_waiting"
        if self.gate.untrusted(now):
            if not superseding.startswith("history_"):
                self._decision_invalid(superseding, now)
            return "waiting"  # its times cannot be judged by a wrong clock
        now_ex = self.gate.exchange_time(now)
        if check["reason"] in ("history_missing", "history_inconsistent"):
            # The scorer writes score.json just before history.jsonl.
            if self._history_wait is None or self._history_wait[0] != dms:
                self._history_wait = (dms, now)
            if now - self._history_wait[1] < HISTORY_WAIT_MS:
                return "waiting"
        on_since = self.gate.to_exchange(self.on_since_ms or now)
        if check["usable"] and check["generated_at_ms"] < on_since:
            if on_since - check["generated_at_ms"] <= self.config.decision_max_age_ms:
                check = {**check, "late": True}
            else:
                check = {**check, "usable": False, "reason": "published_while_off"}
        if not self.gate.seen_fresh and now_ex - on_since < self.config.market_data_stale_ms:
            if not superseding.startswith("history_"):
                self._decision_invalid(superseding, now)
            return "waiting"
        history = loaded.get("history") or []
        first_start = self._first_start()
        for rec in decisions_between(history, 0 if last is None else int(last) + 1, dms - 1):
            if (parse_iso_ms(rec.get("generated_at")) or 0) >= first_start:
                self._record_missed(parse_iso_ms(rec.get("decision_ts")), "not_seen", rec, now)
        if not check["usable"]:
            published_ms = next(
                (parse_iso_ms(r.get("generated_at")) for r in history
                 if parse_iso_ms(r.get("decision_ts")) == dms), check.get("generated_at_ms"))
            if published_ms is not None and published_ms < first_start:
                return self._before_first_start(dms, published_ms, check, now)
        return self.process_decision(check, now)

    def _first_start(self) -> int:
        """Exchange time of the account's first ever start."""
        first = int(self.state["first_start_ts"])
        # Saved by the computer clock until the first current trade corrects it.
        return first if self.state.get("day_from_exchange") else self.gate.to_exchange(first)

    def _before_first_start(self, dms: int, published_ms: int, check: dict[str, Any],
                            now_ms: int) -> str:
        """Out before the test began and not taken: neither received nor missed."""
        state = self.state
        state["last_processed_decision_ts"] = int(dms)
        state["data_safety"]["decision_ts"] = int(dms)
        state["missed_reason"] = "waiting_first_decision"
        state["retry_change"] = False
        self._log("decisions", {
            "event": "before_first_start", "decision_ts_ms": int(dms),
            "published_ms": int(published_ms), "reason": check.get("reason"),
            "target_exposure": check.get("target_exposure"),
        })
        self._decision_invalid("waiting_first_decision", now_ms)
        self._persist("decision_before_first_start")
        return "before_first_start"

    def _record_missed(self, decision_ts_ms: int, reason: str, record: dict[str, Any],
                       now_ms: int) -> None:
        state = self.state
        assert state is not None
        state["counters"]["decisions_received"] += 1
        state["counters"]["decisions_missed"] += 1
        state["last_processed_decision_ts"] = int(decision_ts_ms)
        self._log("decisions", {
            "event": "missed", "decision_ts_ms": int(decision_ts_ms), "reason": reason,
            "target_exposure": record.get("target_exposure"), "price": self.gate.seen_price(),
            "decision_status": record.get("decision_status"),
            "publication_price": self._publication(
                decision_ts_ms, parse_iso_ms(record.get("generated_at")), now_ms),
        })
        self._persist("decision_not_seen")

    def _may_increase(self, now_ms: int) -> bool:
        """Only a decision that is valid now allows posting or reposting an increase."""
        if self.state.get("decision_invalid"):
            return False
        last = self.state.get("last_consumed_decision_ts")
        return (last is None or self.gate.untrusted(now_ms)  # then the market gate refuses
                or self.gate.exchange_time(now_ms) - int(last) <= DECISION_LIFE_MS)

    def _decision_invalid(self, reason: str, now_ms: int) -> None:
        """Show the reason, and withdraw whatever would open or increase."""
        state = self.state
        safety = state["data_safety"]
        changed = not state.get("decision_invalid") or safety["decision_reason"] != reason
        state["decision_invalid"] = True
        safety["decision_reason"] = reason
        if reason in ("no_new_decision", "stale_publication"):
            safety["decision_status"] = "stale"
        elif reason.startswith("status_") and reason != "status_not_applied":
            safety["decision_status"] = "missed"  # the account was not running
        else:
            safety["decision_status"] = reason
        order = state.get("open_order")
        if order and order.get("order_type") == "LIMIT" and self._resting_increase(order):
            self.gate.revoke(order["client_order_id"])  # also if a cancel is on its way
            if order.get("status") != "canceling":
                state["interrupted_change"] = order.get("target_exposure")
                self._begin_cancel_open_order(
                    "decision_stale" if reason == "no_new_decision" else "decision_unavailable",
                    now_ms, merge=False)
        if changed:
            self._persist("decision_invalid")

    def _decision_valid(self) -> None:
        """The decision in force is readable and valid again: post what is missing."""
        state = self.state
        if not state.get("decision_invalid"):
            return
        state["decision_invalid"] = False
        state["data_safety"]["decision_status"] = "ok"
        state["data_safety"]["decision_reason"] = None
        if state["status"] == "running" and (
                state.get("retry_change") or state.get("blocked_change") is not None
                or state.get("interrupted_change") is not None):
            state["retry_change"], state["retry_after_ms"] = True, 0
            state["last_target_handled_exposure"] = state["blocked_change"] = None
        self._persist("decision_valid")

    def check_decision_age(self, now_ms: int) -> None:
        state = self.state
        assert state is not None
        last = state.get("last_processed_decision_ts")
        if last is None or self.gate.untrusted(now_ms):
            return
        if self.gate.exchange_time(now_ms) - int(last) > DECISION_LIFE_MS:
            self._decision_invalid("no_new_decision", int(now_ms))

    def _cancel_increasing_order(self, reason: str, now_ms: int) -> None:
        state = self.state
        assert state is not None
        order = state.get("open_order")
        if not order or order.get("order_type") != "LIMIT" or order.get("status") == "canceling":
            return
        if self._resting_increase(order):
            state["pending_decision"] = None
            self._begin_cancel_open_order(reason, now_ms, merge=False)

    def _floor_notional(self) -> float:
        return self.config.min_notional_usdt if self.account.minimum_order_floor else 0.0

    def _size(self, target: float, equity: float, price: float, floor: float | None = None) -> float:
        return target_signed_quantity(
            target, self.account.leverage, equity, price, self.config.size_increment,
            self._floor_notional() if floor is None else floor)

    def _note_floor(self, decision_ts_ms: int | None, target: float, equity: float,
                    desired: float, price: float, now_ms: int) -> bool:
        """Did the minimum set this size? Recorded and counted once per model target."""
        if not self.account.minimum_order_floor:
            return False
        state = self.state
        model = self._size(target, equity, price, floor=0.0)
        mark = state["minimum_floor"]
        if abs(desired - model) <= SIZE_EPS:
            mark["target"] = None
            return False
        if mark["target"] != target:
            mark["target"] = target
            mark["last"] = {"ts_ms": int(now_ms), "decision_ts_ms": decision_ts_ms,
                            "target_exposure": target, "quantity": abs(desired), "price": price}
            state["counters"]["minimum_floor_used"] += 1
            self._log("orders", {
                "event": "minimum_floor", "decision_ts_ms": decision_ts_ms,
                "target_exposure": target, "model_qty": model, "desired_qty": desired,
                "price": price,
            })
        return True

    def _apply_shadow(self, target_exposure: float, decision_ts_ms: int, now_ms: int) -> None:
        state = self.state
        assert state is not None
        price = self.gate.mark()
        if price <= 0.0:
            return
        sh = state["shadow"]
        sh_equity = equity_from_ledger(sh, price)
        sh["equity"] = sh_equity
        if sh_equity > float(sh.get("peak_equity") or 0.0):
            sh["peak_equity"] = sh_equity
        previous = sh.get("target_exposure")
        if previous is not None and abs(float(previous) - float(target_exposure)) <= 1e-12:
            sh["last_decision_ts_ms"] = int(decision_ts_ms)
            return
        sh["target_exposure"] = float(target_exposure)
        desired = self._size(target_exposure, sh_equity, price)
        floored = desired != self._size(target_exposure, sh_equity, price, floor=0.0)
        plan = plan_delta(
            float(sh.get("position_qty", 0.0)),
            desired,
            price,
            size_increment=self.config.size_increment,
            min_notional=self.config.min_notional_usdt,
        )
        sh["last_decision_ts_ms"] = int(decision_ts_ms)
        if plan.skip_reason is not None:
            self._log(
                "events",
                {
                    "event": "shadow_skip",
                    "reason": plan.skip_reason,
                    "decision_ts_ms": int(decision_ts_ms),
                    "target_exposure": float(target_exposure),
                    "shadow_equity": sh_equity,
                },
            )
            return
        fee = plan.quantity * price * float(self.config.taker_fee)
        updated = apply_fill_ledger(
            {
                "cash_usdt": sh["cash_usdt"],
                "position_qty": sh["position_qty"],
                "avg_entry_price": sh["avg_entry_price"],
                "realized_pnl": sh.get("realized_pnl", 0.0),
            },
            plan.side,
            plan.quantity,
            price,
            fee,
        )
        sh.update(updated)
        sh["fees_usdt"] = float(sh.get("fees_usdt", 0.0)) + fee
        sh["equity"] = equity_from_ledger(sh, price)
        state["counters"]["shadow_fills"] += 1
        self._log(
            "fills",
            {
                "event": "shadow_fill",
                "shadow": True,
                "client_order_id": f"SHADOW-{int(decision_ts_ms)}",
                "decision_ts_ms": int(decision_ts_ms),
                "side": plan.side,
                "quantity": plan.quantity,
                "price": price,
                "commission": fee,
                "ts_ms": int(now_ms),
                "taker": True,
                **({"minimum_floor": True} if floored else {}),
            },
        )

    def process_decision(self, check: dict[str, Any], now_ms: int | None = None) -> str:
        state = self.state
        assert state is not None
        now = self._now(now_ms)
        dms = check.get("decision_ts_ms")
        if dms is None:
            state["data_safety"]["decision_status"] = str(check.get("reason") or "not_available")
            state["data_safety"]["decision_reason"] = check.get("reason")
            state["data_safety"]["decision_ts"] = None
            self._persist("decision_unavailable")
            return "unavailable"
        dms = int(dms)
        last_processed = state.get("last_processed_decision_ts")
        if last_processed is not None and dms <= int(last_processed):
            return "already_processed"

        state["counters"]["decisions_received"] += 1
        state["data_safety"]["decision_ts"] = dms
        usable = bool(check.get("usable"))
        if not usable:
            reason = check.get("reason") or "unusable"
            state["counters"]["decisions_missed"] += 1
            state["last_processed_decision_ts"] = dms
            status_label = "stale" if reason == "stale_publication" else str(reason)
            state["data_safety"]["decision_status"] = status_label
            state["data_safety"]["decision_reason"] = reason
            state["decision_invalid"], state["missed_reason"] = True, reason
            self._log(
                "decisions",
                {
                    "event": "missed",
                    "decision_ts_ms": dms,
                    "reason": reason,
                    "decision_status": check.get("decision_status"),
                    "target_exposure": check.get("target_exposure"),
                    "price": self.gate.seen_price(),
                    "publication_price": self._publication(dms, check.get("generated_at_ms"), now),
                },
            )
            state["retry_change"] = False
            self._cancel_increasing_order("decision_unavailable", now)
            self._persist("decision_missed")
            return "missed"

        closing_to_run = state["status"] == "closing" and state["closing"]["then"] == "running"
        if state["status"] != "running" and not closing_to_run:
            reason = f"status_{state['status']}"
            state["counters"]["decisions_missed"] += 1
            state["last_processed_decision_ts"] = dms
            state["data_safety"]["decision_status"] = "missed"
            state["data_safety"]["decision_reason"] = reason
            state["decision_invalid"], state["missed_reason"] = True, reason
            self._log(
                "decisions",
                {
                    "event": "missed",
                    "decision_ts_ms": dms,
                    "reason": reason,
                    "target_exposure": check.get("target_exposure"),
                    "decision_status": check.get("decision_status"),
                    "price": self.gate.seen_price(),
                    "publication_price": self._publication(dms, check.get("generated_at_ms"), now),
                },
            )
            self._persist("decision_missed_status")
            return "missed"

        previous_target = float(state.get("target_exposure", 0.0) or 0.0)
        target = float(check["target_exposure"])
        state["counters"]["decisions_matched"] += 1
        if check.get("late"):
            state["counters"]["decisions_late"] += 1
        state["last_processed_decision_ts"] = dms
        state["last_consumed_decision_ts"] = dms
        state["last_decision_ts"] = dms
        state["target_exposure"] = target
        state["data_safety"]["decision_status"] = "ok"
        state["data_safety"]["decision_reason"] = None
        state["decision_invalid"], state["missed_reason"] = False, None
        self._log(
            "decisions",
            {
                "event": "consumed",
                "decision_ts_ms": dms,
                "target_exposure": target,
                "previous_exposure": previous_target,
                "decision_ts": check.get("decision_ts"),
                "generated_at_ms": check.get("generated_at_ms"),
                "late": bool(check.get("late")),
                "price": self.gate.mark() or None,
                "publication_price": self._publication(dms, check.get("generated_at_ms"), now),
                "decision_status": check.get("decision_status"),
            },
        )
        self._apply_shadow(target, dms, now)
        state["retry_change"] = False
        if closing_to_run:
            # Posted once the close has finished.
            state["pending_decision"] = {"decision_ts_ms": dms, "target_exposure": target}
            self._persist("decision_pending")
            return "matched"

        target_changed = abs(target - previous_target) > 1e-12
        handled = state.get("last_target_handled_exposure")
        already_handled_same = (
            not target_changed
            and handled is not None
            and abs(float(handled) - target) <= 1e-12
        )

        self._drop_held_order()
        interrupted = state.get("interrupted_change")
        if interrupted is not None:
            self._count_unfilled({"target_exposure": interrupted})  # withdrawn, never filled
        state["interrupted_change"] = None
        if state.get("open_order"):
            pending = {
                "decision_ts_ms": dms,
                "target_exposure": target,
                "previous_exposure": previous_target,
                "received_ts": int(now),
            }
            state["pending_decision"] = pending
            order = state["open_order"]
            if order.get("order_type") == "LIMIT" and order.get("status") != "canceling":
                if float(order.get("remaining_qty", 0.0)) > SIZE_EPS:
                    self._count_unfilled(order)
                order["status"] = "canceling"
                order["cancel_reason"] = "merged_into_next_target"
                self._log(
                    "orders",
                    {
                        "event": "merge_cancel",
                        "client_order_id": order.get("client_order_id"),
                        "remaining_qty": float(order.get("remaining_qty", 0.0)),
                        "decision_ts_ms": dms,
                        "target_exposure": target,
                    },
                )
                self._persist("order_canceling")
                self.port.cancel(order["client_order_id"])
                self._persist("order_cancel_sent")
            else:
                self._persist("decision_pending")
            return "matched"

        if already_handled_same:
            self._log(
                "orders",
                {
                    "event": "no_target_change",
                    "decision_ts_ms": dms,
                    "target_exposure": target,
                },
            )
            self._persist("decision_no_change")
            return "matched"

        self._post_target_for_decision(dms, now)
        return "matched"

    # ── order planning / submission ──────────────────────────────────────

    def _post_target_for_decision(self, decision_ts_ms: int | None, now_ms: int) -> None:
        state = self.state
        assert state is not None
        if state["status"] != "running":
            return
        # Committed by the same write as the order intent or the skip below.
        state["pending_decision"] = None
        price = self.gate.reference_price()
        if price is None:  # nothing is posted before a fresh trade of this run
            state["retry_change"], state["retry_after_ms"] = True, 0
            state["last_target_handled_exposure"] = None
            target = float(state.get("target_exposure", 0.0) or 0.0)
            if state.get("blocked_change") != target:
                state["blocked_change"] = target
                state["counters"]["changes_skipped_safety"] += 1
                self._log("orders", {
                    "event": "skip", "reason": "no_price", "decision_ts_ms": decision_ts_ms,
                    "target_exposure": target,
                })
            self._persist("order_skip_no_price")
            return
        # Refresh equity/limits from current mark without recursing into action.
        self._refresh_equity(now_ms, allow_action=False, reason="decision")
        if state["status"] != "running":
            return
        equity = float(state.get("equity", 0.0))
        target = float(state.get("target_exposure", 0.0) or 0.0)
        desired = self._size(target, equity, price)
        floored = self._note_floor(decision_ts_ms, target, equity, desired, price, now_ms)
        current = float(state.get("position_qty", 0.0) or 0.0)
        state["expected_position_qty"] = desired
        plan = plan_delta(
            current,
            desired,
            price,
            size_increment=self.config.size_increment,
            min_notional=self.config.min_notional_usdt,
        )
        data_safe = self.gate.fresh(now_ms) and self._may_increase(now_ms)
        if plan.skip_reason == "min_notional":
            state["counters"]["changes_skipped_minimum"] += 1
            state["unfilled_since_ms"] = state["blocked_change"] = None
            state["last_target_handled_exposure"] = target
            self._log(
                "orders",
                {
                    "event": "skip",
                    "reason": "min_notional",
                    "decision_ts_ms": decision_ts_ms,
                    "side": "BUY" if desired > current else "SELL",
                    "delta_notional": plan.notional,
                    "target_exposure": target,
                    "current_qty": current,
                    "desired_qty": desired,
                    "price": price,
                },
            )
            self._log(
                "events",
                {
                    "event": "change_skipped_minimum",
                    "decision_ts_ms": decision_ts_ms,
                    "notional": plan.notional,
                    "price": price,
                },
            )
            self._persist("order_skip_min")
            return
        if plan.skip_reason == "zero_delta":
            state["unfilled_since_ms"] = state["blocked_change"] = None
            state["last_target_handled_exposure"] = target
            if abs(target) > 1e-12 and abs(desired) <= SIZE_EPS:
                state["counters"]["changes_skipped_rounding"] += 1
                self._log("orders", {
                    "event": "skip", "reason": "rounds_to_zero", "decision_ts_ms": decision_ts_ms,
                    "target_exposure": target, "desired_qty": desired, "current_qty": current,
                    "price": price,
                })
            self._persist("order_zero_delta")
            return
        if not safety_allows_change(current, desired, data_safe=data_safe):
            state["retry_change"] = True
            state["retry_after_ms"] = 0
            state["last_target_handled_exposure"] = None
            if state.get("blocked_change") != target:  # one line per blocked change
                state["blocked_change"] = target
                state["counters"]["changes_skipped_safety"] += 1
                self._log("orders", {
                    "event": "skip", "reason": "data_safety", "decision_ts_ms": decision_ts_ms,
                    "current_qty": current, "desired_qty": desired, "price": price,
                })
            self._persist("order_skip_safety")
            return

        side = plan.side or ("BUY" if plan.delta_qty > 0 else "SELL")
        best_bid, best_ask = self.gate.quote(now_ms)
        limit_price, price_events = choose_limit_price(
            side=side,
            last_price=price,
            best_bid=best_bid,
            best_ask=best_ask,
            price_increment=self.config.price_increment,
        )
        rejected = sum(1 for ev in price_events if ev["event"] == "rejected_post_only")
        reposted = sum(1 for ev in price_events if ev["event"] == "reposted")
        state["counters"]["orders_rejected"] += rejected
        state["counters"]["orders_reposted"] += reposted
        for ev in price_events:
            self._log(
                "orders",
                {
                    **ev,
                    "side": side,
                    "decision_ts_ms": decision_ts_ms,
                    "initial_price": round_price(price, self.config.price_increment),
                    **self.gate.quoted(),
                },
            )
        state["order_seq"] += 1
        cid = (f"MP-{self.account.account_id}-{int(decision_ts_ms or now_ms)}"
               f"-n{state['order_seq']}-r{rejected}")
        order = {
            "client_order_id": cid,
            "order_type": "LIMIT",
            "decision_ts_ms": int(decision_ts_ms) if decision_ts_ms is not None else None,
            "side": side,
            "quantity": float(plan.quantity),
            "remaining_qty": float(plan.quantity),
            "filled_qty": 0.0,
            "price": float(limit_price),
            "initial_price": round_price(price, self.config.price_increment),
            "status": "pending_submit",
            "reason": "change",
            "posted_ts_ms": int(now_ms),
            "tags": ["model-paper", f"decision:{decision_ts_ms}"],
            "reposts": rejected,
            "partial_flag": False,
            "target_exposure": target,
        }
        state["open_order"] = order
        state["last_order_cid"] = cid
        state["last_target_handled_exposure"] = target
        self._log(
            "orders",
            {
                "event": "intent",
                "client_order_id": cid,
                "order_type": "LIMIT",
                "side": side,
                "quantity": float(plan.quantity),
                "price": float(limit_price),
                "decision_ts_ms": decision_ts_ms,
                "current_qty": current,
                "desired_qty": desired,
                "delta_qty": plan.delta_qty,
                "equity": equity,
                "target_exposure": target,
                **({"minimum_floor": True} if floored else {}),
            },
        )
        self._persist("order_intent")
        if any(p.get("client_order_id") == cid for _, p in state.get("log_backlog") or []):
            order["held"] = True  # sent once the intent is on disk
            self._persist("order_held")
            return
        self._submit_resting(order, now_ms)

    # ── order events ─────────────────────────────────────────────────────

    def on_order_accepted(self, client_order_id: str, ts_ms: int | None = None) -> None:
        state = self.state
        if state is None:
            return
        order = state.get("open_order")
        if not order or order.get("client_order_id") != client_order_id:
            return
        if order.get("status") != "canceling":
            order["status"] = "open"
        else:
            order["accepted_while_canceling"] = True
        order["accepted_ts_ms"] = int(self._now(ts_ms))
        self._log(
            "orders",
            {
                "event": "accepted",
                "client_order_id": client_order_id,
                "status": order.get("status"),
            },
        )
        self._persist("order_accepted")

    def on_order_rejected(self, client_order_id: str, reason: str,
                          ts_ms: int | None = None) -> None:
        state = self.state
        if state is None:
            return
        now = self._now(ts_ms)
        order = state.get("open_order")
        if not order or order.get("client_order_id") != client_order_id:
            self._log(
                "orders",
                {
                    "event": "rejected_unknown",
                    "client_order_id": client_order_id,
                    "reason": str(reason),
                },
            )
            return
        state["counters"]["orders_rejected"] += 1
        self._log(
            "orders",
            {
                "event": "rejected",
                "client_order_id": client_order_id,
                "reason": str(reason),
                "status": order.get("status"),
            },
        )
        if "POST_ONLY" in str(reason).upper() or "TAKER" in str(reason).upper():
            reposts = int(order.get("reposts", 0)) + 1
            side = order["side"]
            current = float(state.get("position_qty", 0.0))
            remaining = float(order["remaining_qty"])
            after = current + (remaining if side == "BUY" else -remaining)
            price = self.gate.reference_price()
            if (reposts <= 5 and price is not None and self.gate.may_submit(now, current, after)
                    and (is_reduction(current, after) or self._may_increase(now))):
                best_bid, best_ask = self.gate.quote(now)
                limit, events = choose_limit_price(
                    side=side,
                    last_price=price,
                    best_bid=best_bid,
                    best_ask=best_ask,
                    price_increment=self.config.price_increment,
                )
                state["order_seq"] += 1
                new_cid = (f"MP-{self.account.account_id}-{int(order.get('decision_ts_ms') or now)}"
                           f"-n{state['order_seq']}-r{reposts}")
                order.update(
                    {
                        "client_order_id": new_cid,
                        "price": float(limit),
                        "status": "pending_submit",
                        "reposts": reposts,
                    }
                )
                state["last_order_cid"] = new_cid
                state["counters"]["orders_reposted"] += 1
                self._persist("order_reject_repost_intent")
                self.gate.submit_limit(self.port, now, current, order, remaining)
                order["status"] = "submitted"
                state["counters"]["orders_posted"] += 1
                self._log(
                    "orders",
                    {
                        "event": "reposted",
                        "client_order_id": new_cid,
                        "previous_client_order_id": client_order_id,
                        "side": side,
                        "quantity": float(order["remaining_qty"]),
                        "price": float(limit),
                        "status": "submitted",
                    },
                )
                self._persist("order_repost_submitted")
                return
        order["status"] = "rejected"
        state["open_order"] = None
        if order.get("order_type") == "LIMIT" and state["status"] == "running":
            state["retry_change"] = True
            state["retry_after_ms"] = now + RETRY_AFTER_REJECT_MS if self.gate.fresh(now) else 0
            state["interrupted_change"] = order.get("target_exposure")
            state["last_target_handled_exposure"] = None
        self._persist("order_rejected_terminal")

    def on_order_filled(self, fill: dict[str, Any], now_ms: int | None = None) -> None:
        state = self.state
        if state is None:
            return
        now = self._now(now_ms)
        cid = str(fill["client_order_id"])
        ts_ms = int(fill.get("ts_ms") or now)
        if cid == (state.get("restore", {}).get("restore_cid")):
            restore = state["restore"]
            restore["pending"] = False
            restore["completed_ts"] = int(now)
            previous = restore.get("previous_status") or "running"
            self._log(
                "events",
                {
                    "event": "restore_filled",
                    "client_order_id": cid,
                    "price": float(fill.get("price", restore.get("restore_price") or 0.0)),
                    "quantity": float(fill.get("quantity", restore.get("restore_qty") or 0.0)),
                },
            )
            state["status"] = previous
            self._persist("restore_filled")
            self._restore_open_order(now)
            return
        side = str(fill["side"])
        qty = float(fill["quantity"])
        price = float(fill["price"])
        commission = float(fill.get("commission", 0.0) or 0.0)
        updated = apply_fill_ledger(
            {
                "cash_usdt": state["cash_usdt"],
                "position_qty": state["position_qty"],
                "avg_entry_price": state["avg_entry_price"],
                "realized_pnl": state.get("realized_pnl", 0.0),
            },
            side,
            qty,
            price,
            commission,
        )
        state.update(updated)
        state["counters"]["fees_usdt"] = float(state["counters"]["fees_usdt"]) + commission
        state["counters"]["fill_events"] += 1
        state["counters"]["fills_count"] = int(state["counters"].get("fills_count", 0)) + 1
        self._log(
            "fills",
            {
                "event": "fill",
                "seq": state["counters"]["fill_events"],
                "client_order_id": cid,
                "side": side,
                "quantity": qty,
                "price": price,
                "commission": commission,
                "ts_ms": ts_ms,
                "liquidity_side": fill.get("liquidity_side"),
            },
        )
        order = state.get("open_order")
        if order and order.get("client_order_id") == cid and order.get("order_type") == "MARKET":
            order["filled_qty"] = round(float(order.get("filled_qty", 0.0)) + qty, 9)
            order["remaining_qty"] = round(max(0.0, float(order["quantity"]) - order["filled_qty"]), 9)
            if order["remaining_qty"] <= SIZE_EPS:
                state["open_order"] = None
            self._refresh_equity(now, allow_action=True, reason="close_fill")
            if state["status"] == "closing" and abs(state["position_qty"]) <= SIZE_EPS:
                self._complete_close(now)
            self._persist("close_fill")
            return
        if order and order.get("client_order_id") == cid:
            state["unfilled_since_ms"] = None
            order["filled_qty"] = round(float(order.get("filled_qty", 0.0)) + qty, 9)
            remaining = round(max(0.0, float(order["quantity"]) - float(order["filled_qty"])), 9)
            order["remaining_qty"] = remaining
            if remaining > SIZE_EPS:
                state["counters"]["partial_fill_events"] += 1
                if not order.get("partial_flag"):
                    order["partial_flag"] = True
                    state["counters"]["orders_partially_filled"] += 1
                order["status"] = "open" if order.get("status") != "canceling" else "canceling"
                self._refresh_equity(now, allow_action=True, reason="fill_partial")
                self._persist("fill_partial")
                return
            order["status"] = "filled"
            state["counters"]["orders_filled"] += 1
            state["unfilled_target"] = state["interrupted_change"] = None
            wait = max(0.0, (ts_ms - int(order.get("posted_ts_ms") or ts_ms)) / 1000.0)
            state["counters"]["wait_count"] += 1
            state["counters"]["wait_seconds_total"] = (
                float(state["counters"]["wait_seconds_total"]) + wait
            )
            state["counters"]["wait_seconds_max"] = max(
                float(state["counters"]["wait_seconds_max"]), wait
            )
            reason = order.get("reason") or "change"
            state["open_order"] = None
            self._log(
                "orders",
                {
                    "event": "filled",
                    "client_order_id": cid,
                    "side": side,
                    "quantity": float(order["quantity"]),
                    "price": price,
                    "reason": reason,
                    "status": "filled",
                    "wait_s": wait,
                },
            )
            pending = state.get("pending_decision")
            self._refresh_equity(now, allow_action=True, reason="fill")
            self._persist("fill")
            if pending and state["status"] == "running":
                self._post_target_for_decision(pending.get("decision_ts_ms"), now)
            return
        # Fill for an order not in open_order (e.g. late after cancel/flatten)
        self._refresh_equity(now, allow_action=True, reason="fill_late")
        self._persist("fill_late")

    def on_order_canceled(self, client_order_id: str, ts_ms: int | None = None) -> None:
        state = self.state
        if state is None:
            return
        order = state.get("open_order")
        if not order or order.get("client_order_id") != client_order_id:
            return
        self._finalize_cancel(client_order_id, self._now(ts_ms))

    def _finalize_cancel(self, client_order_id: str | None, now_ms: int,
                         *, restored: bool = False) -> None:
        state = self.state
        assert state is not None
        order = state.get("open_order")
        if not order or order.get("client_order_id") != client_order_id:
            return
        order["status"] = "canceled"
        ts = int(now_ms)
        wait = max(0.0, (ts - int(order.get("posted_ts_ms") or ts)) / 1000.0)
        if wait > 0 and float(order.get("filled_qty", 0.0)) > 0:
            state["counters"]["wait_count"] += 1
            state["counters"]["wait_seconds_total"] = (
                float(state["counters"]["wait_seconds_total"]) + wait
            )
            state["counters"]["wait_seconds_max"] = max(
                float(state["counters"]["wait_seconds_max"]), wait
            )
        state["counters"]["orders_canceled"] += 1
        self._log(
            "orders",
            {
                "event": "canceled",
                "client_order_id": client_order_id,
                "status": "canceled",
                "reason": order.get("cancel_reason"),
                "restored": restored,
            },
        )
        state["open_order"] = None
        if order.get("cancel_reason") is None and state["status"] == "running":
            state["retry_change"] = True  # cancelled by the engine, not by us
            state["retry_after_ms"] = ts + RETRY_AFTER_REJECT_MS
            state["last_target_handled_exposure"] = None
        pending = state.get("pending_decision")
        self._refresh_equity(now_ms, allow_action=True, reason="cancel")
        self._persist("order_canceled")
        if pending and state["status"] == "running":
            self._post_target_for_decision(pending.get("decision_ts_ms"), now_ms)

    # ── cancel / flatten / commands ──────────────────────────────────────

    def _begin_cancel_open_order(self, reason: str, now_ms: int, *, merge: bool) -> bool:
        state = self.state
        assert state is not None
        order = state.get("open_order")
        if not order or order.get("order_type") == "MARKET":
            return False
        if reason in ("manual_pause", "stop"):  # the owner withdrew it, not the market
            state["interrupted_change"] = None
        if reason == "manual_pause":
            state["unfilled_since_ms"] = None
        if order.get("held"):
            self._drop_held_order()
            self._persist("order_withheld")
            return True
        if order.get("status") == "canceling":
            return True
        if not merge and float(order.get("remaining_qty", 0.0)) > SIZE_EPS:
            state["last_target_handled_exposure"] = None
        if merge and float(order.get("remaining_qty", 0.0)) > SIZE_EPS:
            self._count_unfilled(order)
        if reason in ("market_data_stale", "decision_unavailable", "decision_stale") \
                and self._resting_increase(order):
            self.gate.revoke(order["client_order_id"])
        order["status"] = "canceling"
        order["cancel_reason"] = reason
        self._log(
            "orders",
            {
                "event": "cancel_request",
                "client_order_id": order["client_order_id"],
                "reason": reason,
                "status": "canceling",
            },
        )
        self._persist("order_cancel_request")
        self.port.cancel(order["client_order_id"])
        self._persist("order_cancel_sent")
        return True

    def process_command(self, command: str, now_ms: int | None = None) -> bool:
        state = self.state
        if state is None:
            return False
        now = self._now(now_ms)
        cmd = str(command).strip().lower()
        closing = state["closing"] if state["status"] == "closing" else None
        if cmd in ("pause", "resume") and state["status"] == "ended":
            self._log("events", {"event": "command_refused", "command": cmd, "reason": "ended"})
            self._persist("command_refused")
            return False
        if cmd == "pause":
            if closing:
                if closing["then"] == "running":
                    closing["then"] = "paused"
                    state["pause_reason"] = "manual_pause"
                    state["pending_decision"] = None
                    self._log("limits", {"event": "pause", "reason": "manual_pause"})
            elif state["status"] != "paused" or state.get("pause_reason") == "log_write_failed":
                state["status"] = "paused"
                state["pause_reason"] = "manual_pause"
                state["pending_decision"] = None
                state["retry_change"] = False
                self._log("limits", {"event": "pause", "reason": "manual_pause"})
                self._begin_cancel_open_order("manual_pause", now, merge=False)
            self._persist("command_pause")
            return True
        if cmd == "resume":
            if closing:
                self._log("events", {"event": "command_refused", "command": cmd, "reason": "closing"})
                self._persist("command_refused")
                return False
            if state["status"] in ("paused", "stopped"):
                state["status"] = "running"
                state["pause_reason"] = None
                state["last_target_handled_exposure"] = None
                breaches = state.get("pause_breaches") or []
                ack = dict(state.get("resume_ack") or {"day": None, "drawdown": False})
                if "day_loss_pause" in breaches:
                    ack["day"] = state.get("pause_day")
                if "drawdown_pause" in breaches:
                    ack["drawdown"] = True
                state["resume_ack"] = ack
                state["pause_breaches"] = []
                self._log("events", {"event": "resumed"})
            self._persist("command_resume")
            return True
        if cmd == "flatten":
            if state["status"] in ("running", "paused", "ended"):
                self._request_close("manual_flatten", state["status"], now)
            return True
        if cmd == "stop":
            if closing:  # the close continues at the next start
                self._log("events", {"event": "stopped", "status": "closing"})
                self._persist("command_stop")
                return True
            state["pending_decision"] = None
            self._begin_cancel_open_order("stop", now, merge=False)
            if state["status"] == "running":
                state["status"] = "stopped"
            self._log("events", {"event": "stopped", "status": state["status"]})
            self._persist("command_stop")
            return True
        if cmd == "start":
            if state["status"] == "stopped":
                state["status"] = "running"
                state["pause_reason"] = None
                self._persist("command_start")
            return True
        return False

    # ── funding ──────────────────────────────────────────────────────────

    def process_funding(self, now_ms: int | None = None) -> int:
        state = self.state
        if state is None:
            return 0
        now = self._now(now_ms)
        if self.gate.untrusted(now):
            return 0
        now = self.gate.exchange_time(now)
        last = state.get("funding", {}).get("last_settlement_ts")
        if last is None:
            state["funding"]["last_settlement_ts"] = int(now)
            self._persist("funding_init")
            return 0
        due = due_funding_settlements(
            int(last), int(now), self.config.funding_settlement_hours_utc
        )
        applied = 0
        for ts in due:
            finished, value = self._fetch(f"funding:{ts}", self.funding_provider, int(ts), now)
            rate, mark = value if isinstance(value, tuple) else (value, None)
            if not finished:
                break
            if rate is None or not math.isfinite(float(rate)):
                state["funding"]["last_error"] = f"rate_unavailable:{int(ts)}"
                self._log("events", {"event": "funding_unavailable", "settlement_ts_ms": int(ts)})
                self._persist("funding_unavailable")
                break
            rate = float(rate)
            price = float(mark or self._price_at(ts) or self.gate.mark())
            qty = self._position_at(ts)
            charge = 0.0
            if abs(qty) > SIZE_EPS and price > 0.0:
                charge = funding_charge_usdt(qty, price, rate)
                state["cash_usdt"] = float(state["cash_usdt"]) - charge
                state["counters"]["funding_usdt"] = (
                    float(state["counters"]["funding_usdt"]) + charge
                )
                state["counters"]["funding_count"] += 1
                state["funding"]["rates_count"] += 1
                if hasattr(self.port, "adjust_cash"):
                    try:
                        self.port.adjust_cash(-charge, int(ts))
                    except Exception:
                        pass
            sh = state.get("shadow") or {}
            sh_qty = self._position_at(ts, shadow=True)
            if abs(sh_qty) > SIZE_EPS and price > 0.0:
                sh_charge = funding_charge_usdt(sh_qty, price, rate)
                sh["cash_usdt"] = float(sh.get("cash_usdt", 0.0)) - sh_charge
                sh["funding_usdt"] = float(sh.get("funding_usdt", 0.0)) + sh_charge
                sh["equity"] = equity_from_ledger(sh, price)
            state["funding"]["last_settlement_ts"] = int(ts)
            state["funding"]["last_error"] = None
            self._log(
                "events",
                {
                    "event": "funding_settlement",
                    "settlement_ts_ms": int(ts),
                    "rate": rate,
                    "price": price,
                    "position_qty": qty,
                    "charge_usdt": charge,
                    "simulated": True,
                },
            )
            self._refresh_equity(now, allow_action=True, reason="funding")
            self._persist("funding")
            applied += 1
        return applied

    def _position_at(self, ts_ms: int, *, shadow: bool = False) -> float:
        """Position held at ``ts_ms``: today's minus every recorded fill after it."""
        state = self.state
        holder = state["shadow"] if shadow else state
        qty = float(holder.get("position_qty", 0.0) or 0.0)
        rows = read_records(self.store.paths.fills_path)
        rows += [r for kind, r in state.get("log_backlog") or [] if kind == "fills"]
        later: dict = {}
        for index, row in enumerate(rows):
            if bool(row.get("shadow")) == shadow and int(row.get("ts_ms") or 0) > int(ts_ms):
                seq = row.get("seq")
                if shadow or seq is None or seq <= state["counters"]["fill_events"]:
                    later[seq if seq is not None else index] = row
        for row in later.values():
            qty -= float(row["quantity"]) * (1.0 if row["side"] == "BUY" else -1.0)
        return round(qty, 9)

    def _price_at(self, ts_ms: int) -> float | None:
        """The bot's own minute price just before ``ts_ms``."""
        found = None
        for row in read_records(self.store.paths.equity_path):
            if 0 <= int(ts_ms) - int(row.get("ts_ms") or 0) <= 300_000 and row.get("price"):
                found = float(row["price"])
        return found

    # ── summary helpers ──────────────────────────────────────────────────

    def equity(self) -> float:
        assert self.state is not None
        return equity_mark(self.state)

    def snapshot(self) -> dict[str, Any]:
        state = self.state
        assert state is not None
        return deepcopy(state)
