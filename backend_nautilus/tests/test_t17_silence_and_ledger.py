"""T17 (S6/S20/S21): silence timer, protection without market ticks, ledger
close check against booked trades, paper delay baseline, and stale-watchdog
single-owner closes."""
from __future__ import annotations

import logging
import math
import time

import pytest

from backend_nautilus.live.data_pump import DataDelayMonitor
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _silence(s, v, ms, dt=50, step=None):
    """No quote and no trade: only clock timers, user stream and HTTP advance."""
    end = v.t + ms
    un = mx = 0
    while v.t < end:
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


def _elapsed_until(s, v, ms, done, dt=50):
    end = v.t + ms
    start = v.t
    un = mx = 0
    while v.t < end:
        v.run_to(min(end, v.t + dt))
        v.pump()
        if done(s, v):
            return v.t - start, mx
        if abs(v.pos) > 1e-9 and v.stops() + v.closes() + 1e-9 < abs(v.pos):
            un += dt
            mx = max(mx, un)
        else:
            un = 0
    return None, mx


# ── Item 1: N2, protection in a silent market ────────────────────────────
@DIRS
def test_refused_stop_retries_and_is_restored_during_silence(tmp_path, direction):
    s, v = R8._make(tmp_path, direction)
    v.fail["stop"] = lambda c: D.err(-1008, "overloaded") if v.t < 2000 else None
    D.enter(s, v, 1000)
    R8._run(s, v, 1100)
    assert v.stops() == 0
    mx = _silence(s, v, 40_000)
    assert v.stops() + 1e-9 >= abs(v.pos) > 0, v.reqt
    assert mx <= 3_000, (mx, v.reqt)
    assert not D.problems(s, v), D.problems(s, v)


@DIRS
def test_stop_refused_until_fallback_closes_during_silence(tmp_path, direction):
    s, v = R8._make(tmp_path, direction)
    v.fail["stop"] = lambda c: D.err(-1008, "overloaded")
    D.enter(s, v, 1000)
    R8._run(s, v, 1100)
    elapsed, mx = _elapsed_until(
        s, v, 40_000,
        lambda s, v: abs(v.pos) < 1e-9 and R8._net(v) == pytest.approx(0.0),
    )
    assert elapsed is not None, (v.pos, v.reqt)
    assert mx <= 8_000, (mx, v.reqt)
    assert not D.problems(s, v), D.problems(s, v)


@DIRS
def test_vanished_stop_is_repaired_during_silence(tmp_path, direction):
    s, v = R8._open(tmp_path, direction, 12_000)
    stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
    stop["live"] = False  # vanished at the venue, report lost
    mx = _silence(s, v, 40_000)
    assert v.stops() + 1e-9 >= abs(v.pos) > 0, (mx, v.reqt)
    assert mx <= 15_000, (mx, v.reqt)
    assert not D.problems(s, v), D.problems(s, v)


@DIRS
def test_entry_and_partial_fill_slices_are_protected_during_silence(tmp_path, direction):
    s, v = R8._make(
        tmp_path, direction, entry=[(5, .05), (40, .05)],
    )
    v.fail["stop"] = lambda c: D.err(-1008, "overloaded") if v.t < 2000 else None
    D.enter(s, v, 1000)
    # The second entry slice arrives only through the user stream (t=1040).
    mx = _silence(s, v, 40_000)
    assert abs(v.pos) == pytest.approx(0.1)
    assert v.stops() + 1e-9 >= abs(v.pos), (mx, v.reqt)
    assert mx <= 3_000, (mx, v.reqt)
    assert not D.problems(s, v), D.problems(s, v)


