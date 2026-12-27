"""T20 (S6/S20/S21): late data does not starve ticks, clock steps do not
delay protection, the live exposure cadence is 5 s and the timer runs on the
event loop of a real node."""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace as NS

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


@DIRS
@pytest.mark.parametrize("late_ms", [150, 300, 700, 1500])
def test_both_targets_are_placed_with_data_1500ms_late(tmp_path, direction, late_ms):
    s, v = R8._make(tmp_path, direction)
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    for t in range(1_000, 12_000, 50):
        v.run_to(t)
        s.on_trade_tick(D.H._trade_tick(t - late_ms, 50_000.0))
        s.on_quote_tick(D.H._quote(t - late_ms, 50_000.0))
        v.pump()
    assert sum(o["q"] for o in R8._targets(v)) == pytest.approx(abs(v.pos)) and v.pos


@DIRS
@pytest.mark.parametrize("step", [60_000, -60_000])
@pytest.mark.parametrize("quiet", [True, False])
def test_a_60s_clock_step_never_delays_a_retry_over_2s(tmp_path, direction, step, quiet):
    s, v = R8._open(tmp_path, direction, 16_500)
    body = s._run_live_intrabar_silence_timer
    until = 36_500 if step > 0 else 10**9
    s._run_live_intrabar_silence_timer = lambda ts: body(
        ts + (step * 1_000_000 if v.t < until else 0))

    def go(ms):
        if quiet:
            end, worst, gap = v.t + ms, 0, 0
            while v.t < end:
                v.run_to(v.t + 50)
                v.pump()
                gap = gap + 50 if v.stops() + v.closes() + 1e-9 < abs(v.pos) else 0
                worst = max(worst, gap)
            return worst
        v.mx = 0
        D.run(s, v, v.t, v.t + ms, 50_000.0, 50)
        return v.mx

    go(25_000)
    t0 = v.t
    stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
    stop["live"] = False
    v.algo(stop, "CANCELED")
    assert go(20_000) <= 2_000
    assert v.stops() == pytest.approx(abs(v.pos)) and not D.problems(s, v)


@DIRS
def test_late_data_do_not_delay_a_refused_stop_retry(tmp_path, direction):
    """B3: with data 700 ms late the exchange clock still advances for retries."""
    s, v = R8._make(tmp_path, direction)
    v.fail["stop"] = lambda c: D.err(-1008, "overloaded") if v.t < 4_000 else None
    D.enter(s, v)
    for t in range(1_100, 6_000, 50):
        v.run_to(t)
        s.on_trade_tick(D.H._trade_tick(t - 700, 50_000.0))
        s.on_quote_tick(D.H._quote(t - 700, 50_000.0))
        v.pump()
    assert v.pos and v.stops() + 1e-9 >= abs(v.pos)
    assert not D.problems(s, v)


def test_real_node_timer_runs_on_the_event_loop_thread_and_disposes(tmp_path):
    """W2: real TradingNode + LiveClock (not TestClock) timer thread identity."""
    from decimal import Decimal

    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.live.sandbox_factory import SandboxLiveExecClientFactory
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.tests import test_event_trading_live as L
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
    from nautilus_trader.model.identifiers import (
        ClientId, InstrumentId, TraderId, TradeId, Venue,
    )

    async def run():
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
        registry = RegistryAdapter()
        name = "t20_thread_timer"
        strat = L._make_sandbox_strategy(
            tmp_path, name, direction="LONG", entry_order="market", mode="interval",
        )
        strat._config.registry = registry
        strat._config.live_mode = True
        loop = asyncio.get_running_loop()
        seen_threads = []
        body = strat._run_live_intrabar_silence_timer
        strat._run_live_intrabar_silence_timer = lambda ts: (
            seen_threads.append(threading.get_ident()), body(ts))
        base = L._BASE_MS
        events = []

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
                for i in range(12):
                    ts = (base + i * 100) * 1_000_000
                    self._handle_data(QuoteTick(
                        instrument_id=instrument.id,
                        bid_price=instrument.make_price(50_000.0),
                        ask_price=instrument.make_price(50_001.0),
                        bid_size=instrument.make_qty(1000.0),
                        ask_size=instrument.make_qty(1000.0),
                        ts_event=ts, ts_init=ts,
                    ))
                    self._handle_data(TradeTick(
                        instrument_id=instrument.id,
                        price=instrument.make_price(50_000.0),
                        size=instrument.make_qty(0.001),
                        aggressor_side=AggressorSide.BUYER,
                        trade_id=TradeId(f"T20-{i}"), ts_event=ts, ts_init=ts,
                    ))
                    await asyncio.sleep(0.12)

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
                registry.set("ohlcv_close", float(tick.price))
                registry.set("entry_ready", False)

        node = TradingNode(config=TradingNodeConfig(
            trader_id=TraderId("LIVE-T20-001"),
            logging=LoggingConfig(log_level="ERROR"),
            data_clients={"BINANCE": DataConfig(script_id="t20")},
            exec_clients={"BINANCE": SandboxExecutionClientConfig(
                venue="BINANCE", oms_type="NETTING", account_type="MARGIN",
                base_currency="USDT", starting_balances=["100000 USDT"],
                default_leverage=Decimal("5"), bar_execution=False,
                trade_execution=False,
            )},
            timeout_connection=2.0, timeout_disconnection=2.0,
            timeout_post_stop=0.2,
        ), loop=loop)
        node.add_data_client_factory("BINANCE", Factory)
        node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
        node.build()
        node.kernel.cache.add_instrument(instrument)
        node.trader.add_actor(Publisher())
        node.trader.add_strategy(strat)
        nodes.append(node)
        task = asyncio.create_task(node.run_async())
        try:
            deadline = loop.time() + 8.0
            while loop.time() < deadline and len(seen_threads) < 1:
                await asyncio.sleep(0.05)
            assert seen_threads, "the real LiveClock timer never ran"
            assert set(seen_threads) == {threading.get_ident()}
            assert "rtb_live_intrabar_silence" in list(
                strat.clock.timer_names or [],
            )
            # Stop and dispose with the timer pending.
            await node.stop_async()
            await asyncio.wait_for(task, timeout=5.0)
        finally:
            if not task.done():
                task.cancel()

    nodes = []
    try:
        asyncio.run(run())
    finally:
        for node in nodes:
            try:
                node.dispose()
            except Exception:
                pass


