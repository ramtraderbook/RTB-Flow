"""T14 follow-up: hold expiry/L2 scope, baseline, stats cost, name collision, pump bound."""
from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace

import pytest

from backend_nautilus.live import data_pump
from backend_nautilus.live.data_pump import DataDelayMonitor, install_data_pump


class _Engine:
    def __init__(self, maxsize=3):
        self._data_queue = asyncio.Queue(maxsize=maxsize)
        self._sentinel = None
        self._log = logging.getLogger("test.t14.followup")
        self.handled = []
        self.errors = []

    async def _run_data_queue(self):
        raise AssertionError("stock loop")

    def data_qsize(self):
        return self._data_queue.qsize()

    def _handle_data(self, data):
        self.handled.append(data)

    def _handle_queue_exception(self, exc, queue_name):
        self.errors.append((exc, queue_name))


def _mon(use_l2=True):
    now = [100.0]
    mon = DataDelayMonitor(use_l2=use_l2, now_fn=lambda: now[0])
    return mon, now


def test_hold_expires_after_late_order_event_and_l2_only_for_strategies_using_it():
    ttl = data_pump.DELAY_HOLD_TTL_S
    mon, now = _mon(use_l2=True)
    mon.record_ms("quote", 150.0)
    mon.record_ms("order_events", 150.0)
    mon.record_ms("order_events", 900.0)
    now[0] += 0.1
    mon.record_ms("quote", 150.0)  # normal live stream does not make old order wait eternal
    assert mon.entry_hold_active() is True
    now[0] = 100.0 + ttl + 0.2
    assert mon.entry_hold_active() is False

    mon2, now2 = _mon(use_l2=True)
    mon2.record_ms("quote", 150.0)
    mon2.record_ms("l2", 150.0)
    mon2.record_ms("l2", 900.0)
    now2[0] += 0.1
    mon2.record_ms("quote", 150.0)
    assert mon2.entry_hold_active() is True
    now2[0] = 100.0 + ttl + 0.2
    assert mon2.entry_hold_active() is False

    mon3, now3 = _mon(use_l2=False)
    mon3.record_ms("l2", 150.0)
    mon3.record_ms("l2", 1200.0)
    assert mon3.entry_hold_active() is False


def test_live_stream_hold_released_by_first_normal_quote_or_trade_and_expires_when_stream_stops():
    ttl = data_pump.DELAY_HOLD_TTL_S
    mon, now = _mon()
    mon.record_ms("quote", 150.0)
    mon.record_ms("trade", 150.0)
    mon.record_ms("trade", 900.0)
    assert mon.entry_hold_active() is True
    now[0] += 0.05
    mon.record_ms("quote", 150.0)  # first normal live sample releases it
    assert mon.entry_hold_active() is False

    mon2, now2 = _mon()
    mon2.record_ms("trade", 150.0)
    mon2.record_ms("quote", 150.0)
    mon2.record_ms("quote", 900.0)
    now2[0] += 0.05
    mon2.record_ms("trade", 150.0)
    assert mon2.entry_hold_active() is False

    # A stream that stops after a high sample must expire.
    mon3, now3 = _mon()
    mon3.record_ms("quote", 150.0)
    now3[0] += 0.05
    mon3.record_ms("quote", 900.0)
    assert mon3.entry_hold_active() is True
    now3[0] = 100.05 + ttl + 0.01
    assert mon3.entry_hold_active() is False


def test_sustained_delay_does_not_flicker_between_kinds():
    mon, now = _mon()
    for kind in ("quote", "trade", "order_events", "l2"):
        mon.record_ms(kind, 150.0)
    kinds = ("quote", "trade", "order_events", "l2")
    for step in range(50):
        now[0] = 100.0 + step * 0.05
        mon.record_ms(kinds[step % len(kinds)], 900.0)
        assert mon.entry_hold_active() is True, step


