"""T14 (S21) — superseded-quote path and data delay telemetry/entry hold."""
from __future__ import annotations

import argparse
import asyncio
import logging
import time
from types import SimpleNamespace

import pytest

from backend_nautilus.live import data_pump
from backend_nautilus.live.data_pump import DataDelayMonitor, install_data_pump


def _instrument():
    from backend_nautilus.data.catalog_helpers import make_instrument
    return make_instrument(taker_fee=0.00055, maker_fee=0.0002)


def _quote(iid, ts_ms, price=50000.0):
    from nautilus_trader.model.data import QuoteTick
    from nautilus_trader.model.objects import Price, Quantity
    ns = ts_ms * 1_000_000
    return QuoteTick(
        instrument_id=iid,
        bid_price=Price.from_str(f"{price:.1f}"),
        ask_price=Price.from_str(f"{price + 0.1:.1f}"),
        bid_size=Quantity.from_str("1.0"),
        ask_size=Quantity.from_str("1.0"),
        ts_event=ns,
        ts_init=ns,
    )


def _trade(iid, ts_ms, price=50000.0):
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.objects import Price, Quantity
    ns = ts_ms * 1_000_000
    return TradeTick(
        instrument_id=iid,
        price=Price.from_str(f"{price:.1f}"),
        size=Quantity.from_str("0.001"),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId(str(ts_ms)),
        ts_event=ns,
        ts_init=ns,
    )


class _Engine:
    def __init__(self, pre=None):
        self._data_queue = asyncio.Queue()
        self._sentinel = None
        self._log = logging.getLogger("test.t14.strategy")
        self.handled = []
        self.errors = []
        self._pre = pre

    async def _run_data_queue(self):
        raise AssertionError("stock loop")

    def data_qsize(self):
        return self._data_queue.qsize()

    def _handle_data(self, data):
        if self._pre is not None:
            self._pre(data)
        self.handled.append(data)

    def _handle_queue_exception(self, exc, queue_name):
        self.errors.append((exc, queue_name))


def _live_strategy(tmp_path, name="t14_quote_probe", mode="interval"):
    from backend_nautilus.tests.test_intrabar_evaluation import _make_wired_strategy
    strat = _make_wired_strategy(
        tmp_path, name,
        evaluation={"mode": "interval", "interval_seconds": 1}
        if mode == "interval" else {"mode": "on_change"},
    )
    strat._config.live_mode = True
    strat._native_bracket_exits = True
    strat._sim = None
    strat._instrument_id = _instrument().id
    return strat


def _run(coro):
    return asyncio.run(coro)


def test_superseded_quote_updates_clock_skips_service_but_reaches_all_consumers_and_last_processed(tmp_path):
    async def go():
        strat = _live_strategy(tmp_path)
        iid = strat._instrument_id
        owner = strat._protection_owner()
        calls = []
        orig_service = owner.service

        def service(**kw):
            calls.append(kw)
            return orig_service(**kw)

        owner.service = service
        clock_after = []
        cache_seen, bus_seen, sandbox_seen = [], [], []

        def pre(data):
            cache_seen.append(data)
            bus_seen.append(data)
            sandbox_seen.append(data)
            from nautilus_trader.model.data import QuoteTick, TradeTick
            if isinstance(data, QuoteTick):
                strat.on_quote_tick(data)
                clock_after.append(int(strat._last_quote_ts_ns))
            elif isinstance(data, TradeTick):
                strat.on_trade_tick(data)

        eng = _Engine(pre=pre)
        install_data_pump(eng)
        quotes = [_quote(iid, 1000 + i) for i in range(4)]
        for q in quotes:
            eng._data_queue.put_nowait(q)
        eng._data_queue.put_nowait(None)
        await asyncio.wait_for(eng._run_data_queue(), 2.0)
        assert len(cache_seen) == len(bus_seen) == len(sandbox_seen) == 4
        # Every quote updated the last-quote clock, including superseded ones.
        assert clock_after == [q.ts_event for q in quotes]
        # Only the last quote of the burst was fully processed (no newer one waiting).
        assert [c["now_ms"] for c in calls] == [1003.0]
        # Trades are never skipped: one trade among superseded quotes runs service.
        calls.clear()
        eng.handled.clear()
        eng._data_queue.put_nowait(_quote(iid, 1100))
        eng._data_queue.put_nowait(_trade(iid, 1101))
        eng._data_queue.put_nowait(_quote(iid, 1102))
        eng._data_queue.put_nowait(None)
        await asyncio.wait_for(eng._run_data_queue(), 2.0)
        assert any(c.get("source") == "trade" for c in calls)

    _run(go())


