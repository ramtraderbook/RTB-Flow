"""Nautilus Strategy bridging public market data to a PaperSession."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import json
from pathlib import Path
import time
from typing import Any, Callable

from nautilus_trader.model.data import QuoteTick, TradeTick
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.identifiers import ClientOrderId, InstrumentId
from nautilus_trader.trading.config import StrategyConfig
from nautilus_trader.trading.strategy import Strategy

from .config import AccountConfig, BotConfig, INSTRUMENT_ID
from .decisions import read_decision_source
from .sandbox import get_active_client
from .session import PaperSession
from .state import PaperStateStore


class ModelPaperStrategy(Strategy):
    """Paper-only strategy: consumes frozen decisions, posts post-only limits."""

    def __init__(
        self,
        *,
        bot_config: BotConfig,
        account: AccountConfig,
        store: PaperStateStore,
        decision_source: str | Path,
        session: PaperSession | None = None,
        port: Any = None,
        now_fn: Callable[[], int] | None = None,
        wall_fn: Callable[[], int] | None = None,
        poll_interval_s: float | None = None,
        funding_provider: Callable[[int], float | None] | None = None,
        dry_run: bool = False,
    ) -> None:
        super().__init__(
            StrategyConfig(strategy_id=f"MODEL-PAPER-{account.account_id}")
        )
        self.bot_config = bot_config
        self.account = account
        self.store = store
        self.decision_source = Path(decision_source)
        self._now_fn = now_fn if now_fn is not None else (lambda: int(time.time() * 1000))
        self._wall_fn = wall_fn  # the heartbeat is read by others, so wall time
        self.poll_interval_s = float(
            poll_interval_s if poll_interval_s is not None else bot_config.poll_interval_s
        )
        self.dry_run = bool(dry_run)
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID)
        self._instrument = None
        self._started = False
        self.stop_requested = False
        self._loop: asyncio.AbstractEventLoop | None = None
        if session is not None:
            self.session = session
            if port is not None:
                self.session.port = port
            else:
                self.session.port = self
        else:
            self.session = PaperSession(
                bot_config,
                account,
                store,
                self,
                now_fn=self._now_fn,
                funding_provider=funding_provider,
                dry_run=dry_run,
            )

    # ── Nautilus lifecycle ───────────────────────────────────────────────

    def on_start(self) -> None:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        if self._loop is not None:
            self.session.schedule = lambda delay: self._loop and self._loop.call_later(
                delay, self._flush_logs_safely)
        self._instrument = self.cache.instrument(self._instrument_id)
        if self._instrument is None:
            raise RuntimeError(f"instrument not found: {self._instrument_id}")
        self.subscribe_trade_ticks(self._instrument_id)
        self.subscribe_quote_ticks(self._instrument_id)
        now = int(self._now_fn())
        client = get_active_client()
        if client is not None:
            client.gate = self.session.gate  # one view of the market for fills too
        self.session.start(now)
        self.session.state["decision_source"] = str(self.decision_source)
        self._started = True
        interval = timedelta(seconds=max(self.poll_interval_s, 0.02))
        self.clock.set_timer(
            name=f"model-paper-poll-{self.account.account_id}",
            interval=interval,
            callback=self._on_timer,
            fire_immediately=False,
        )
        # First poll immediately so a fresh decision source is picked up soon.
        self.poll_now(now)

    def on_stop(self) -> None:
        self._loop = None
        try:
            self.session._update_data_safety_market(int(self._now_fn()))
            self.session._persist("on_stop")
        except Exception:
            pass

    def _on_timer(self, event) -> None:
        # Live clock timers fire on their own thread; state has one writer thread.
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._poll_safely)

    def _flush_logs_safely(self) -> None:
        if self._loop is None:
            return
        try:
            self.session.flush_logs(int(self._now_fn()))
        except Exception:
            pass  # the next poll tries again and surfaces the error

    def _poll_safely(self) -> None:
        if self._loop is None:
            return
        try:
            self.poll_now()
        except Exception as exc:  # keep the node alive; surface in state
            try:
                self.session._log(
                    "events",
                    {"event": "poll_error", "error": f"{type(exc).__name__}: {exc}"},
                )
                self.session._persist("poll_error")
            except Exception:
                pass

    # ── market data ──────────────────────────────────────────────────────

    def on_trade_tick(self, tick: TradeTick) -> None:
        if tick.instrument_id != self._instrument_id:
            return
        if not self._started:
            return
        ts_ms = int(tick.ts_event) // 1_000_000
        try:
            self.session.on_tick(float(tick.price), ts_ms, int(self._now_fn()), float(tick.size),
                                 trade_id=str(tick.trade_id), side=str(tick.aggressor_side))
        except Exception as exc:
            self.session._log(
                "events",
                {"event": "tick_error", "error": f"{type(exc).__name__}: {exc}"},
            )

    def on_quote_tick(self, tick: QuoteTick) -> None:
        if tick.instrument_id != self._instrument_id:
            return
        if not self._started:
            return
        ts_ms = int(tick.ts_event) // 1_000_000
        self.session.on_quote(float(tick.bid_price), float(tick.ask_price), ts_ms,
                              int(self._now_fn()))

    # ── execution port interface ─────────────────────────────────────────

    def submit_limit(self, *, client_order_id: str, side: str, quantity: float,
                     price: float, tags: tuple[str, ...] = ()) -> None:
        self._submit_limit_from_session(
            client_order_id=client_order_id,
            side=side,
            quantity=quantity,
            price=price,
            tags=tags,
        )

    def _submit_limit_from_session(self, *, client_order_id: str, side: str,
                                   quantity: float, price: float,
                                   tags: tuple[str, ...] = ()) -> None:
        order_side = OrderSide.BUY if str(side).upper() == "BUY" else OrderSide.SELL
        inst = self.cache.instrument(self._instrument_id)
        qty = inst.make_qty(f"{float(quantity):.3f}")
        px = inst.make_price(float(price))
        order = self.order_factory.limit(
            instrument_id=self._instrument_id,
            order_side=order_side,
            quantity=qty,
            price=px,
            time_in_force=TimeInForce.GTC,
            post_only=True,
            client_order_id=ClientOrderId(str(client_order_id)),
            tags=list(tags),
        )
        self.submit_order(order)

    def submit_market(self, *, client_order_id: str, side: str, quantity: float,
                      tags: tuple[str, ...] = (), price: float | None = None) -> None:
        self._submit_market_from_session(
            client_order_id=client_order_id,
            side=side,
            quantity=quantity,
            tags=tags,
            price=price,
        )

    def _submit_market_from_session(self, *, client_order_id: str, side: str,
                                    quantity: float, tags: tuple[str, ...] = (),
                                    price: float | None = None) -> None:
        client = get_active_client()
        if price is not None and client is not None:
            client.set_take_price(client_order_id, price)
        order_side = OrderSide.BUY if str(side).upper() == "BUY" else OrderSide.SELL
        inst = self.cache.instrument(self._instrument_id)
        qty = inst.make_qty(f"{float(quantity):.3f}")
        order = self.order_factory.market(
            instrument_id=self._instrument_id,
            order_side=order_side,
            quantity=qty,
            client_order_id=ClientOrderId(str(client_order_id)),
            tags=list(tags),
        )
        self.submit_order(order)

    def cancel(self, client_order_id: str) -> None:
        self._cancel_from_session(str(client_order_id))

    def _cancel_from_session(self, client_order_id: str) -> None:
        order = self.cache.order(ClientOrderId(str(client_order_id)))
        if order is None or order.is_closed:
            self.session.on_order_canceled(str(client_order_id), int(self._now_fn()))
            return
        self.cancel_order(order)

    def adjust_cash(self, delta_usdt: float, ts_ms: int | None = None) -> None:
        self._adjust_cash_from_session(delta_usdt)

    def _adjust_cash_from_session(self, delta_usdt: float) -> None:
        client = get_active_client()
        if client is not None:
            client.adjust_cash(float(delta_usdt))

    def prepare_restore(self, price: float, quantity: float) -> None:
        client = get_active_client()
        if client is not None:
            now_ns = int(self._now_fn()) * 1_000_000
            client.prepare_restore_book(float(price), float(quantity), ts_ns=now_ns)

    # ── Nautilus order events ────────────────────────────────────────────

    def on_order_accepted(self, event) -> None:
        self.session.on_order_accepted(
            str(event.client_order_id),
            int(self._now_fn()),
        )

    def on_order_rejected(self, event) -> None:
        self.session.on_order_rejected(
            str(event.client_order_id),
            str(getattr(event, "reason", "rejected")),
            int(self._now_fn()),
        )

    def on_order_denied(self, event) -> None:
        self.on_order_rejected(event)

    def on_order_canceled(self, event) -> None:
        self.session.on_order_canceled(
            str(event.client_order_id),
            int(self._now_fn()),
        )

    def on_order_filled(self, event) -> None:
        commission = getattr(event, "commission", None)
        if commission is not None and hasattr(commission, "as_double"):
            commission_value = float(commission.as_double())
        elif commission is not None:
            try:
                commission_value = float(commission)
            except Exception:
                commission_value = 0.0
        else:
            commission_value = 0.0
        side = "BUY" if event.order_side == OrderSide.BUY else "SELL"
        fill = {
            "client_order_id": str(event.client_order_id),
            "side": side,
            "quantity": float(event.last_qty),
            "price": float(event.last_px),
            "commission": commission_value,
            "ts_ms": int(event.ts_event) // 1_000_000,
            "liquidity_side": str(getattr(event, "liquidity_side", "")),
        }
        self.session.on_order_filled(fill, int(self._now_fn()))

    # ── polling ──────────────────────────────────────────────────────────

    def _process_control_files(self, now_ms: int) -> None:
        control = self.store.paths.control_dir
        mapping = {
            "pause.request": "pause",
            "resume.request": "resume",
            "flatten.request": "flatten",
            "stop.request": "stop",
            "start.request": "start",
        }
        for filename, command in mapping.items():
            path = control / filename
            if not path.is_file():
                continue
            try:
                raw = path.read_text(encoding="utf-8").strip()
            except OSError:
                raw = ""
            try:
                path.unlink()
            except OSError:
                pass
            self.session._log(
                "events",
                {"event": "control_command", "command": command, "detail": raw[:200]},
            )
            self.session.process_command(command, now_ms)
            if command == "stop":
                self.stop_requested = True

    def _check_engine_position(self, now_ms: int) -> None:
        state = self.session.state
        if not state or state.get("status") == "ended":
            return
        if state.get("restore", {}).get("pending"):
            return
        try:
            net = self.portfolio.net_position(self._instrument_id)
            engine_qty = float(net or 0.0)
        except Exception:
            return
        expected = float(state.get("position_qty", 0.0) or 0.0)
        tol = max(float(self.bot_config.size_increment) * 0.5, 1e-9)
        mismatch = abs(engine_qty - expected) > tol
        if mismatch or state.get("engine", {}).get("mismatch"):
            self.session.check_engine_position(engine_qty, now_ms)
        else:
            state["engine"]["position_qty"] = engine_qty
            state["engine"]["last_check_ts"] = int(now_ms)
            state["engine"]["mismatch"] = False

    def poll_now(self, now_ms: int | None = None) -> None:
        if not self._started or self.session.state is None:
            return
        now = int(now_ms if now_ms is not None else self._now_fn())
        beat = int(self._wall_fn()) if self._wall_fn and now_ms is None else now
        self.session.state["last_heartbeat_ts"] = beat
        if self.session.state["status"] == "restoring":
            self.session._persist("heartbeat_restoring")
            return
        self._process_control_files(now)
        if self.session.state["status"] == "stopped":
            self.session._persist("heartbeat_stopped")
            return
        self.session.consume_source(read_decision_source(self.decision_source), now)
        self.session.check_decision_age(now)
        self.session.maintain(now)
        self.session.log_equity(now)
        if self.session.state["status"] != "stopped":
            try:
                self.session.process_funding(now)
            except Exception as exc:
                self.session._log(
                    "events",
                    {"event": "funding_error", "error": f"{type(exc).__name__}: {exc}"},
                )
            self._check_engine_position(now)
            self.session.state["last_heartbeat_ts"] = beat
            self.session._persist("heartbeat")