def test_baseline_comes_down_after_bad_start_does_not_creep_up_and_has_ceilings():
    mon, now = _mon()
    for i in range(10):
        mon.record_ms("quote", 5000.0)
    q = mon._trackers["quote"]
    assert q.baseline_ms <= data_pump.DATA_DELAY_BASELINE_CEILING_MS
    # Bad delay still counts as bad even while baseline is high.
    assert mon.entry_hold_active() is True

    # Later normal data brings the session baseline down without a stats() call.
    now[0] += 0.1
    mon.record_ms("quote", 150.0)
    assert q.baseline_ms == pytest.approx(150.0, abs=1.0)
    assert mon.entry_hold_active() is False

    # A slow sustained increase cannot creep the baseline up.
    mon2, now2 = _mon()
    mon2.record_ms("quote", 150.0)
    baseline0 = mon2._trackers["quote"].baseline_ms
    for i, delay in enumerate((200, 300, 400, 500, 650, 800, 1200, 2000)):
        now2[0] += 0.1
        mon2.record_ms("quote", float(delay))
        assert mon2._trackers["quote"].baseline_ms <= baseline0 + 1.0
    assert mon2.entry_hold_active() is True

    # Absolute ceiling: a delay above it is bad even if the baseline is high.
    mon3, _ = _mon()
    mon3.record_ms("quote", 5000.0)
    assert mon3._trackers["quote"].baseline_ms <= data_pump.DATA_DELAY_BASELINE_CEILING_MS
    assert data_pump.DATA_DELAY_ABSOLUTE_CEILING_MS < 5000.0


def test_local_order_events_do_not_pull_the_order_baseline_to_zero(tmp_path):
    from backend_nautilus.tests import test_intrabar_partial_entries as h

    strat, _venue, _ = h._build(
        tmp_path, "t14_local_order_baseline", entry_order="market",
        direction="LONG", live=True,
    )
    mon = DataDelayMonitor(use_l2=False)
    strat.__dict__["_live_data_delay_state"] = mon
    now_ns = time.time_ns()
    def _event(name, **kw):
        cls = type(name, (), {"__init__": lambda self, **k: self.__dict__.update(k)})
        return cls(**kw)

    for name in ("OrderInitialized", "OrderSubmitted"):
        strat._record_order_event_delay(_event(name, ts_event=now_ns))
    assert mon._trackers["order_events"].count == 0
    # An exchange-origin order event does establish the order baseline.
    strat._record_order_event_delay(_event("OrderAccepted", ts_event=now_ns - 150_000_000))
    tr = mon._trackers["order_events"]
    assert tr.count == 1
    assert tr.baseline_ms == pytest.approx(150.0, abs=20.0)


def test_stats_cost_under_one_ms_and_does_not_mutate_baseline():
    mon = DataDelayMonitor(use_l2=True)
    for i in range(2000):
        mon.record_ms("quote", 150.0 + (i % 5), now_s=float(i))
        mon.record_ms("trade", 150.0 + (i % 5), now_s=float(i))
        mon.record_ms("l2", 150.0 + (i % 5), now_s=float(i))
        mon.record_ms("order_events", 150.0 + (i % 5), now_s=float(i))
    # Include overflow samples (above histogram ceiling).
    for i in range(100):
        mon.record_ms("quote", 12000.0, now_s=float(3000 + i))
    baseline_before = mon._trackers["quote"].baseline_ms
    t0 = time.perf_counter()
    for _ in range(100):
        mon.stats()
    elapsed_ms = (time.perf_counter() - t0) / 100 * 1000
    assert elapsed_ms < 1.0, elapsed_ms
    assert mon._trackers["quote"].baseline_ms == baseline_before


def test_monitor_method_and_state_do_not_share_a_name(tmp_path):
    from backend_nautilus.tests.test_intrabar_evaluation import _make_wired_strategy

    strat = _make_wired_strategy(tmp_path, "t14_name_collision", evaluation={"mode": "interval", "interval_seconds": 1})
    strat._config.live_mode = True
    strat._instrument_id = __import__("backend_nautilus.data.catalog_helpers", fromlist=["make_instrument"]).make_instrument().id
    assert callable(getattr(type(strat), "_live_data_delay_monitor"))
    m1 = strat._live_data_delay_monitor()
    m2 = strat._live_data_delay_monitor()
    assert m1 is m2 and m1 is not None
    assert "_live_data_delay_monitor" not in strat.__dict__
    assert "_live_data_delay_state" in strat.__dict__


