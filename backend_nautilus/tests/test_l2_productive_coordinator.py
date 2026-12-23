"""Strict-TDD productive coordinator boundary for validated L2 bundles."""
from __future__ import annotations

import pytest


def _two_eligible_context(tmp_path):
    import json
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    from backend_nautilus.tests.test_l2_bounded_source_composition import _rewrite_bound_rows
    from backend_nautilus.tests.test_l2_manifest import _rebind_bundle, _write_producer_bundle

    bundle, authority, files = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    timestamps = [index * 300_000 for index in range(110)]
    _rewrite_bound_rows(
        bundle, files,
        checkpoints=[(timestamps[0], 0), (timestamps[54], 54)],
        diffs=[(timestamp, index + 1, index + 1, index) for index, timestamp in enumerate(timestamps)],
        trades=[(timestamp, 100.0 + index, 1.0) for index, timestamp in enumerate(timestamps)],
    )
    body = json.loads(bundle.read_text())
    first = dict(body["segments"][0])
    first.update({"segment_id": "first", "start_ms": timestamps[0], "end_ms": timestamps[53]})
    second = dict(first)
    second.update({"segment_id": "second", "start_ms": timestamps[54], "end_ms": timestamps[-1]})
    body["segments"] = [first, second]
    _rebind_bundle(bundle, body)
    return validate_replay_bundle(bundle, authority, project_id="rtb")


def test_productive_coordinator_creates_and_disposes_two_isolated_real_states(tmp_path):
    """Two eligible bound ranges receive real, empty, independently disposed state."""
    from backend_nautilus.backtest.l2_runner import run_validated_l2_replay

    created, disposed = [], []
    result = run_validated_l2_replay(
        _two_eligible_context(tmp_path),
        state_observer=lambda event, segment, state: (
            created.append((segment.segment_id, state, tuple(state.engine.cache.orders()),
                            tuple(state.engine.cache.positions()), tuple(state.ledger.native_trade_history)))
            if event == "created" else disposed.append((segment.segment_id, state))
        ),
    )
    assert [item[0] for item in created] == ["first", "second"]
    assert [item[0] for item in disposed] == ["first", "second"]
    first, second = created
    assert all(not value for value in second[2:])
    assert first[1].engine is not second[1].engine
    assert first[1].engine.cache is not second[1].engine.cache
    assert first[1].venue is not second[1].venue
    assert first[1].actors is not second[1].actors
    assert all(left is not right for left, right in zip(first[1].actors, second[1].actors))
    assert first[1].strategy is not second[1].strategy
    assert first[1].ledger is not second[1].ledger
    assert len(result.audit["segments"]) == 2
    assert result.audit["evidence_class"] == "captured_market"


def test_productive_scheduler_records_real_callbacks_before_book_observation(tmp_path):
    """The trace wraps real callbacks and cache observation, never source tuples."""
    from nautilus_trader.trading.strategy import Strategy, StrategyConfig
    from backend_nautilus.backtest.l2_runner import run_validated_l2_replay

    trace = []
    class NativeBookObserver(Strategy):
        def __init__(self, instrument_id):
            super().__init__(StrategyConfig(strategy_id=f"L2-TRACE-{instrument_id.symbol}"))
            self.instrument_id = instrument_id

        def on_start(self):
            self.subscribe_order_book_deltas(self.instrument_id)

        def on_order_book_deltas(self, deltas):
            trace.append(("native_book", int(deltas.ts_event)))

    def observe_state(event, _segment, state):
        if event != "created":
            return
        for actor in state.actors:
            original = actor.on_trade_tick
            actor.on_trade_tick = lambda tick, original=original: (trace.append(("actor_tick", int(tick.ts_event))), original(tick))[1]
        original_tick = state.strategy.on_trade_tick
        state.strategy.on_trade_tick = lambda tick: (trace.append(("yaml_tick", int(tick.ts_event))), original_tick(tick))[1]
        original_bar = state.strategy.on_bar
        state.strategy.on_bar = lambda bar: (trace.append(("yaml_bar", int(bar.ts_event))), original_bar(bar))[1]
        original_submit = state.strategy.submit_order
        state.strategy.submit_order = lambda order: (trace.append(("yaml_order_submit", int(order.ts_init))), original_submit(order))[1]
        state.engine.add_strategy(NativeBookObserver(state.instrument.id))

    result = run_validated_l2_replay(
        _two_eligible_context(tmp_path), state_observer=observe_state,
    )
    bar_time = next(timestamp for label, timestamp in trace if label == "yaml_bar")
    same_time = [label for label, timestamp in trace if timestamp == bar_time]
    assert same_time.index("actor_tick") < same_time.index("yaml_tick") < same_time.index("yaml_bar") < same_time.index("native_book")
    submit_time = next(timestamp for label, timestamp in trace if label == "yaml_order_submit")
    submit_order = [label for label, timestamp in trace if timestamp == submit_time]
    assert submit_order.index("yaml_order_submit") < submit_order.index("native_book")
    assert result.audit["native_fills"]


