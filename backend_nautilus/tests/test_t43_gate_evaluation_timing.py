"""T43 gate: every depth sample evaluated once at its sample time in live."""
from __future__ import annotations

from backend_nautilus.tests.test_live_l2_paper_depth import (
    BASE_MS, _live_depth_entry_strategy, _raw,
)
from backend_nautilus.tests.test_on_change_evaluation import _make_trade_tick


class _KeyActor:
    def __init__(self):
        self.value = "NONE"
        self.values = {}

    def on_data(self, snap):
        from backend_nautilus.data.depth_data import record_depth_publication
        snap_ms = int(snap.ts_event) // 1_000_000
        value = self.values.get(snap_ms, self.value)
        self.registry.set("layering_signal", value)
        record_depth_publication(self.registry, "LayeringActor")


def _setup(tmp_path, name):
    strat, session, submitted, instrument = _live_depth_entry_strategy(
        tmp_path, name, key="layering_signal", value="BULLISH", operator="==",
    )
    actor = _KeyActor()
    actor.registry = strat._config.registry
    session.raw_actors["LayeringActor"] = actor
    session.enable_trade_gate()
    strat._last_quote_ts_ns = (BASE_MS + 1_050) * 1_000_000
    strat.on_trade_tick(_make_trade_tick((BASE_MS + 1_000) * 1_000_000, 50_000.0))
    return strat, session, submitted, instrument, actor


def _release_seed(strat, session, actor, instrument, value="NONE", t_ms=1_000):
    actor.value = value
    actor.values[BASE_MS + t_ms] = value
    session.process_snapshot(
        _raw(instrument.id, t_ms, [(50_000.0, 1.0)], [(50_100.0, 1.0)]),
        50_050.0,
    )
    session.note_trade_ts(BASE_MS + t_ms + 50)


def test_gate_evaluates_each_queued_sample_once_at_its_own_time():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        strat, session, submitted, instrument, actor = _setup(
            Path(td), "gate_eval_each_sample",
        )
        calls = []
        original = strat._trigger_evaluator.evaluate_strategy

        def spy(strategy, context, now_ms):
            calls.append((int(now_ms), strat._config.registry.get("layering_signal")))
            return original(strategy, context, now_ms)

        strat._trigger_evaluator.evaluate_strategy = spy
        _release_seed(strat, session, actor, instrument, value="BEARISH", t_ms=1_000)
        calls.clear()

        # Queue two snapshots behind the trade watermark; values change at both.
        actor.values[BASE_MS + 2_000] = "NONE"
        session.process_snapshot(
            _raw(instrument.id, 2_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]),
            50_050.0,
        )
        actor.values[BASE_MS + 2_100] = "BULLISH"
        session.process_snapshot(
            _raw(instrument.id, 2_100, [(50_000.0, 1.0)], [(50_100.0, 1.0)]),
            50_050.0,
        )
        assert calls == []

        # A newer trade arrives before the gate releases the two queued samples.
        strat._last_quote_ts_ns = (BASE_MS + 2_600) * 1_000_000
        strat.on_trade_tick(_make_trade_tick((BASE_MS + 2_500) * 1_000_000, 50_500.0))
        assert calls == []  # no off-grid trade-time evaluation of depth values
        session.note_trade_ts(BASE_MS + 2_500)

        assert [t for t, _ in calls] == [BASE_MS + 2_000, BASE_MS + 2_100]
        assert [v for _, v in calls] == ["NONE", "BULLISH"]


