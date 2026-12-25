"""T15: trade identity proof, bounded stale answers, clock-independent delay,
pump FIFO with bounded queues, and constant-cost superseded quotes."""
from __future__ import annotations

import asyncio
import random
import time
from collections import Counter

import msgspec
import pytest

from backend_nautilus.live.data_pump import DataDelayMonitor, install_data_pump
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


@DIRS
def test_stale_agreeing_answers_do_not_drop_the_proof(tmp_path, direction):  # S19, V2
    s, v = R8._open(tmp_path, direction, 20_500)
    query, late, since = v.query_futures_position_risk, v.pos, v.t

    async def old(symbol=None, **_):
        rows = await query(symbol)
        if v.t < since + 25_000:  # stale across several 10 s counted reads
            return [msgspec.structs.replace(rows[0], positionAmt="%.3f" % late)]
        return rows
    v.query_futures_position_risk = old
    R8._lose_slice(v, R8._targets(v)[0], .02)
    R8._run(s, v, since + 90_000)
    assert R8._net(v) == pytest.approx(v.pos)


@DIRS
def test_unproved_difference_holds_entries_and_is_visible(tmp_path, direction):  # S19, item 5
    from backend_nautilus.live import mass_status

    s, v = R8._open(tmp_path, direction, 12_000)
    query = v.query_futures_position_risk

    async def half(symbol=None, **_):
        return [msgspec.structs.replace(
            (await query(symbol))[0], positionAmt="%.3f" % (v.pos / 2),
        )]
    v.query_futures_position_risk = half
    R8._run(s, v, 90_000)
    status = s._live_mass_status_reconciler.status()
    assert status["unproved_difference"] is True
    assert status["entries_held"] is True
    assert status["unproved_in_a_row"] >= 1
    now_ms = D.B + v.t
    reason = s._intrabar_entry_guards_reason(now_ms, now_ms * 1_000_000, 50_000.0)
    assert reason == "mass_status_unproved", reason
    # Protection (exits and stops) is not held by the entry guard.
    from backend_nautilus.signals.exit_manager import ExitSignal
    before = v.req["close"]
    assert s._submit_native_exit(
        ExitSignal("max_hold_time", v.px), v.px, D.B + v.t,
    )
    v.pump()
    assert v.req["close"] > before


def _clock_run(offset_fn, real_fn, t_end=120.0):
    """One quote and one trade every 100 ms; local = exchange + real + offset."""
    now = [0.0]
    mon = DataDelayMonitor(now_fn=lambda: now[0])
    held = []
    for i in range(int(t_end * 10)):
        t = i / 10.0
        now[0] = t
        for kind, extra in (("quote", 0.0), ("trade", 20.0)):
            exchange = 10**18 + int((t * 1000) * 1e6)
            local = exchange + int((real_fn(t) + extra + offset_fn(t)) * 1e6)
            mon.record(kind, exchange, local)
        held.append(mon.entry_hold_active())
    return held, mon


def test_clock_offset_does_not_hold_or_hide_a_real_burst():  # S21, item 4
    normal = lambda t: 150.0
    burst = lambda t: 150.0 + (3000.0 if 40.0 <= t < 50.0 else 0.0)
    small = lambda t: 150.0 + (1500.0 if 40.0 <= t < 50.0 else 0.0)

    held, _ = _clock_run(lambda t: 2000.0, normal)
    assert not any(held), "2 s ahead clock must not hold entries"
    held, _ = _clock_run(lambda t: 900.0, normal)
    assert not any(held), "0.9 s ahead clock must not hold entries"
    held, _ = _clock_run(lambda t: -2000.0, normal)
    assert not any(held), "2 s behind clock must not hold entries on normal data"

    held, _ = _clock_run(lambda t: 0.0, burst)
    assert held[int(45 * 10)]
    held, _ = _clock_run(lambda t: -2000.0, burst)
    assert held[int(45 * 10)]
    held, _ = _clock_run(lambda t: -2000.0, small)
    assert held[int(45 * 10)], "a 1.5 s burst must not be hidden by a 2 s behind clock"
    held, _ = _clock_run(lambda t: 600.0, small)
    assert held[int(45 * 10)]

    # Slow drift and a step jump adapt; entries are not held for the session.
    held, _ = _clock_run(lambda t: min(600.0, t * 1.0), normal)
    assert not any(held), "slow clock drift must not hold entries"
    held, _ = _clock_run(lambda t: 2000.0 if t >= 20.0 else 0.0, normal)
    assert not held[int(19.0 * 10)]
    assert not held[int(110.0 * 10)], "a clock step must not hold entries for the session"

    # An explicit exchange-clock offset makes the measured delay clock-free.
    now = [0.0]
    mon = DataDelayMonitor(now_fn=lambda: now[0], clock_offset_fn=lambda: 2000.0)
    ex = 10**18
    mon.record("quote", ex, ex + int((150.0 + 2000.0) * 1e6))
    assert mon.stats()["quote"]["baseline_ms"] < 500.0
    assert mon.entry_hold_active() is False