def test_pump_keeps_pending_bound_warns_and_publishes_stats_in_snapshot(caplog, tmp_path):
    async def go():
        iid = __import__("backend_nautilus.data.catalog_helpers", fromlist=["make_instrument"]).make_instrument().id
        eng = _Engine(maxsize=3)
        ctl = install_data_pump(eng)
        from nautilus_trader.model.data import QuoteTick
        from nautilus_trader.model.objects import Price, Quantity

        def q(i):
            ns = (1000 + i) * 1_000_000
            return QuoteTick(
                instrument_id=iid,
                bid_price=Price.from_str("50000.0"),
                ask_price=Price.from_str("50000.1"),
                bid_size=Quantity.from_str("1.0"),
                ask_size=Quantity.from_str("1.0"),
                ts_event=ns, ts_init=ns,
            )

        items = [q(i) for i in range(30)]
        async def producer():
            for item in items:
                await eng._data_queue.put(item)
            await eng._data_queue.put(None)

        with caplog.at_level(logging.WARNING, logger="live.data_pump"):
            task = asyncio.create_task(eng._run_data_queue())
            prod = asyncio.create_task(producer())
            await asyncio.wait_for(asyncio.gather(prod, task), 5.0)
        assert [id(x) for x in eng.handled] == [id(x) for x in items]
        st = ctl.stats()
        assert st["max_pending"] <= 3
        assert "yields" in st and "errors" in st
        assert any("capacity" in r.getMessage().lower() or "pending" in r.getMessage().lower()
                   for r in caplog.records)

    asyncio.run(go())

    from scripts.run_live_nautilus import _PublisherThread
    strategy = SimpleNamespace(
        _sim=None, _native_current_equity=10_000.0,
        native_trade_history=[], native_trades_for_metrics=lambda: [],
        _current_position=None, signals=[],
        evaluation_result_metadata=lambda: {"evaluation_mode": "on_change"},
        entry_execution_result_metadata=lambda: {},
    )
    pump = SimpleNamespace(stats=lambda: {"max_pending": 3, "yields": 4, "errors": 1})
    node = SimpleNamespace(
        is_running=False,
        kernel=SimpleNamespace(data_engine=SimpleNamespace(_data_pump=pump)),
    )
    args = SimpleNamespace(strategy="pump_probe", testnet=False)
    pub = _PublisherThread(
        strategy=strategy, registry=SimpleNamespace(get=lambda _k: None), args=args,
        start_ts=time.time(), initial_capital=10_000.0,
        snapshot_file=str(tmp_path / "snap.json"),
        snapshot_file_tmp=str(tmp_path / "snap.tmp"),
        node=node,
    )
    snap = pub._build_snapshot()
    assert snap["data_pump"]["max_pending"] == 3
    assert snap["data_pump"]["yields"] == 4
    assert snap["data_pump"]["errors"] == 1


def test_strategy_entries_return_after_late_order_event_expires_while_flat(tmp_path):
    from backend_nautilus.tests import test_intrabar_partial_entries as h

    strat, venue, _ = h._build(
        tmp_path, "t14_deadlock_order", entry_order="market",
        direction="LONG", live=True,
    )
    now = [100.0]
    mon = DataDelayMonitor(use_l2=False, now_fn=lambda: now[0])
    strat.__dict__["_live_data_delay_state"] = mon
    mon.record_ms("quote", 150.0)
    mon.record_ms("trade", 150.0)
    mon.record_ms("order_events", 150.0)
    mon.record_ms("order_events", 900.0)
    strat._bridge._adapter.set("ohlcv_close", 50000.0)
    strat.on_trade_tick(h._trade_tick(1000, 50000.0))
    assert not venue.tagged("RTB-LEG:entry")
    assert "data_delay" in strat.evaluation_result_metadata().get(
        "entries_refused_by_reason", {}
    )

    now[0] += data_pump.DELAY_HOLD_TTL_S + 0.01
    # Normal quotes continue while flat; the expired late order event releases.
    for i in range(3):
        strat.on_quote_tick(h._quote(1005 + i, 50000.0))
    assert mon.entry_hold_active() is False
    strat._on_change_snapshot = None
    strat._on_change_pending.clear()
    strat._last_signal_time.clear()
    strat._evaluation_config_cache = None
    strat._bridge._adapter.set("ohlcv_close", 50001.0)
    strat.on_trade_tick(h._trade_tick(1010, 50001.0))
    strat.on_trade_tick(h._trade_tick(1015, 50001.0))
    strat.on_quote_tick(h._quote(1020, 50001.0))
    assert len(venue.tagged("RTB-LEG:entry")) == 1