def test_bound_cycle_phases_clear_then_auxiliary_then_native_book_data():
    """A bounded cycle exposes the exact one-run insertion phases."""
    from backend_nautilus.backtest.l2_runner import _bound_cycle_events
    from backend_nautilus.data.catalog_helpers import make_instrument

    instrument = make_instrument()
    clear, auxiliary, native = _bound_cycle_events(
        instrument,
        [
            {"kind": "clear", "timestamp": 10},
            {"kind": "agg_trade", "timestamp": 11, "price": 100.0, "quantity": 1.0,
             "is_buyer_maker": False, "source_order": 0, "row_order": 0},
            {"kind": "diff", "timestamp": 11, "bid_prices": [99.0], "bid_qtys": [1.0],
             "ask_prices": [101.0], "ask_qtys": [1.0]},
        ],
        {"bid": {}, "ask": {}},
    )
    assert [delta.action.name for batch in clear for delta in batch.deltas] == ["CLEAR"]
    assert [type(event).__name__ for event in auxiliary] == ["TradeTick"]
    assert [delta.action.name for batch in native for delta in batch.deltas] == ["ADD", "ADD"]


def test_bound_cycle_runs_one_sort_run_and_clear_with_singleton_auxiliary_calls():
    """The engine sees CLEAR, each auxiliary event, then genuine book data."""
    from backend_nautilus.backtest.l2_runner import _run_bound_cycle

    class Engine:
        def __init__(self):
            self.data = []
            self.calls = []

        def add_data(self, data, *, sort):
            self.calls.append(("add", tuple(data), sort))
            self.data.extend(data)

        def sort_data(self):
            self.calls.append(("sort",))

        def run(self, *, streaming):
            self.calls.append(("run", streaming))

        def clear_data(self):
            self.calls.append(("clear",))
            self.data.clear()

    engine = Engine()
    retained = _run_bound_cycle(engine, ("CLEAR",), ("TICK", "BAR"), ("BOOK",))
    assert retained == 4
    assert engine.calls == [
        ("add", ("CLEAR",), False), ("add", ("TICK",), False),
        ("add", ("BAR",), False), ("add", ("BOOK",), False),
        ("sort",), ("run", True), ("clear",),
    ]


def test_validated_bundle_runs_native_coordinator_without_fixture_probe(tmp_path):
    from backend_nautilus.backtest.l2_runner import run_validated_l2_replay
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    from backend_nautilus.tests.test_l2_manifest import _write_producer_bundle
    from backend_nautilus.tests.test_l2_bounded_source_composition import _rewrite_bound_rows

    bundle, authority, files = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    timestamps = [index * 300_000 for index in range(52)]
    _rewrite_bound_rows(bundle, files, checkpoints=[(timestamps[0], 0), (timestamps[-1], 52)], diffs=[(timestamp, index + 1, index + 1, index) for index, timestamp in enumerate(timestamps)], trades=[(timestamp, 100.0 + index, 1.0) for index, timestamp in enumerate(timestamps)])
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    result = run_validated_l2_replay(context, evidence_class="fixture")
    repeated = run_validated_l2_replay(context, evidence_class="fixture")
    assert result.audit["execution_mechanics"] == "real_nautilus_simulated_exchange"
    assert result.audit["fixture_vs_production"] == "fixture_bytes_real_native_engine_mechanics"
    assert result.audit["macro"][0]["last_macro_evaluation_decision"] == "BYPASSED"
    assert result.audit["native_fills"], result.audit
    assert result.audit["streaming"]["engine_cycles"] > 0
    assert result.normalized_bytes == repeated.normalized_bytes


def test_script_routes_validated_context_to_productive_coordinator(tmp_path):
    from scripts.run_backtest_nautilus import run_l2_manifest_backtest
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    from backend_nautilus.tests.test_l2_manifest import _write_producer_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    result = run_l2_manifest_backtest(validate_replay_bundle(bundle, authority, project_id="rtb"), gate_evidence={})
    assert result.audit["execution_mechanics"] == "real_nautilus_simulated_exchange"


def test_validated_execution_threshold_excludes_before_construction(tmp_path, monkeypatch):
    import hashlib
    import json
    from backend_nautilus.backtest.l2_runner import run_validated_l2_replay
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    from backend_nautilus.tests.test_l2_manifest import _bundle_hash, _rebind_bundle, _write_producer_bundle
    bundle, authority, files = _write_producer_bundle(tmp_path)
    body = json.loads(bundle.read_text())
    body["execution"]["warmup_ms"], body["execution"]["safety_margin_ms"] = 9, 2
    execution_path = files["checkpoint"].parent / "execution.json"
    execution_path.chmod(0o644); execution_path.write_bytes(_bundle_hash(body["execution"]).encode()); execution_path.chmod(0o444)
    authority_body = json.loads(authority.read_text())
    authority_body["execution"].update({"identity": body["execution"], "size": execution_path.stat().st_size, "sha256": hashlib.sha256(execution_path.read_bytes()).hexdigest()})
    authority.chmod(0o644); authority.write_text(json.dumps(authority_body, sort_keys=True, separators=(",", ":"))); authority.chmod(0o444)
    body["authority_hash"] = _bundle_hash(authority_body)
    _rebind_bundle(bundle, body)
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    monkeypatch.setattr("backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy", lambda **_: (_ for _ in ()).throw(AssertionError("construction")))
    result = run_validated_l2_replay(context)
    assert result.audit["segments"][0]["reason"] == "duration_below_warmup_plus_margin"