def _prog(seed):
    r = random.Random(seed)
    ts = 10 ** 9
    out = []
    for n in range(r.randint(5, 300)):
        ts += r.choice([0, 0, 0, 10 ** 6, 10 ** 6, 3 * 10 ** 6])
        t = ts - (r.choice([0] * 9 + [5 * 10 ** 6]))
        i = int(r.random() < .3)
        out.append((r.choice("qqqqt"), i, t, n, r.random() < .02))
    return out, r.choice([2, 7, 100000]), r.choice(["stop", "stop", "stop_mid", "cancel_mid", "restart"]), r.random() < .5, r.random()


async def _pump_play(pump, seed):
    from nautilus_trader.live.data_engine import LiveDataEngine
    from nautilus_trader.live.config import LiveDataEngineConfig
    from nautilus_trader.cache.cache import Cache
    from nautilus_trader.common.component import MessageBus, LiveClock
    from nautilus_trader.model.identifiers import TraderId, InstrumentId, TradeId
    from nautilus_trader.model.data import QuoteTick, TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.objects import Price, Quantity
    import backend_nautilus.live.data_pump as DP

    items = [
        InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
        InstrumentId.from_str("ETHUSDT-PERP.BINANCE"),
    ]

    def Q(i, t, n):
        return QuoteTick(items[i], Price.from_str(f"{50000 + n % 7}.0"),
                         Price.from_str(f"{50001 + n % 7}.0"),
                         Quantity.from_str("1"), Quantity.from_str("1"), t, n)

    def T(i, t, n):
        return TradeTick(items[i], Price.from_str("50000.0"),
                         Quantity.from_str("1"), AggressorSide.BUYER,
                         TradeId(str(n + 1)), t, n)

    P, qs, end, wait, frac = _prog(seed)
    loop = asyncio.get_running_loop()
    c = LiveClock()
    de = LiveDataEngine(
        loop=loop, msgbus=MessageBus(trader_id=TraderId("A-1"), clock=c),
        cache=Cache(), clock=c, config=LiveDataEngineConfig(qsize=qs),
    )
    H, X = [], []
    de._handle_data = lambda d: H.append((type(d).__name__, d.ts_init))
    de._handle_queue_exception = lambda e, q: X.append((str(e), q))
    if pump:
        DP.install_data_pump(de, slice_s=[.002, 1e-9, 0][seed % 3])
    de.start()
    await asyncio.sleep(0)
    k = int(len(P) * frac)
    for n, (kd, i, t, m, _b) in enumerate(P):
        de.process((Q if kd == "q" else T)(i, t, m))
        if wait and n % 13 == 0:
            await asyncio.sleep(0)
        if n == k and end == "stop_mid":
            de.stop()
        if n == k and end == "cancel_mid":
            await asyncio.sleep(.001)
            de.kill()
    for _ in range(1500):
        await asyncio.sleep(0)
    if end == "restart":
        de.stop()
        for _ in range(400):
            await asyncio.sleep(0)
        de.reset()
        de.start()
        for j in range(20):
            de.process(Q(0, 10 ** 12 + j, 10000 + j))
        for _ in range(400):
            await asyncio.sleep(0)
    if end in ("stop", "restart"):
        de.stop()
    for _ in range(600):
        await asyncio.sleep(0)
    task = de.get_data_queue_task()
    return H, X, None if task is None else task.done()


def test_pump_matches_stock_order_with_bounded_small_queues():
    for seed in range(32):
        stock = asyncio.run(_pump_play(False, seed))
        pumped = asyncio.run(_pump_play(True, seed))
        end = _prog(seed)[2]
        same = stock[0] == pumped[0] and stock[1] == pumped[1] and stock[2] == pumped[2]
        if end == "cancel_mid":
            same = (
                pumped[0] == stock[0][:len(pumped[0])]
                or stock[0] == pumped[0][:len(stock[0])]
            )
        assert same, (seed, end, stock, pumped)