def test_never_stopping_burst_runs_due_schedules_within_stated_bound(tmp_path):
    async def go():
        strat = _live_strategy(tmp_path, "t14_forced_quote")
        iid = strat._instrument_id
        owner = strat._protection_owner()
        processed = []
        orig_service = owner.service

        def service(**kw):
            if kw.get("source") == "quote":
                processed.append(float(kw["now_ms"]))
            return orig_service(**kw)

        owner.service = service

        def pre(data):
            strat.on_quote_tick(data)

        eng = _Engine(pre=pre)
        install_data_pump(eng)
        # 0.8 s burst at 1 ms cadence: every quote has a newer one waiting
        # except the last, but a full quote is forced at most every 100 ms.
        quotes = [_quote(iid, 1000 + i) for i in range(801)]
        for q in quotes:
            eng._data_queue.put_nowait(q)
        eng._data_queue.put_nowait(None)
        await asyncio.wait_for(eng._run_data_queue(), 5.0)
        assert processed[-1] == 1800.0
        assert len(processed) >= 8
        gaps = [b - a for a, b in zip(processed, processed[1:])]
        assert max(gaps) <= data_pump.SUPERSEDED_QUOTE_MAX_GAP_MS
        # First quote of the burst is skipped (newer waiting); the first due
        # forced quote runs 100 ms of exchange event time later.
        assert min(processed) == 1100.0

    _run(go())


def test_immediate_stop_retry_on_safe_quote_is_delayed_only_when_quote_is_superseded(tmp_path):
    # The protection predicate itself: a safe quote retries at once.
    from backend_nautilus.signals.intrabar_protection import IntrabarProtection
    fake = SimpleNamespace(
        _current_position=SimpleNamespace(current_sl=49000.0, direction="LONG"),
        _native_open_trade={},
        _live_intrabar_protection_active=lambda: True,
    )
    owner = IntrabarProtection(fake)
    owner.stop_beyond_rejected = True
    owner.classification = lambda: {
        "open_qty": 1.0, "pending_stops": [], "executing_qty": 0.0,
        "accepted_stops": [], "executing_stops": [],
    }
    assert owner._maybe_retry_stop_on_safe_quote(10.0, 50010.0, 50011.0) is True

    # Through the strategy: a superseded safe quote does not call service; the
    # next fully processed quote (within the forced 100 ms event bound) does.
    async def go():
        strat = _live_strategy(tmp_path, "t14_safe_retry", mode="on_change")
        iid = strat._instrument_id
        strat._bridge._adapter.set("ohlcv_close", 50000.0)
        owner2 = strat._protection_owner()
        seen = []
        orig_service = owner2.service

        def service(**kw):
            seen.append(kw)
            return orig_service(**kw)

        owner2.service = service

        def pre(data):
            strat.on_quote_tick(data)

        eng = _Engine(pre=pre)
        install_data_pump(eng)
        safe = _quote(iid, 1000, 50000.0)
        newer = _quote(iid, 1010, 49900.0)
        eng._data_queue.put_nowait(safe)   # superseded by newer
        eng._data_queue.put_nowait(newer)  # processed
        eng._data_queue.put_nowait(None)
        await asyncio.wait_for(eng._run_data_queue(), 2.0)
        quote_calls = [c for c in seen if c.get("source") == "quote"]
        assert quote_calls, "safe/newer burst must process at least the last quote"
        # The safe quote was superseded, so its own bid (50000) is not the one
        # service saw; only the bound/last quote is serviced.
        assert len(quote_calls) == 1
        assert quote_calls[0]["now_ms"] == 1010.0

    _run(go())


def test_delay_monitor_publishes_per_kind_percentiles_max_episodes_and_rate_limited_warning(caplog):
    mon = DataDelayMonitor(warn_interval_s=60.0)
    for i in range(20):
        mon.record_ms("quote", 150.0 + (i % 5))
    for i in range(10):
        mon.record_ms("trade", 160.0 + (i % 3))
    mon.record_ms("l2", 170.0)
    mon.record_ms("order_events", 155.0)
    # Two episodes over baseline+500 (baseline ~150 => threshold ~650).
    with caplog.at_level(logging.WARNING, logger="live.data_pump"):
        for _ in range(5):
            mon.record_ms("quote", 900.0)
        mon.record_ms("quote", 155.0)
        for _ in range(5):
            mon.record_ms("quote", 1100.0)
        mon.record_ms("quote", 155.0)
    stats = mon.stats()
    for kind in ("quote", "trade", "l2", "order_events"):
        d = stats[kind]
        assert d["count"] > 0
        assert "p50_ms" in d and "p99_ms" in d and "max_ms" in d and "episodes" in d
    q = stats["quote"]
    assert q["max_ms"] == pytest.approx(1100.0)
    assert q["episodes"] == 2
    assert q["p50_ms"] >= 150.0 and q["p50_ms"] <= 200.0
    assert stats["trade"]["episodes"] == 0
    assert stats["l2"]["count"] == 1 and stats["order_events"]["count"] == 1
    warnings = [r for r in caplog.records if "delay" in r.getMessage().lower()]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    # A normal sample releases the entry hold.
    assert mon.entry_hold_active() is False


