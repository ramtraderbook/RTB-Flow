"""T43: the paper trace observer must wrap the live on_change clock argument."""
from __future__ import annotations

import json

from backend_nautilus.tests.test_live_l2_paper_depth import BASE_MS, _raw
from backend_nautilus.tests.test_on_change_evaluation import _make_trade_tick


def test_observer_wraps_live_on_change_clock_and_traces_sample_time(tmp_path):
    from backend_nautilus.analysis.paper_replay.observer import TraceWriter, install_observer
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    from backend_nautilus.tests.test_t43_gate_evaluation_timing import _release_seed, _setup

    strat, session, submitted, instrument, actor = _setup(
        tmp_path, "observer_trace_gate",
    )
    trace_path = tmp_path / "trace.jsonl"
    writer = TraceWriter(trace_path)
    clock_ms = BASE_MS + 99_999
    handle = install_observer(
        YAMLSignalStrategy,
        writer=writer,
        side="paper",
        evaluator_cls=TriggerEvaluator,
        clock_ms=lambda: clock_ms,
    )
    try:
        _release_seed(strat, session, actor, instrument, value="NONE", t_ms=1_000)

        # Held depth sample at its own exchange time T=2.0 s.
        actor.value = "BULLISH"
        actor.values[BASE_MS + 2_000] = "BULLISH"
        session.process_snapshot(
            _raw(instrument.id, 2_000, [(50_000.0, 1.0)], [(50_100.0, 1.0)]),
            50_050.0,
        )
        # A newer trade proves the sample complete and releases it to the gate;
        # live clock/price advance to 2.5 s while the sample stays at 2.0 s.
        strat.on_trade_tick(_make_trade_tick((BASE_MS + 2_500) * 1_000_000, 50_500.0))
        session.note_trade_ts(BASE_MS + 2_500)
    finally:
        handle.uninstall()
        writer.close()

    assert handle.observer.errors == 0
    events = [
        json.loads(line)
        for line in trace_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    conds = [
        e for e in events
        if e.get("k") == "c" and e.get("t") == BASE_MS + 2_000
    ]
    evals = [
        e for e in events
        if e.get("k") == "e" and e.get("t") == BASE_MS + 2_000
    ]
    assert conds, events
    assert evals, events
    assert all(e.get("p") == clock_ms for e in conds + evals)
    assert not any(e.get("t") == clock_ms for e in events)