def test_equal_timestamp_quotes_cost_is_linear():
    from nautilus_trader.live.data_engine import LiveDataEngine
    from nautilus_trader.live.config import LiveDataEngineConfig
    from nautilus_trader.cache.cache import Cache
    from nautilus_trader.common.component import MessageBus, LiveClock
    from nautilus_trader.model.identifiers import TraderId, InstrumentId
    from nautilus_trader.model.data import QuoteTick
    from nautilus_trader.model.objects import Price, Quantity

    async def cost(n):
        loop = asyncio.get_running_loop()
        c = LiveClock()
        de = LiveDataEngine(
            loop=loop, msgbus=MessageBus(trader_id=TraderId("A-1"), clock=c),
            cache=Cache(), clock=c, config=LiveDataEngineConfig(qsize=100000),
        )
        done = 0
        de._handle_data = lambda d: None
        install_data_pump(de)
        de.start()
        await asyncio.sleep(0)
        i = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        ns = 10 ** 9 * 10 ** 6
        xs = [
            QuoteTick(i, Price.from_str("50000.0"), Price.from_str("50001.0"),
                      Quantity.from_str("1"), Quantity.from_str("1"), ns, ns)
            for _ in range(n)
        ]
        de._handle_data = lambda d: None
        pump = de._data_pump
        t0 = time.perf_counter()
        for x in xs:
            de.process(x)
        while pump.stats()["processed"] < n:
            await asyncio.sleep(0)
        return time.perf_counter() - t0

    elapsed = asyncio.run(cost(20_000))
    assert elapsed < 3.0, elapsed


@DIRS
def test_synthetic_algo_fill_is_not_booked_twice_by_trade_identity(tmp_path, direction):
    from nautilus_trader.model.enums import LiquiditySide
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Money

    s, v = R8._open(tmp_path, direction, 16_500)
    target = R8._targets(v)[0]
    cache_order = v.cache.order(
        __import__("nautilus_trader.model.identifiers", fromlist=["ClientOrderId"])
        .ClientOrderId(target["c"]),
    )
    instrument = v.inst
    v.client.generate_order_filled(
        strategy_id=cache_order.strategy_id,
        instrument_id=cache_order.instrument_id,
        client_order_id=cache_order.client_order_id,
        venue_order_id=cache_order.venue_order_id,
        venue_position_id=None,
        trade_id=TradeId("ALGO-777"),
        order_side=cache_order.side,
        order_type=cache_order.order_type,
        last_qty=instrument.make_qty(0.02),
        last_px=instrument.make_price(50_000.0),
        quote_currency=instrument.quote_currency,
        commission=Money(0, instrument.quote_currency),
        liquidity_side=LiquiditySide.TAKER,
        ts_event=(D.B + v.t + 1_000) * 1_000_000,
    )
    v.pump()
    cache_order = v.cache.order(cache_order.client_order_id)
    assert float(cache_order.filled_qty) == pytest.approx(0.02, abs=1e-9)
    trade = msgspec.convert(dict(
        symbol="BTCUSDT", id=777, orderId=target["oid"],
        commission="0.0", commissionAsset="USDT", price="50000.0",
        qty="0.020", time=D.B + v.t + 1_000,
        buyer=target["S"] == "BUY", maker=False, side=target["S"],
        positionSide="BOTH",
    ), D.BinanceUserTrade)
    reconciler = s._live_mass_status_reconciler
    booked = reconciler._book_missing_session_trades([trade], float(D.B + v.t + 2_000))
    assert booked == 0
    cache_order = v.cache.order(cache_order.client_order_id)
    assert float(cache_order.filled_qty) == pytest.approx(0.02, abs=1e-9)


@DIRS
def test_trades_visible_later_than_position_recovers_within_bound(tmp_path, direction):
    from backend_nautilus.live.mass_status import (
        PROOF_ANCHOR_HISTORY_MS, VISIBLE_REPAIR_BOUND_MS,
    )

    s, v = R8._open(tmp_path, direction, 16_500)
    original = v.query_user_trades

    async def lagged(*a, **k):
        rows = await original(*a, **k)
        cutoff = D.B + v.t - 8_000
        return [r for r in rows if int(r.time) <= cutoff]
    v.query_user_trades = lagged
    R8._lose_slice(v, R8._targets(v)[0], .02)
    wrong = [0, 0]
    matched_at = [None]

    def cb(t):
        if abs(R8._net(v) - v.pos) > 1e-9:
            wrong[0] += 50
            wrong[1] = max(wrong[1], wrong[0])
        else:
            wrong[0] = 0
            if matched_at[0] is None and wrong[1] > 0:
                matched_at[0] = t
    D.run(s, v, v.t, v.t + 70_000, 50_000.0, 50, cb)
    assert R8._net(v) == pytest.approx(v.pos)
    assert matched_at[0] is not None
    # Visible difference repaired within the stated bound (trade lags 8 s).
    assert wrong[1] <= 8_000 + VISIBLE_REPAIR_BOUND_MS, wrong
    assert wrong[1] <= PROOF_ANCHOR_HISTORY_MS + VISIBLE_REPAIR_BOUND_MS