def test_delay_monitor_holds_entries_with_own_reason_but_never_stops(tmp_path):
    from backend_nautilus.tests import test_intrabar_partial_entries as h
    from backend_nautilus.signals.exit_manager import ExitSignal

    strat, venue, _ = h._build(
        tmp_path, "t14_delay_entry", entry_order="market",
        direction="LONG", live=True,
    )
    mon = DataDelayMonitor(warn_interval_s=60.0)
    strat.__dict__["_live_data_delay_state"] = mon
    strat._bridge._adapter.set("ohlcv_close", 50000.0)
    for _ in range(5):
        mon.record_ms("trade", 150.0)
    # Entry refused while delay is > baseline + 500 ms.
    mon.record_ms("trade", 800.0)
    strat.on_trade_tick(h._trade_tick(1000, 50000.0))
    assert not venue.tagged("RTB-LEG:entry")
    meta = strat.evaluation_result_metadata()
    assert meta.get("entries_refused_by_reason", {}).get("data_delay", 0) >= 1, meta
    assert mon.stats()["entry_hold"] is True

    # Now open a position (monitor detached while the synthetic harness ticks
    # use 2023 timestamps), then show protection is still serviced while the
    # delay hold is active.
    strat.__dict__.pop("_live_data_delay_state", None)
    mon.record_ms("trade", 150.0)
    assert mon.entry_hold_active() is False
    strat._on_change_snapshot = None
    strat._on_change_pending.clear()
    strat._last_signal_time.clear()
    strat._evaluation_config_cache = None
    entry = h._place_entry(strat, venue, entry_order="market")
    venue.fill_order(entry, float(entry.quantity), 50_000.0, 1500)
    venue.accept_all(1500)
    assert strat._current_position is not None

    strat.__dict__["_live_data_delay_state"] = mon
    mon.record_ms("trade", 900.0)
    owner = strat._protection_owner()
    calls = []
    orig_service = owner.service

    def service(**kw):
        calls.append(kw)
        return orig_service(**kw)

    owner.service = service
    # A price beyond the stop must still schedule/send the protective close.
    strat.on_trade_tick(h._trade_tick(1600, 10_000.0))
    assert calls, "protection service must not be held by data delay"
    # A protective close requested while the delay hold is active is dispatched.
    assert strat._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, 1600)
    assert venue.close_orders


def test_snapshot_exposes_data_delay_fields_and_bar_close_strategy_does_not_create_monitor(tmp_path):
    from scripts.run_live_nautilus import _PublisherThread

    mon = DataDelayMonitor(warn_interval_s=60.0)
    mon.record_ms("quote", 150.0)
    mon.record_ms("trade", 160.0)
    stats = mon.stats()
    strategy = SimpleNamespace(
        _sim=None, _native_current_equity=10_000.0,
        native_trade_history=[], native_trades_for_metrics=lambda: [],
        _current_position=None, signals=[],
        evaluation_result_metadata=lambda: {"evaluation_mode": "on_change"},
        entry_execution_result_metadata=lambda: {},
        data_delay_status=lambda: stats,
    )
    args = argparse.Namespace(strategy="delay_probe", testnet=False)
    pub = _PublisherThread(
        strategy=strategy, registry=SimpleNamespace(get=lambda _k: None), args=args,
        start_ts=time.time(), initial_capital=10_000.0,
        snapshot_file=str(tmp_path / "snap.json"),
        snapshot_file_tmp=str(tmp_path / "snap.tmp"),
    )
    snap = pub._build_snapshot()
    assert snap["data_delay"]["quote"]["count"] == 1
    assert snap["data_delay"]["trade"]["count"] == 1

    # Replay/bar_close never instantiate the live monitor or touch delay state.
    from backend_nautilus.tests.test_intrabar_evaluation import _make_wired_strategy
    replay = _make_wired_strategy(tmp_path, "t14_bar_plain")  # bar_close
    from backend_nautilus.tests.test_intrabar_evaluation import _make_trade_tick
    replay.on_trade_tick(_make_trade_tick(1_700_000_001_000_000_000, 50_000.0))
    assert "_live_data_delay_state" not in replay.__dict__