@DIRS
def test_tp1_resize_retries_during_silence_and_keeps_cover(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    s, v = R8._open(tmp_path, direction, 16_500)
    t0 = v.t
    # Replacement stops are refused until the silence timer retries them.
    v.fail["stop"] = lambda c: D.err(-1008, "overloaded") if v.t < t0 + 2_500 else None
    v.at(500, lambda: v.price(50_000.0 + sg * 510.0))  # TP1 fills (user stream)
    mx = _silence(s, v, 8_000)
    assert mx <= 200, (mx, v.reqt)
    assert v.stops() == pytest.approx(0.05, abs=1e-9), (
        v.stops(), abs(v.pos), v.reqt,
    )
    assert not D.problems(s, v), D.problems(s, v)


@DIRS
def test_no_double_request_when_tick_and_timer_share_the_millisecond(tmp_path, direction):
    s, v = R8._make(tmp_path, direction)
    v.fail["stop"] = lambda c: D.err(-1008, "overloaded") if v.t < 1_400 else None
    D.enter(s, v, 1000)
    R8._run(s, v, 1100)
    # Ticks every 250 ms coincide with the timer's own 250 ms grid.
    D.run(s, v, v.t, v.t + 6_000, 50_000.0, 250)
    stops = [t for t, k, c in v.reqt if k == "stop"]
    assert len(stops) == len(set(stops)), v.reqt
    assert v.stops() + 1e-9 >= abs(v.pos) > 0
    assert not D.problems(s, v), D.problems(s, v)


@DIRS
def test_silence_exchange_time_uses_offset_advances_and_never_goes_back(tmp_path, direction):
    s, v = D.make(tmp_path, direction)
    v.sign = 1 if direction == "LONG" else -1
    s._live_clock_offset_provider = lambda: -2000.0  # local minus exchange
    owner = s._protection_owner()
    calls = []
    orig = owner.service

    def service(**kw):
        calls.append((kw.get("now_ms"), kw.get("source")))
        return orig(**kw)

    owner.service = service
    D.enter(s, v, 1000)
    calls.clear()
    end = v.t + 1_500
    while v.t < end:
        v.run_to(v.t + 50)
        v.pump()
    timers = [now for now, source in calls if source == "timer"]
    assert len(timers) >= 3, calls
    steps = [b - a for a, b in zip(timers, timers[1:])]
    assert all(step == pytest.approx(250.0) for step in steps), timers
    # local clock B+t minus offset (-2000) = exchange B+t+2000
    assert timers[0] == pytest.approx((B + 1_250.0) + 2_000.0, abs=50.0)
    # A data tick with an older exchange timestamp must not move schedules back.
    old_ts_ms = v.t - 500
    s.on_trade_tick(
        __import__(
            "backend_nautilus.tests.test_intrabar_partial_entries",
            fromlist=["_trade_tick"],
        )._trade_tick(old_ts_ms, 50_000.0),
    )
    calls.clear()
    end = v.t + 1_000
    while v.t < end:
        v.run_to(v.t + 50)
        v.pump()
    later = [now for now, source in calls if source == "timer"]
    assert later and min(later) >= max(timers)


def test_timer_stop_is_idempotent_and_a_new_session_timers_again(tmp_path):
    s, v = D.make(tmp_path / "one", "LONG")
    D.enter(s, v, 1000)
    clock = v.clock
    assert "rtb_live_intrabar_silence" in list(clock.timer_names or [])
    s.stop()
    s.stop()
    assert "rtb_live_intrabar_silence" not in list(clock.timer_names or [])
    # A fresh session installs its own timer and still services silence.
    s2, v2 = D.make(tmp_path / "two", "LONG")
    v2.fail["stop"] = lambda c: D.err(-1008, "overloaded") if v2.t < 2_000 else None
    D.enter(s2, v2, 1000)
    R8._run(s2, v2, 1100)
    mx = _silence(s2, v2, 10_000)
    assert mx <= 3_000 and v2.stops() + 1e-9 >= abs(v2.pos)


# ── Item 2: stream loss, user stream alive or both, and return ───────────
@DIRS
def test_market_stream_lost_user_stream_alive_stop_fills_during_silence(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    s, v = R8._open(tmp_path, direction, 16_500)
    v.at(1_000, lambda: v.price(50_000.0 - sg * 300.0))
    elapsed, mx = _elapsed_until(
        s, v, 5_000,
        lambda s, v: abs(v.pos) < 1e-9 and R8._net(v) == pytest.approx(0.0),
    )
    assert elapsed is not None and elapsed <= 1_500, (elapsed, v.reqt)
    assert not D.problems(s, v), D.problems(s, v)


@DIRS
def test_both_streams_lost_position_is_reconciled_during_silence(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    s, v = R8._open(tmp_path, direction, 16_500)
    v.drop = lambda m: True
    v.at(1_000, lambda: v.price(50_000.0 - sg * 300.0))
    elapsed, mx = _elapsed_until(
        s, v, 30_000,
        lambda s, v: (
            abs(v.pos) < 1e-9
            and R8._net(v) == pytest.approx(0.0)
            and not D.problems(s, v)
            and all(
                r.get("status") == "CLOSED"
                for r in s.native_trade_history
            )
        ),
    )
    assert elapsed is not None and elapsed <= 25_000, (elapsed, v.reqt)
    assert not D.problems(s, v), D.problems(s, v)


@DIRS
def test_return_after_40s_beyond_stop_closes_once_and_before_watchdog(tmp_path, direction):
    sg = 1 if direction == "LONG" else -1
    s, v = R8._open(tmp_path, direction, 16_500)
    # Both streams lost for 40 s, price only moves when data return.
    v.drop = lambda m: True
    t0 = v.t
    while v.t < t0 + 40_000:
        v.run_to(min(t0 + 40_000, v.t + 50))
        v.pump()
    v.drop = None
    # Return with a price beyond the stop.
    D.tick(s, v, v.t + 50, 50_000.0 - sg * 300.0)
    elapsed, _ = _elapsed_until(
        s, v, 2_000,
        lambda s, v: abs(v.pos) < 1e-9 and R8._net(v) == pytest.approx(0.0),
    )
    assert elapsed is not None and elapsed <= 1_500, (elapsed, v.reqt)
    assert not D.problems(s, v), D.problems(s, v)
    closes = v.req["close"]
    assert closes <= 1, v.reqt
    assert v.t - t0 < 120_000  # before the stale-position watchdog threshold


@DIRS
def test_watchdog_flatten_does_not_send_a_second_close(tmp_path, direction):
    from nautilus_trader.model.identifiers import InstrumentId

    import scripts.run_live_nautilus as runner

    s, v = R8._open(tmp_path, direction, 16_500)
    # A close already in flight through the protection owner.
    assert s._submit_native_exit(
        D.ExitSignal("max_hold_time", v.px), v.px, B + v.t,
    )
    v.pump()
    owner = s._protection_owner()
    assert owner.close_in_flight and owner._has_live_market_close()
    runner._flatten_strategy_position(
        s, InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
    )
    # Let any scheduled HTTP run.
    v.run_to(v.t + 100)
    v.pump()
    closes = [c for t, k, c in v.reqt if k == "close"]
    assert len(closes) == 1, v.reqt
    # With no close in flight, the watchdog routes one close through protection.
    s2, v2 = R8._open(tmp_path / "two", direction, 16_500)
    before2 = v2.req["close"]
    runner._flatten_strategy_position(
        s2, InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
    )
    assert s2._protection_owner().close_in_flight
    v2.pump()
    v2.run_to(v2.t + 100)
    v2.pump()
    assert v2.req["close"] == before2 + 1, v2.reqt


# ── Item 3: ledger close check against booked trades ────────────────────
@DIRS
def test_ledger_close_check_fills_missing_exit_and_logs_critical(
    tmp_path, direction, monkeypatch,
):
    from backend_nautilus.signals import yaml_signal_strategy as ys_mod

    critical = []
    orig_critical = ys_mod.logger.critical

    def capture_critical(msg, *args, **kwargs):
        try:
            critical.append(msg % args if args else str(msg))
        except Exception:
            critical.append(str(msg))
        return orig_critical(msg, *args, **kwargs)

    monkeypatch.setattr(ys_mod.logger, "critical", capture_critical)
    s, v = R8._make(
        tmp_path, direction,
        entry=[(5, .05), (40, .05)], close=[(20, .05)],
        stop=lambda q: [(4, .05)],
    )
    s._live_mass_status_reconciler.request_read()
    D.tick(s, v, 1000, 50_000.0)
    D.run(s, v, 1000, 2000, 50_000.0, 50)
    n = [0]

    def drop_second_entry_trade(m):
        if (
            m["e"] == "ORDER_TRADE_UPDATE"
            and m["o"]["x"] == "TRADE"
            and not m["o"]["R"]
        ):
            n[0] += 1
            return n[0] == 2
        return False

    v.drop = drop_second_entry_trade
    D.enter(s, v, 3000)
    D.run(s, v, 3000, 3110, 50_000.0, 50)
    v.drop = None
    # The entry order is closed in the cache while its second slice is lost:
    # the close fill can no longer be attached to it.
    entry_order = next(o for o in v.o.values() if o["c"].endswith("-1"))
    v.otu(entry_order, "CANCELED", "CANCELED")
    v.pump()
    s._submit_native_exit(
        D.ExitSignal("max_hold_time", 50_000.0), 50_000.0, B + v.t,
    )
    v.pump()
    sg = 1 if direction == "LONG" else -1
    v.price(50_000.0 - sg * 300.0)
    D.run(s, v, v.t, v.t + 600, 50_000.0, 50)
    s._live_mass_status_reconciler.request_read()
    D.run(s, v, v.t, v.t + 30_000, 50_000.0, 100)
    assert not D.problems(s, v), D.problems(s, v)
    fills = s._native_session_booked_fills()
    booked_cash = math.fsum(
        (1.0 if f["side"] == "SELL" else -1.0) * f["qty"] * f["price"]
        - f["commission"]
        for f in fills
    )
    rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
    ledger = math.fsum(float(r.get("realized_pnl") or 0.0) for r in rows)
    assert ledger == pytest.approx(booked_cash, abs=0.02)
    assert all(r.get("exit_fill_quantity") for r in rows)
    assert any(
        "ledger at position close differs from booked trades" in m
        for m in critical
    ), critical
    assert s._native_current_equity == pytest.approx(100_000.0 + ledger, abs=0.02)


# ── Item 4: paper (no clock offset) sustained delay baseline ─────────────
def _play_delay(real_fn, seconds=80.0):
    now = [0.0]
    mon = DataDelayMonitor(now_fn=lambda: now[0])
    held = []
    for i in range(int(seconds * 10)):
        t = i / 10.0
        now[0] = t
        for kind, extra in (("quote", 0.0), ("trade", 20.0)):
            exchange = 10**18 + int((t * 1000) * 1e6)
            local = exchange + int((real_fn(t) + extra) * 1e6)
            mon.record(kind, exchange, local)
        held.append(mon.entry_hold_active())
    return held


def test_paper_without_clock_offset_keeps_holding_a_delay_longer_than_15s():
    held = _play_delay(lambda t: 150.0 + (2000.0 if 30.0 <= t < 55.0 else 0.0))
    assert not any(held[: int(30 * 10)])
    # 19 s into the delay, past the old 15 s sliding window: still held.
    assert held[int(49 * 10)]
    # When the real delay ends the normal stream releases entries.
    assert not any(held[int(56 * 10):])


def test_paper_without_clock_offset_healthy_stream_is_never_held():
    held = _play_delay(lambda t: 150.0, seconds=120.0)
    assert not any(held)


# ── Shutdown close booking and incomplete result (T17/S6, testnet evidence) ─
def _shutdown_publisher(strategy, tmp_path):
    import argparse

    import scripts.run_live_nautilus as runner

    publisher = runner._PublisherThread(
        strategy=strategy,
        registry=__import__(
            "backend_nautilus.registry.adapter", fromlist=["RegistryAdapter"],
        ).RegistryAdapter(),
        args=argparse.Namespace(strategy="shutdown_probe", testnet=True, session_id="tn"),
        start_ts=time.time(),
        initial_capital=100_000.0,
        snapshot_file=str(tmp_path / "snapshot.json"),
        snapshot_file_tmp=str(tmp_path / "snapshot.json.tmp"),
        reconciliation=None,
    )
    return publisher


def test_incomplete_shutdown_result_is_declared_not_a_wrong_number(tmp_path):
    import scripts.run_live_nautilus as runner

    class _StubStrategy:
        _sim = None
        _current_position = object()
        _pending_native_exit = {"reason": "end_of_data_force_close"}
        _native_current_equity = 99_998.0

        def _shutdown_close_needs_booking(self):
            return True

        def reconcile_shutdown_close_from_cache(self):
            return False

        def native_trades_for_metrics(self):
            return [{
                "id": 1, "status": "OPEN", "pnl_net": 0.0,
                "entry_price": 50_000.0, "exit_price": 0.0,
            }]

    stub = _StubStrategy()
    reason = runner._wait_for_shutdown_close_booking(
        stub, None, wait_s=0.05,
    )
    assert reason and "shutdown_close_not_booked" in reason
    publisher = _shutdown_publisher(stub, tmp_path)
    publisher._shutdown_incomplete_reason = reason
    publisher.write_final_snapshot()
    import json

    snap = json.loads((tmp_path / "snapshot.json").read_text(encoding="utf-8"))
    assert snap["status"] == "offline"
    assert snap.get("result_incomplete") is True
    assert reason in snap.get("result_incomplete_reason", "")
    assert snap.get("pnl_total") is None
    assert snap.get("pnl_pct") is None


def test_real_tradingnode_stop_books_shutdown_close_with_real_fills(tmp_path):
    """Real TradingNode + Sandbox stop sequence: on_stop closes while the
    strategy is already stopped; the bounded shutdown wait books the cached
    fills into the ledger/snapshot/saved state."""
    import asyncio
    import json
    from decimal import Decimal

    import scripts.run_live_nautilus as runner
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.tests import test_event_trading_live as L
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.live.sandbox_factory import SandboxLiveExecClientFactory
    from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
    from nautilus_trader.common.actor import Actor
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.common.providers import InstrumentProvider
    from nautilus_trader.config import LiveDataClientConfig, TradingNodeConfig
    from nautilus_trader.live.data_client import LiveMarketDataClient
    from nautilus_trader.live.factories import LiveDataClientFactory
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.model.data import QuoteTick, TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import ClientId, InstrumentId, TraderId, TradeId, Venue

    async def run():
        instrument = make_instrument(taker_fee=0.055 / 100.0, maker_fee=0.02 / 100.0)
        registry = RegistryAdapter()
        name = "t17_shutdown_long"
        strat = L._make_sandbox_strategy(
            tmp_path, name, direction="LONG", entry_order="market", mode="interval",
        )
        strat._config.registry = registry
        strat._config.live_mode = True
        events = []
        base = L._BASE_MS

        def pair(ts_ms, price=50_000.0, side="BUYER"):
            events.append(("quote", ts_ms, price, price, "1000.000", "1000.000"))
            events.append(("trade", ts_ms, price, side, "0.001", f"T-{ts_ms}"))

        pair(base)
        pair(base + 1_000)
        pair(base + 1_500)
        pair(base + 2_000)

        class DataConfig(LiveDataClientConfig, frozen=True):
            script_id: str = ""

        class DataClient(LiveMarketDataClient):
            def __init__(self, loop, client_name, config, msgbus, cache, clock):
                super().__init__(
                    loop=loop, client_id=ClientId(client_name), venue=Venue("BINANCE"),
                    msgbus=msgbus, cache=cache, clock=clock,
                    instrument_provider=InstrumentProvider(), config=config,
                )
                self._sub_trade = self._sub_quote = self._started = False
                self.done = False

            async def _connect(self):
                pass

            async def _disconnect(self):
                pass

            async def _subscribe_trade_ticks(self, command):
                self._sub_trade = True
                self._maybe_start()

            async def _subscribe_quote_ticks(self, command):
                self._sub_quote = True
                self._maybe_start()

            async def _subscribe_bars(self, command):
                pass

            async def _unsubscribe_bars(self, command):
                pass

            async def _unsubscribe_trade_ticks(self, command):
                pass

            async def _unsubscribe_quote_ticks(self, command):
                pass

            def _maybe_start(self):
                if not self._started and self._sub_trade and self._sub_quote:
                    self._started = True
                    self.create_task(self._publish())

            async def _publish(self):
                await asyncio.sleep(0.05)
                for item in events:
                    if item[0] == "quote":
                        _, ts_ms, bid, ask, bs, asz = item
                        ts = ts_ms * 1_000_000
                        self._handle_data(QuoteTick(
                            instrument_id=instrument.id,
                            bid_price=instrument.make_price(bid),
                            ask_price=instrument.make_price(ask),
                            bid_size=instrument.make_qty(float(bs)),
                            ask_size=instrument.make_qty(float(asz)),
                            ts_event=ts, ts_init=ts,
                        ))
                    else:
                        _, ts_ms, price, side, size, tid = item
                        ts = ts_ms * 1_000_000
                        self._handle_data(TradeTick(
                            instrument_id=instrument.id,
                            price=instrument.make_price(price),
                            size=instrument.make_qty(float(size)),
                            aggressor_side=AggressorSide.BUYER if side == "BUYER" else AggressorSide.SELLER,
                            trade_id=TradeId(tid), ts_event=ts, ts_init=ts,
                        ))
                    await asyncio.sleep(0.005)
                await asyncio.sleep(0.05)
                self.done = True

        class Factory(LiveDataClientFactory):
            @staticmethod
            def create(loop, name, config, msgbus, cache, clock, **kwargs):
                return DataClient(loop, name, config, msgbus, cache, clock)

        class Publisher(Actor):
            def __init__(self):
                super().__init__()
                self._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

            def on_start(self):
                self.subscribe_trade_ticks(self._instrument_id)

            def on_trade_tick(self, tick):
                ts_ms = int(tick.ts_event // 1_000_000)
                registry.set("ohlcv_close", float(tick.price))
                registry.set("entry_ready", ts_ms >= base + 1_000)

        node_config = TradingNodeConfig(
            trader_id=TraderId("LIVE-T17-001"),
            logging=LoggingConfig(log_level="ERROR"),
            data_clients={"BINANCE": DataConfig(script_id="shutdown")},
            exec_clients={"BINANCE": SandboxExecutionClientConfig(
                venue="BINANCE", oms_type="NETTING", account_type="MARGIN",
                base_currency="USDT", starting_balances=["100000 USDT"],
                default_leverage=Decimal("5"),
                bar_execution=False, trade_execution=False,
            )},
            timeout_connection=2.0, timeout_disconnection=2.0, timeout_post_stop=0.2,
        )
        loop = asyncio.get_running_loop()
        node = TradingNode(config=node_config, loop=loop)
        node.add_data_client_factory("BINANCE", Factory)
        node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
        node.build()
        node.kernel.cache.add_instrument(instrument)
        node.trader.add_actor(Publisher())
        node.trader.add_strategy(strat)
        nodes.append(node)
        task = asyncio.create_task(node.run_async())
        try:
            deadline = loop.time() + 5.0
            while loop.time() < deadline:
                if strat._current_position is not None and strat._native_open_trade is not None:
                    break
                await asyncio.sleep(0.01)
            assert strat._current_position is not None, "position did not open"
            # Real Nautilus stop sequence: on_stop submits the market close; the
            # strategy is stopped while its fills arrive into the cache.
            await node.stop_async()
            await asyncio.wait_for(task, timeout=5.0)
            reason = runner._wait_for_shutdown_close_booking(strat, None, wait_s=2.0)
            assert reason is None, reason
            rows = [r for r in strat.native_trade_history if isinstance(r, dict)]
            assert rows, "no ledger row"
            row = rows[-1]
            assert row["status"] == "CLOSED"
            assert row["exit_reason"] == "end_of_data_force_close"
            assert float(row.get("exit_fill_quantity") or 0.0) == pytest.approx(
                float(row["entry_quantity"]), abs=1e-9,
            )
            assert float(row.get("exit_price") or 0.0) > 0.0
            assert float(row.get("exit_fee") or 0.0) > 0.0
            assert abs(float(row["realized_pnl"])) > 0.0
            assert strat._current_position is None
            assert strat._pending_native_exit is None
            ledger = math.fsum(float(r.get("realized_pnl") or 0.0) for r in rows)
            assert strat._native_current_equity == pytest.approx(100_000.0 + ledger, abs=0.02)
            publisher = _shutdown_publisher(strat, tmp_path)
            publisher._initial_capital = 100_000.0
            publisher.write_final_snapshot()
            snap = json.loads((tmp_path / "snapshot.json").read_text(encoding="utf-8"))
            assert snap["status"] == "offline"
            assert "result_incomplete" not in snap
            assert snap["pnl_total"] == pytest.approx(ledger, abs=0.02)
            last = snap["trade_history"][-1]
            assert last["status"] == "CLOSED"
            assert last["exit_price"] > 0.0
            assert last["pnl_net"] == pytest.approx(float(row["realized_pnl"]), abs=0.01)
            runner._save_state(
                str(tmp_path / "state.json"), name, strat._native_current_equity, None,
            )
            state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
            assert state["capital"] == pytest.approx(strat._native_current_equity, abs=0.01)
            assert state["position"] is None
        finally:
            if not task.done():
                task.cancel()

    nodes = []
    try:
        asyncio.run(run())
    finally:
        for n in nodes:
            try:
                n.dispose()
            except Exception:
                pass