@DIRS
def test_trades_visible_before_position_recovers_within_bound(tmp_path, direction):
    from backend_nautilus.live.mass_status import (
        PROOF_ANCHOR_HISTORY_MS, VISIBLE_REPAIR_BOUND_MS,
    )

    s, v = R8._open(tmp_path, direction, 20_500)
    query, late, since = v.query_futures_position_risk, v.pos, v.t

    async def old(symbol=None, **_):
        rows = await query(symbol)
        if v.t < since + 12_000:
            return [msgspec.structs.replace(rows[0], positionAmt="%.3f" % late)]
        return rows
    v.query_futures_position_risk = old
    R8._lose_slice(v, R8._targets(v)[0], .02)
    wrong = [0, 0]

    def cb(t):
        if abs(R8._net(v) - v.pos) > 1e-9:
            wrong[0] += 50
            wrong[1] = max(wrong[1], wrong[0])
        else:
            wrong[0] = 0
    D.run(s, v, v.t, since + 70_000, 50_000.0, 50, cb)
    assert R8._net(v) == pytest.approx(v.pos)
    assert wrong[1] <= 12_000 + VISIBLE_REPAIR_BOUND_MS, wrong
    assert wrong[1] <= PROOF_ANCHOR_HISTORY_MS + VISIBLE_REPAIR_BOUND_MS


def test_pump_equal_timestamp_quotes_are_not_superseded():
    from backend_nautilus.tests import test_t14_data_pump as H

    async def go():
        iid = H._instrument().id
        eng = H._Engine()
        install_data_pump(eng)
        quotes = [H._quote(iid, 1000) for _ in range(3)]
        for q in quotes:
            await eng._data_queue.put(q)
        await eng._data_queue.put(None)
        await asyncio.wait_for(eng._run_data_queue(), 2.0)
        assert eng.handled == quotes
        assert eng.flags == [False, False, False], eng.flags
    asyncio.run(go())


def test_strategy_monitor_uses_the_adapter_clock_offset(tmp_path):
    def _instrument():
        from backend_nautilus.data.catalog_helpers import make_instrument
        return make_instrument(taker_fee=0.00055, maker_fee=0.0002)

    from backend_nautilus.tests.test_intrabar_evaluation import _make_wired_strategy
    strat = _make_wired_strategy(
        tmp_path, "t15_clock_wire",
        evaluation={"mode": "interval", "interval_seconds": 1},
    )
    strat._config.live_mode = True
    strat._native_bracket_exits = True
    strat._sim = None
    strat._instrument_id = _instrument().id
    strat._live_clock_offset_provider = lambda: 2000.0
    mon = strat._live_data_delay_monitor()
    ex = 10 ** 18
    mon.record("quote", ex, ex + int((150.0 + 2000.0) * 1e6))
    stats = mon.stats()
    assert stats["clock_offset_ms"] == 2000.0
    assert stats["quote"]["baseline_ms"] < 500.0
    assert mon.entry_hold_active() is False


def test_mass_status_installation_exposes_the_clock_offset_provider(monkeypatch):
    from types import SimpleNamespace as NS
    from backend_nautilus.live import mass_status
    from scripts.run_live_nautilus import _install_intrabar_mass_status

    monkeypatch.setattr(
        mass_status, "install_periodic_mass_status",
        lambda *a, **k: NS(request_read=lambda: None),
    )
    strategy = NS()
    client = NS(rtb_clock_offset_ms=lambda: 123.0)
    node = NS(kernel=NS(exec_engine=object()), get_event_loop=lambda: None)
    log = NS(info=lambda *a: None, warning=lambda *a: None)
    _install_intrabar_mass_status(strategy, node, [client], None, log)
    assert strategy._live_clock_offset_provider() == 123.0