def test_production_launcher_installs_5s_exposure_cadence(monkeypatch):
    from backend_nautilus.live import mass_status

    called = {}
    monkeypatch.setattr(
        mass_status, "install_periodic_mass_status",
        lambda *a, **k: (
            called.update(k),
            NS(request_read=lambda: None),
        )[1],
    )
    node = NS(
        kernel=NS(exec_engine=object()),
        get_event_loop=lambda: None,
    )
    log = NS(info=lambda *a: None, warning=lambda *a: None, error=lambda *a: None)
    runner._install_intrabar_mass_status(NS(), node, [object()], None, log)
    assert called.get("exposure_interval_s") == 5.0


# ── S6/S21: the live exchange clock is unreachable from Replay ─────────────

def _closed_trades(strat):
    return [row for row in strat.native_trade_history if row.get("status") == "CLOSED"]


def _raise_live_clock(*_args, **_kwargs):
    raise AssertionError("_live_exchange_now_ms reached outside live intrabar")


def _interval_trailing_replay(tmp_path, name):
    from backend_nautilus.tests.test_intrabar_evaluation import _run_cli_batch_engine

    specs = [(0, 50_000.0, "BUYER"), (1_000, 50_000.0, "BUYER")]
    for k in range(1, 21):
        specs.append((
            1_000 + k * 100, round(50_000.0 + 200.0 * k / 20, 1), "BUYER",
        ))
    for ms in range(3_000, 12_001, 1_000):
        specs.append((ms, 50_200.0, "BUYER"))
    extras = {
        "cooldown_seconds": 3600,
        "max_daily_trades": 1,
        "take_profit": {"type": "rr_ratio", "value": 100.0},
        "exit_config": {
            "trailing": {
                "enabled": True, "type": "percentage",
                "trailing_pct": 0.1, "trailing_activation_rr": 0.05,
            },
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 5,
        },
    }
    return _run_cli_batch_engine(
        tmp_path / name, "t20_clock_guard", mode="interval", direction="LONG",
        specs=specs, decision_ms=1_000, extras=extras,
    )


def test_replay_and_bar_close_never_reach_the_live_exchange_clock(tmp_path, monkeypatch):
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    from backend_nautilus.tests.test_t19_time_stop import _run_bar_close_replay

    engine, strat = _interval_trailing_replay(tmp_path, "interval_base")[0:2]
    try:
        interval_base = _closed_trades(strat)
        assert interval_base, strat.native_trade_history
        assert interval_base[-1]["exit_reason"] == "max_hold_time", interval_base
        assert strat._strategies["t20_clock_guard"].exit_config.trailing_enabled
    finally:
        engine.dispose()

    bar_engine, bar_strat = _run_bar_close_replay(
        tmp_path / "bar_base", "t20_bar_close", decision_ms=1_000,
    )
    try:
        bar_base = _closed_trades(bar_strat)
        assert bar_base, bar_strat.native_trade_history
    finally:
        bar_engine.dispose()

    monkeypatch.setattr(
        YAMLSignalStrategy, "_live_exchange_now_ms", _raise_live_clock,
    )

    engine, strat = _interval_trailing_replay(tmp_path, "interval_guard")[0:2]
    try:
        assert _closed_trades(strat) == interval_base
    finally:
        engine.dispose()

    bar_engine, bar_strat = _run_bar_close_replay(
        tmp_path / "bar_guard", "t20_bar_close", decision_ms=1_000,
    )
    try:
        assert _closed_trades(bar_strat) == bar_base
    finally:
        bar_engine.dispose()


@pytest.mark.parametrize("evaluation", [
    {"mode": "interval", "interval_seconds": 1},
    {"mode": "on_change"},
    ...,
])
def test_live_exchange_clock_refuses_when_not_live_intrabar(tmp_path, evaluation):
    from backend_nautilus.tests.test_intrabar_evaluation import _make_wired_strategy

    strat = _make_wired_strategy(
        tmp_path, "t20_clock_refuses", evaluation=evaluation,
    )
    with pytest.raises(RuntimeError, match="live intrabar only"):
        strat._live_exchange_now_ms(1_000.0)