def test_late_sample_keeps_newest_price_clocks_cooldown_and_order_price():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        strat, session, submitted, instrument, actor = _setup(
            Path(td), "gate_clock_probe",
        )
        _release_seed(strat, session, actor, instrument, value="NONE", t_ms=1_000)
        submitted.clear()
        strategy = list(strat._strategies.values())[0]
        strategy.cooldown_seconds = 1.1  # 1100 ms
        # The live market is at 2.2-2.25 s with a newer price; sample is T=2.0 s.
        strat.on_trade_tick(_make_trade_tick((BASE_MS + 2_200) * 1_000_000, 51_000.0))
        strat._last_quote_ts_ns = (BASE_MS + 2_250) * 1_000_000
        strat._last_signal_time[strategy.name] = BASE_MS + 1_000.0
        # Cooldown at sample T (2.0 - 1.0 = 1.0 s) would block; at newest market
        # clock (2.25 - 1.0 = 1.25 s) it has elapsed.
        clock_calls = []
        strat._service_live_close_retry = lambda now_ms: clock_calls.append(float(now_ms))

        actor.value = "BULLISH"
        actor.values[BASE_MS + 2_000] = "BULLISH"
        session.note_trade_ts(BASE_MS + 2_200)  # gate watermark includes the trade
        session.process_snapshot(
            _raw(instrument.id, 2_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]),
            50_050.0,
        )

        # Evaluated at sample time 2.0 s, but live clocks/price stay at newest.
        assert strat._last_trade_price == 51_000.0
        assert strat._last_trade_ts_ns == (BASE_MS + 2_200) * 1_000_000
        assert strat._last_quote_ts_ns == (BASE_MS + 2_250) * 1_000_000
        assert strat._last_signal_time[strategy.name] == BASE_MS + 2_250.0
        assert clock_calls and clock_calls[-1] >= BASE_MS + 2_250.0
        assert len(submitted) == 1
        assert strat._pending_native_entry["intended_price"] == 51_000.0


def test_late_snapshot_evaluates_at_sample_time_not_newest_time():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        strat, session, submitted, instrument, actor = _setup(
            Path(td), "gate_sample_time_probe",
        )
        calls = []
        original = strat._trigger_evaluator.evaluate_strategy

        def spy(strategy, context, now_ms):
            calls.append(int(now_ms))
            return original(strategy, context, now_ms)

        strat._trigger_evaluator.evaluate_strategy = spy
        _release_seed(strat, session, actor, instrument, value="NONE", t_ms=1_000)
        calls.clear()
        strat.on_trade_tick(_make_trade_tick((BASE_MS + 3_500) * 1_000_000, 51_000.0))
        actor.value = "BULLISH"
        actor.values[BASE_MS + 2_000] = "BULLISH"
        session.note_trade_ts(BASE_MS + 3_500)
        session.process_snapshot(
            _raw(instrument.id, 2_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]),
            50_050.0,
        )
        # Trade at 3.5 s proves the 2.0 s sample may be released; the sample is
        # evaluated once at its own exchange time 2.0 s, not stamped 3.5 s.
        assert calls == [BASE_MS + 2_000]


def test_stale_data_guard_uses_newest_market_clock_not_sample_time():
    import tempfile
    from pathlib import Path
    from backend_nautilus.signals.freshness import FreshnessTracker

    with tempfile.TemporaryDirectory() as td:
        strat, session, submitted, instrument, actor = _setup(
            Path(td), "gate_stale_guard_probe",
        )
        _release_seed(strat, session, actor, instrument, value="NONE", t_ms=1_000)
        submitted.clear()
        tracker = FreshnessTracker()
        tracker.touch("aggTrade", BASE_MS + 1_000.0)
        strat._freshness_tracker = tracker
        # Newest live market clock is 35 s after the last aggTrade: stale at
        # newest time, while the sample T=2.0 s would look fresh (1 s old).
        strat._last_quote_ts_ns = (BASE_MS + 35_000) * 1_000_000
        strat._live_market_tick_ms = float(BASE_MS + 35_000)
        actor.value = "BULLISH"
        actor.values[BASE_MS + 2_000] = "BULLISH"
        session.note_quote_ts(BASE_MS + 35_000)
        session.process_snapshot(
            _raw(instrument.id, 2_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]),
            50_050.0,
        )
        assert submitted == []
        assert strat._last_signal_time.get(
            list(strat._strategies.values())[0].name,
        ) is None