def test_bound_l2_interval_strategy_rejected_before_engine_creation(tmp_path, monkeypatch):
    import hashlib
    import json
    from backend_nautilus.backtest.l2_runner import IntrabarEvaluationUnsupportedError
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    from backend_nautilus.tests.test_l2_manifest import (
        _bundle_hash,
        _rebind_bundle,
        _write_producer_bundle,
    )

    bundle_path, authority_path, files = _write_producer_bundle(
        tmp_path, strategy_fixture="parity_test.yaml"
    )
    strategy_path = files["strategy"]
    strategy_path.chmod(0o644)
    strategy_path.write_text(
        strategy_path.read_text(encoding="utf-8").rstrip()
        + "\nevaluation:\n  mode: interval\n  interval_seconds: 5\n",
        encoding="utf-8",
    )
    strategy_path.chmod(0o444)
    strategy_sha = hashlib.sha256(strategy_path.read_bytes()).hexdigest()
    strategy_size = strategy_path.stat().st_size

    authority_body = json.loads(authority_path.read_text(encoding="utf-8"))
    authority_body["strategy"]["sha256"] = strategy_sha
    authority_body["strategy"]["size"] = strategy_size
    authority_path.chmod(0o644)
    authority_path.write_text(
        json.dumps(authority_body, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )
    authority_path.chmod(0o444)

    bundle_body = json.loads(bundle_path.read_text(encoding="utf-8"))
    bundle_body["strategy"]["sha256"] = strategy_sha
    bundle_body["strategy"]["size"] = strategy_size
    bundle_body["authority_hash"] = _bundle_hash(authority_body)
    _rebind_bundle(bundle_path, bundle_body)

    context = validate_replay_bundle(bundle_path, authority_path, project_id="rtb")
    monkeypatch.setattr(
        "backend_nautilus.backtest.l2_runner.BacktestEngine",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("engine created before interval rejection")
        ),
    )
    monkeypatch.setattr(
        "backend_nautilus.backtest.l2_runner.build_raw_actors_and_strategy",
        None,
        raising=False,
    )
    from backend_nautilus.backtest.l2_runner import run_validated_l2_replay

    with pytest.raises(IntrabarEvaluationUnsupportedError, match="interval") as exc:
        run_validated_l2_replay(context)
    msg = str(exc.value)
    assert context.loaded_strategy.yaml_name in msg
    assert "nautilus_l2_fill" in msg


def test_bound_l2_on_change_strategy_rejected_before_engine_creation(tmp_path, monkeypatch):
    import hashlib
    import json
    from backend_nautilus.backtest.l2_runner import IntrabarEvaluationUnsupportedError
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    from backend_nautilus.tests.test_l2_manifest import (
        _bundle_hash,
        _rebind_bundle,
        _write_producer_bundle,
    )

    bundle_path, authority_path, files = _write_producer_bundle(
        tmp_path, strategy_fixture="parity_test.yaml"
    )
    strategy_path = files["strategy"]
    strategy_path.chmod(0o644)
    strategy_path.write_text(
        strategy_path.read_text(encoding="utf-8").rstrip()
        + "\nevaluation:\n  mode: on_change\n",
        encoding="utf-8",
    )
    strategy_path.chmod(0o444)
    strategy_sha = hashlib.sha256(strategy_path.read_bytes()).hexdigest()
    strategy_size = strategy_path.stat().st_size

    authority_body = json.loads(authority_path.read_text(encoding="utf-8"))
    authority_body["strategy"]["sha256"] = strategy_sha
    authority_body["strategy"]["size"] = strategy_size
    authority_path.chmod(0o644)
    authority_path.write_text(
        json.dumps(authority_body, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )
    authority_path.chmod(0o444)

    bundle_body = json.loads(bundle_path.read_text(encoding="utf-8"))
    bundle_body["strategy"]["sha256"] = strategy_sha
    bundle_body["strategy"]["size"] = strategy_size
    bundle_body["authority_hash"] = _bundle_hash(authority_body)
    _rebind_bundle(bundle_path, bundle_body)

    context = validate_replay_bundle(bundle_path, authority_path, project_id="rtb")
    monkeypatch.setattr(
        "backend_nautilus.backtest.l2_runner.BacktestEngine",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("engine created before on_change rejection")
        ),
    )
    monkeypatch.setattr(
        "backend_nautilus.backtest.l2_runner.build_raw_actors_and_strategy",
        None,
        raising=False,
    )
    from backend_nautilus.backtest.l2_runner import run_validated_l2_replay

    with pytest.raises(IntrabarEvaluationUnsupportedError, match="on_change") as exc:
        run_validated_l2_replay(context)
    msg = str(exc.value)
    assert context.loaded_strategy.yaml_name in msg
    assert "nautilus_l2_fill" in msg
