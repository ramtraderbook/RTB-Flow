"""Synthetic-session tests for the paper-vs-Replay comparator.

The comparator itself is pure (no Nautilus import, no I/O) so these tests pin
its classification/diff contract with hand-built sessions.
"""
from __future__ import annotations

import json

from backend_nautilus.analysis.paper_replay import (
    ConditionSample,
    Decision,
    EvalPoint,
    SessionData,
    TradeLeg,
    compare_sessions,
    render_markdown,
)


def _decision(ts, side="LONG", price=100.0, status="filled", submit=None, fill=None, fill_price=100.0):
    submit = ts if submit is None else submit
    fill = ts if fill is None else fill
    return Decision(
        timestamp_ms=ts,
        side=side,
        decision_price=price,
        submit_time_ms=submit,
        submit_price=price,
        fill_time_ms=fill if status == "filled" else None,
        fill_price=fill_price if status == "filled" else None,
        status=status,
    )


def _trade(ts, side="LONG", entry_price=100.0, exit_price=101.0, exit_reason="take_profit_1", pnl=0.5, exit_ts=None, submit=None, fill=None):
    return TradeLeg(
        entry_intended_time_ms=ts,
        side=side,
        decision_price=100.0,
        entry_submit_time_ms=ts if submit is None else submit,
        entry_submit_price=100.0,
        entry_fill_time_ms=(ts + 5) if fill is None else fill,
        entry_price=entry_price,
        exit_time_ms=(exit_ts if exit_ts is not None else ts + 100),
        exit_price=exit_price,
        exit_reason=exit_reason,
        pnl_net=pnl,
        entry_fee=0.05,
        exit_fee=0.05,
        is_partial=False,
    )


def _samples(points):
    return tuple(
        ConditionSample(
            timestamp_ms=ts,
            values={"dom_mid_price": 100.0 if flag else 0.0},
            required_met={"book present": flag},
            optional_met={},
            full_condition=flag,
        )
        for ts, flag in points
    )


def _session(name, decisions, trades, cond_points=((0, True), (1000, False)), start=0, end=2000, meta=None):
    return SessionData(
        name=name,
        decisions=tuple(decisions),
        trades=tuple(trades),
        conditions=_samples(cond_points),
        evaluations=(),
        start_ms=start,
        end_ms=end,
        meta=dict(meta or {}),
    )


def test_matching_sessions_agree_completely():
    paper = _session("paper", [_decision(100), _decision(500)], [_trade(100), _trade(500)])
    replay = _session("replay", [_decision(100), _decision(500)], [_trade(100), _trade(500)])

    result = compare_sessions(paper, replay, decision_tolerance_ms=10, trade_tolerance_ms=10)

    assert result["signals"]["decision_agreement_pct"] == 100.0
    assert result["signals"]["matched"] == 2
    assert result["signals"]["paper_only"] == 0
    assert result["signals"]["replay_only"] == 0
    assert result["signals"]["condition_interval_agreement_pct"] == 100.0
    assert result["trades"]["entry_agreement_pct"] == 100.0
    assert result["trades"]["matched"] == 2
    assert result["trades"]["paper_only"] == 0
    assert result["trades"]["replay_only"] == 0
    assert result["trades"]["fill_differences"]
    for diff in result["trades"]["fill_differences"]:
        assert diff["decision_time_delta_ms"] == 0
        assert diff["fill_price_delta_bps"] == 0.0
        assert diff["exit_reason_match"] is True
        assert diff["pnl_net_delta_usdt"] == 0.0
    assert result["unexplained_differences"] == []
    assert render_markdown(result).startswith("# Paper vs Replay comparison")


def test_shifted_session_reports_timing_and_interval_overlap():
    paper = _session(
        "paper",
        [_decision(200), _decision(500)],
        [_trade(200), _trade(500)],
        cond_points=((0, True), (900, False)),
    )
    replay = _session(
        "replay",
        [_decision(700), _decision(1000)],
        [_trade(700), _trade(1000)],
        cond_points=((0, False), (600, True), (1400, False)),
    )

    result = compare_sessions(paper, replay, decision_tolerance_ms=600, trade_tolerance_ms=600)

    # Decisions pair within tolerance but carry the -500 ms shift.
    assert result["signals"]["matched"] == 2
    assert result["signals"]["paper_only"] == 0
    for row in result["signals"]["paper_decisions"]:
        assert row["timing_delta_ms"] == -500
    # True intervals overlap only 600..900 of 0..1400 true union -> 300/1400.
    assert result["signals"]["condition_interval_agreement_pct"] == round(300 / 1400 * 100, 4)
    assert result["trades"]["matched"] == 2
    for diff in result["trades"]["fill_differences"]:
        assert diff["decision_time_delta_ms"] == -500

    # A shift beyond tolerance becomes missing + extra, not a silent match.
    strict = compare_sessions(paper, replay, decision_tolerance_ms=10, trade_tolerance_ms=10)
    assert strict["signals"]["matched"] == 0
    assert strict["signals"]["paper_only"] == 2
    assert strict["signals"]["replay_only"] == 2
    assert strict["trades"]["paper_only"] == 2
    assert strict["trades"]["replay_only"] == 2


def test_missing_paper_decision_is_reported_with_replay_state():
    paper = _session("paper", [_decision(100)], [_trade(100)], cond_points=((0, True), (800, False)))
    replay = _session("replay", [_decision(500)], [_trade(500)], cond_points=((0, True), (800, False)))

    result = compare_sessions(paper, replay, decision_tolerance_ms=50, trade_tolerance_ms=50)

    assert result["signals"]["paper_only"] == 1
    assert result["signals"]["replay_only"] == 1
    assert result["signals"]["matched"] == 0
    assert result["signals"]["decision_agreement_pct"] == 0.0
    paper_only = result["signals"]["replay_only_decisions"][0]
    assert paper_only["decision_time_ms"] == 500
    assert paper_only["paper_state"]["full_condition"] is True
    assert result["trades"]["paper_only"] == 1
    assert result["trades"]["replay_only"] == 1
    assert any(item["kind"] == "trade_missing_in_replay" for item in result["unexplained_differences"])
    assert any(item["kind"] == "trade_extra_in_replay" for item in result["unexplained_differences"])


def test_extra_replay_decision_is_classified_and_condition_state_differs():
    paper = _session("paper", [_decision(100)], [_trade(100)], cond_points=((0, True), (150, False)))
    replay = _session("replay", [_decision(100), _decision(400)], [_trade(100), _trade(400)], cond_points=((0, True), (150, False)))

    result = compare_sessions(paper, replay, decision_tolerance_ms=10, trade_tolerance_ms=10)

    assert result["signals"]["matched"] == 1
    assert result["signals"]["replay_only"] == 1
    assert result["signals"]["decision_agreement_pct"] == round(1 / 2 * 100, 4)
    extra = result["signals"]["replay_decisions"][1]
    assert extra["decision_time_ms"] == 400
    assert extra["replay_condition"]["full_condition"] is False
    assert result["trades"]["replay_only"] == 1
    assert any(item["kind"] == "decision_extra_in_replay" for item in result["unexplained_differences"])
    assert any(item["kind"] == "trade_extra_in_replay" for item in result["unexplained_differences"])


def test_different_fill_time_price_exit_and_pnl_are_measured():
    paper_trade = _trade(100, entry_price=100.0, exit_price=101.0, exit_reason="take_profit_1", pnl=0.5, submit=110, fill=120)
    replay_trade = _trade(100, entry_price=100.5, exit_price=101.4, exit_reason="stop_loss", pnl=-0.25, exit_ts=350, submit=130, fill=150)
    paper = _session("paper", [_decision(100, price=100.0, submit=110, fill=120, fill_price=100.0)], [paper_trade])
    replay = _session("replay", [_decision(100, price=100.0, submit=130, fill=150, fill_price=100.5)], [replay_trade])

    result = compare_sessions(paper, replay, decision_tolerance_ms=10, trade_tolerance_ms=10)

    assert result["signals"]["matched"] == 1
    assert result["trades"]["matched"] == 1
    diff = result["trades"]["fill_differences"][0]
    assert diff["decision_time_delta_ms"] == 0
    assert diff["submit_time_delta_ms"] == -20
    assert diff["fill_time_delta_ms"] == -30
    assert diff["submit_price_delta_bps"] == 0.0
    assert diff["fill_price_delta_bps"] == round((100.0 / 100.5 - 1.0) * 1e4, 4)
    assert diff["exit_reason_match"] is False
    assert diff["paper_exit_reasons"] == ["take_profit_1"]
    assert diff["replay_exit_reasons"] == ["stop_loss"]
    assert diff["exit_time_delta_ms"] == -150
    assert diff["pnl_net_delta_usdt"] == 0.75
    assert result["trades"]["distribution"]["fill_price_delta_bps"]["count"] == 1
    assert result["trades"]["distribution"]["fill_price_delta_bps"]["min"] == diff["fill_price_delta_bps"]
    kinds = {item["kind"] for item in result["unexplained_differences"]}
    assert "fill_price_diff" in kinds
    assert "exit_reason_diff" in kinds
    assert "pnl_diff" in kinds


def test_comparison_is_deterministic():
    paper = _session("paper", [_decision(100)], [_trade(100)])
    replay = _session("replay", [_decision(100)], [_trade(100)])
    a = json.dumps(compare_sessions(paper, replay), sort_keys=True)
    b = json.dumps(compare_sessions(paper, replay), sort_keys=True)
    assert a == b


def test_assemble_data_checks_id_continuity_and_writes_cut_rows(tmp_path):
    from datetime import datetime, timezone
    import pyarrow as pa
    import pyarrow.parquet as pq
    import pytest

    from backend_nautilus.analysis.paper_replay.data import (
        assemble_replay_data,
        scan_agg_trades_tape,
    )

    tape = tmp_path / "data" / "btcusdt" / "aggTrades_tape" / "2026-01-01"
    tape.mkdir(parents=True)
    base = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    table = pa.table({
        "agg_trade_id": pa.array([10, 11, 12, 13], type=pa.int64()),
        "price": pa.array([100.0, 101.0, 102.0, 103.0], type=pa.float64()),
        "quantity": pa.array([1.0, 2.0, 3.0, 4.0], type=pa.float64()),
        "first_trade_id": pa.array([10, 11, 12, 13], type=pa.int64()),
        "last_trade_id": pa.array([10, 11, 12, 13], type=pa.int64()),
        "timestamp": pa.array([base + 1_000, base + 2_000, base + 3_000, base + 4_000], type=pa.int64()),
        "is_buyer_maker": pa.array([False, True, False, True], type=pa.bool_()),
    })
    pq.write_table(table.slice(0, 2), tape / "seg-10-11.parquet")
    pq.write_table(table.slice(2, 2), tape / "seg-12-13.parquet")
    audit = scan_agg_trades_tape(tape)
    assert audit["segments"] == 2 and audit["rows"] == 4 and audit["gaps"] == 0

    out = tmp_path / "replay_data"
    manifest = assemble_replay_data(
        tmp_path / "data", out, start_ms=base + 1_500, end_ms=base + 3_500, link_dirs=(),
    )
    cut = pq.read_table(out / "btcusdt" / "aggTrades" / "2026-01-01.parquet")
    assert cut.column("agg_trade_id").to_pylist() == [11, 12]
    assert manifest["aggTrades_continuity"]["2026-01-01"]["gaps"] == 0
    assert manifest["aggTrades_rows_written"]["2026-01-01"] == 2

    # A gap in aggregate trade ids fails closed during continuity scan.
    bad = tmp_path / "bad" / "btcusdt" / "aggTrades_tape" / "2026-01-01"
    bad.mkdir(parents=True)
    pq.write_table(table.take([0, 1]), bad / "seg-10-11.parquet")
    pq.write_table(table.take([3]), bad / "seg-13-13.parquet")
    with pytest.raises(ValueError, match="id (range mismatch|discontinuity)"):
        scan_agg_trades_tape(bad)


def test_paper_lane_refuses_forbidden_flags_and_abbreviations_before_import():
    import pytest
    from backend_nautilus.analysis.paper_replay.paper_trace import (
        assert_paper_only_argv,
        build_paper_argv,
    )

    for bad in (
        "--testnet", "--testnet-exec", "--real", "--mainnet-exec",
        "--test", "--testn", "--testnet-e", "--rea", "--main", "--mainnet",
        "--real=true",
    ):
        with pytest.raises(ValueError, match="paper-only"):
            assert_paper_only_argv(["--strategy", "x", bad])
    assert_paper_only_argv(["--strategy", "x", "--capital", "500"])

    class Args:
        strategy = "paper_l2_smoke"
        strategies_dir = "D:/s"
        data_dir = "D:/d"
        state_file = "D:/st.json"
        session_id = "ev1"
        capital = 500.0
        leverage = 5
        fees_pct = 0.055
        maker_fees_pct = 0.02
        heartbeat = 60
        verbose = False
        allow_latency_unvalidated = True
        allow_robustness_unvalidated = True
        allow_screening_depth_live = True
        native_brackets = False
        l2_depth_levels = 1234

    argv = build_paper_argv(Args())
    assert "--l2-depth-levels" in argv
    assert argv[argv.index("--l2-depth-levels") + 1] == "1234"
    assert "--execution-mode" in argv and "nautilus_trade_fill" in argv
    assert not any(x.startswith(("--testnet", "--real", "--mainnet")) for x in argv)


def test_observer_is_behaviour_neutral_bounded_and_records_new_trace_fields(tmp_path):
    from types import SimpleNamespace
    from backend_nautilus.analysis.paper_replay.observer import (
        TraceWriter,
        install_observer,
    )
    from backend_nautilus.analysis.paper_replay.trace import read_trace_file
    from backend_nautilus.signals.models import OptionalConditionsConfig, SignalCondition

    values = {"x": 1.0, "ask": 10.0, "bid": 5.0, "layering_signal": "OK"}

    class Registry:
        def get(self, key):
            return values.get(key)

    class Bridge:
        def get(self, module, key):
            return values.get(key)

        def get_module(self, name):
            return object()

    class DummyStrategy:
        def __init__(self):
            self.calls = []
            self.orders = []
            self.signals = []
            self.fills = []
            self.quotes = []
            self._strategies = {"s": SimpleNamespace(
                name="s", enabled=True, cooldown_seconds=20,
                required_conditions=[
                    SignalCondition(module="depth", indicator="x", operator=">", value=0, description="x>0"),
                    SignalCondition(module="depth", indicator="ask", operator=">", value=None, value_indicator="bid", description="ask>bid"),
                ],
                optional_conditions=OptionalConditionsConfig(
                    min_required=0,
                    conditions=[SignalCondition(module="depth", indicator="layering_signal", operator="!=", value="NONE", description="layering")],
                ),
            )}
            self._config = SimpleNamespace(registry=Registry(), live_mode=True)
            self._trigger_evaluator = SimpleNamespace(registry=Bridge())
            self._last_signal_time = {}
            self._current_position = None
            self._native_open_trade = None
            self._on_change_depth_holds = {"h1": (frozenset({"x"}), 1)}
            self._deferred_native_entry = None
            self._limit_entry = None
            self._pending_native_entry = None
            self._native_entry_submit_outcome = None
            self._live_depth_session = SimpleNamespace(
                _dispatcher=SimpleNamespace(_skipped_total=3),
            )
            self.cache = SimpleNamespace(order=lambda cid: SimpleNamespace(tags=["RTB-LEG:take_profit_1"]))

        def _maybe_evaluate_on_change(self, now_ms, ts_event, price, *, discontinuity=False):
            self.calls.append(("cond", int(now_ms), int(ts_event), price, discontinuity))

        def on_quote_tick(self, tick):
            self.quotes.append((int(tick.ts_event), float(tick.bid_price), float(tick.ask_price)))

        def on_order_filled(self, event):
            self.fills.append((str(event.client_order_id), int(event.ts_event), float(event.last_px)))

        def _submit_native_limit_tif_entry(self, sig, side, qty, limit_price, entry_order):
            self.orders.append((str(sig), str(side), float(qty), float(limit_price), str(entry_order)))
            if self._pending_native_entry is None:
                self._pending_native_entry = {}
            self._pending_native_entry["client_order_id"] = "cid-1"
            self._native_entry_submit_outcome = "submitted"
            return True

        def _submit_native_market_entry(self, sig, side, qty):
            self.orders.append((str(sig), str(side), float(qty)))
            if self._pending_native_entry is None:
                self._pending_native_entry = {}
            self._pending_native_entry["client_order_id"] = "cid-2"
            self._native_entry_submit_outcome = "submitted"
            return True

    def run_sequence(cls):
        values.update({"x": 1.0, "ask": 10.0, "bid": 5.0, "layering_signal": "OK"})
        s = cls()
        s._maybe_evaluate_on_change(1000, 1000_000_000, 100.0)
        s._maybe_evaluate_on_change(1000, 1000_000_000, 100.0)  # no change -> not written
        s.on_quote_tick(SimpleNamespace(ts_event=1000_000_000, bid_price=99.5, ask_price=100.5))
        values["ask"] = 3.0  # condition flips false
        s._maybe_evaluate_on_change(1100, 1100_000_000, 100.0)
        s._live_depth_session._dispatcher._skipped_total = 4  # skipped change
        s._last_signal_time["s"] = 1000.0
        s._current_position = SimpleNamespace(direction="LONG", remaining_pct=100.0)
        s._maybe_evaluate_on_change(1150, 1150_000_000, 100.0)
        s._pending_native_entry = {
            "intended_time": 1200.0, "intended_price": 100.0,
            "submit_time": 1201.0, "submit_price": 100.1,
            "client_order_id": "cid-1",
        }
        sig = SimpleNamespace(strategy_name="s", type=SimpleNamespace(value="LONG"))
        s._submit_native_limit_tif_entry(sig, "BUY", 0.02, 100.2, "limit_fok")
        s.on_order_filled(SimpleNamespace(client_order_id="cid-1", ts_event=1250_000_000, last_px=100.1,
                                        order_side="BUY", order_type="LIMIT", last_qty=0.02,
                                        commission=0.01))
        s._signals_public = list(s.signals)
        return s

    baseline = run_sequence(DummyStrategy)
    obs_dir = tmp_path / "trace.jsonl"
    writer = TraceWriter(obs_dir, max_queue=64)
    handle = install_observer(DummyStrategy, writer=writer, side="paper", clock_ms=lambda: 9000, l2_depth_levels=1234)
    try:
        observed = run_sequence(DummyStrategy)
    finally:
        handle.uninstall()
        writer.close()

    assert observed.calls == baseline.calls
    assert observed.orders == baseline.orders
    assert observed.quotes == baseline.quotes
    assert observed.fills == baseline.fills
    assert observed.signals == baseline.signals
    assert writer.stats["errors"] == 0

    lines = obs_dir.read_text(encoding="utf-8").splitlines()
    assert lines and all(len(line) < 400 for line in lines)
    parsed = read_trace_file(str(obs_dir))
    conds = parsed["conditions"]
    assert len(conds) == 3  # initial + value change + skipped change; duplicate suppressed
    first = conds[0]
    assert first.timestamp_ms == 1000
    assert first.processing_time_ms == 9000
    assert first.values["x"] == 1.0
    assert first.full_condition is True
    assert first.held_keys == ("h1",)
    assert first.skipped_snapshots == 3
    assert conds[-1].cooldown_remaining_ms > 0
    assert conds[-1].position_open is True
    assert parsed["header"]["l2_depth_levels"] == 1234
    assert parsed["entry_submits"][0]["best_bid"] == 99.5
    assert parsed["entry_submits"][0]["best_ask"] == 100.5
    assert parsed["fills"][0]["role"] == "take_profit_1"
    assert parsed["fills"][0]["target"] is True
    assert parsed["fills"][0]["best_bid"] == 99.5


def test_condition_intervals_warmup_and_edge_differences():
    cond_paper = ((
        ConditionSample(0, {"x": 1.0}, {"a": True}, {}, True),
        ConditionSample(100_000, {"x": 0.0}, {"a": False}, {}, False),
        ConditionSample(350_000, {"x": 1.0}, {"a": True}, {}, True),
        ConditionSample(450_000, {"x": 0.0}, {"a": False}, {}, False),
        ConditionSample(500_000, {"x": 1.0}, {"a": True}, {}, True),
    ))
    cond_replay = ((
        ConditionSample(0, {"x": 1.0}, {"a": True}, {}, True),
        ConditionSample(150_000, {"x": 0.0}, {"a": False}, {}, False),
        ConditionSample(350_000, {"x": 1.0}, {"a": True}, {}, True),
        ConditionSample(400_000, {"x": 0.0}, {"a": False}, {}, False),
        ConditionSample(500_000, {"x": 1.0}, {"a": True}, {}, True),
        ConditionSample(550_000, {"x": 0.0}, {"a": False}, {}, False),
    ))
    paper = SessionData("paper", conditions=cond_paper, start_ms=0, end_ms=600_000,
                        meta={"session_start_ms": 0})
    replay = SessionData("replay", conditions=cond_replay, start_ms=0, end_ms=600_000)

    result = compare_sessions(paper, replay, condition_edge_tolerance_ms=100_000)
    sig = result["signals"]
    assert sig["condition_interval_agreement_pct"] == round(200 / 350 * 100, 4)
    assert sig["condition_state_time_agreement_pct"] == 75.0
    assert sig["condition_interval_agreement_warmup_pct"] == round(100 / 150 * 100, 4)
    assert sig["condition_interval_agreement_post_warmup_pct"] == 50.0
    assert sig["condition_state_time_agreement_warmup_pct"] == round(250 / 300 * 100, 4)
    assert sig["condition_state_time_agreement_post_warmup_pct"] == round(200 / 300 * 100, 4)
    assert sig["paper_warmup_period_ms"] == [0, 300_000]
    edges = sig["condition_edge_differences"]
    assert edges["starts"]["count"] == 3
    assert edges["starts"]["max"] == 0
    assert edges["ends"]["count"] == 3
    assert edges["ends"]["min"] == -50_000
    assert edges["ends"]["p50"] == 50_000
    assert edges["ends"]["max"] == 50_000


def test_unmatched_trade_classification_and_position_independent_exits():
    from backend_nautilus.analysis.paper_replay.compare import compare_position_independent_exits

    # Matched trade exits at 2000 (paper) vs 5000 (replay), leaving Replay open.
    matched_p = _trade(1000, exit_reason="take_profit_2", exit_ts=2000, pnl=1.0)
    matched_r = _trade(1000, exit_reason="take_profit_2", exit_ts=5000, pnl=1.0)
    # Paper entries while Replay is open (3000) and while paper's own 3000 trade is open (3500).
    p3000 = _trade(3000, exit_reason="take_profit_1", exit_ts=4000, pnl=0.2)
    r3500 = _trade(3500, exit_reason="stop_loss", exit_ts=4500, pnl=-0.1)
    # Refused/killed: paper trade exists while Replay decision killed at same time.
    p8000 = _trade(8000, exit_reason="stop_loss", exit_ts=8500, pnl=-0.2)
    # Signal difference: paper trade at 12000 while Replay condition false.
    p12000 = _trade(12000, exit_reason="stop_loss", exit_ts=12500, pnl=-0.2)
    # Unexplained: Replay-only entry while both conditions true and flat.
    r16000 = _trade(16000, exit_reason="take_profit_2", exit_ts=16500, pnl=0.3)

    paper = SessionData(
        "paper",
        decisions=(
            _decision(1000), _decision(3000), _decision(8000), _decision(12000),
        ),
        trades=(matched_p, p3000, p8000, p12000),
        conditions=_samples(((0, True), (11000, True), (11500, False), (12000, True), (14000, True))),
        start_ms=0, end_ms=20000,
        meta={"cooldown_ms": 0},
    )
    replay = SessionData(
        "replay",
        decisions=(
            _decision(1000), _decision(3500),
            _decision(8000, status="killed"),
            _decision(16000),
        ),
        trades=(matched_r, r3500, r16000),
        conditions=_samples(((0, True), (11000, False), (11500, False), (12000, False), (14000, True))),
        start_ms=0, end_ms=20000,
        meta={"cooldown_ms": 0},
    )
    # Re-seed condition samples with actual points (helper only sets values).
    from backend_nautilus.analysis.paper_replay.models import ConditionSample
    paper = SessionData(
        "paper", decisions=paper.decisions, trades=paper.trades,
        conditions=(
            ConditionSample(0, {"x": 1.0}, {"a": True}, {}, True),
            ConditionSample(11000, {"x": 1.0}, {"a": True}, {}, True),
            ConditionSample(11500, {"x": 0.0}, {"a": False}, {}, False),
            ConditionSample(12000, {"x": 1.0}, {"a": True}, {}, True),
            ConditionSample(14000, {"x": 1.0}, {"a": True}, {}, True),
        ),
        start_ms=0, end_ms=20000, meta={"cooldown_ms": 0},
    )
    replay = SessionData(
        "replay", decisions=replay.decisions, trades=replay.trades,
        conditions=(
            ConditionSample(0, {"x": 1.0}, {"a": True}, {}, True),
            ConditionSample(11000, {"x": 0.0}, {"a": False}, {}, False),
            ConditionSample(11500, {"x": 0.0}, {"a": False}, {}, False),
            ConditionSample(12000, {"x": 0.0}, {"a": False}, {}, False),
            ConditionSample(14000, {"x": 1.0}, {"a": True}, {}, True),
        ),
        start_ms=0, end_ms=20000, meta={"cooldown_ms": 0},
    )
    result = compare_sessions(paper, replay, decision_tolerance_ms=100, trade_tolerance_ms=100)
    cls = result["unmatched_trade_classification"]
    by_time = {item["decision_time_ms"]: item for item in cls["items"]}
    assert by_time[3000]["classification"] == "position_or_cooldown_shift"
    assert by_time[3000]["named_exit"]["matched_entry_decision_ms"] == 1000
    assert by_time[3000]["named_exit"]["exit_reason"] == "take_profit_2"
    assert by_time[3500]["classification"] == "position_or_cooldown_shift"
    assert by_time[3500]["named_exit"]["matched_entry_decision_ms"] == 1000
    assert by_time[8000]["classification"] == "refused_or_killed_entry"
    assert by_time[12000]["classification"] == "signal_difference"
    assert by_time[16000]["classification"] == "unexplained"
    assert by_time[16000]["defect_candidate"] is True
    assert [x["decision_time_ms"] for x in cls["defect_candidates"]] == [16000]

    # Position-independent exits: all paper entries are replayed as given.
    forced = SessionData(
        "forced",
        trades=(
            _trade(1000, exit_reason="take_profit_2", exit_ts=2000, pnl=1.0),
            _trade(3000, exit_reason="stop_loss", exit_ts=3400, pnl=-0.2),
            _trade(8000, exit_reason="stop_loss", exit_ts=8500, pnl=-0.2),
            _trade(12000, exit_reason="stop_loss", exit_ts=12500, pnl=-0.2),
        ),
        meta={"forced_entries": [
            {"index": 0, "ok": True, "client_order_id": "f0"},
            {"index": 1, "ok": True, "client_order_id": "f1"},
            {"index": 2, "ok": True, "client_order_id": "f2"},
            {"index": 3, "ok": True, "client_order_id": "f3"},
        ]},
    )
    pos_ind = compare_position_independent_exits(paper, forced, tolerance_ms=100)
    assert pos_ind["matched"] == 4
    assert pos_ind["unmatched_paper_entries"] == 0
    diffs = {d["paper_decision_time_ms"]: d for d in pos_ind["exit_differences"]}
    assert diffs[3000]["exit_reason_match"] is False
    assert diffs[3000]["paper_exit_reasons"] == ["take_profit_1"]
    assert diffs[3000]["replay_exit_reasons"] == ["stop_loss"]
    assert diffs[3000]["exit_time_delta_ms"] == 600
    assert diffs[1000]["exit_reason_match"] is True
    # Result integration: compare_sessions exposes the section when forced replay is supplied.
    full = compare_sessions(paper, replay, decision_tolerance_ms=100, trade_tolerance_ms=100,
                            forced_replay=forced)
    assert full["position_independent_exits"]["matched"] == 4


def test_view_difference_warning_and_l2_depth_levels_passthrough():
    paper = SessionData(
        "paper", decisions=(), trades=(), conditions=_samples(((0, True),)),
        start_ms=0, end_ms=100,
        meta={"book_view": {"levels_per_side": 2000, "selection": "nearest_touch"}},
    )
    replay_same = SessionData(
        "replay", conditions=_samples(((0, True),)), start_ms=0, end_ms=100,
        meta={"book_view": {"levels_per_side": 2000, "selection": "nearest_touch"}},
    )
    same = compare_sessions(paper, replay_same)
    assert same["views"]["same_view"] is True
    assert same["views"]["warnings"] == []

    replay_diff = SessionData(
        "replay", conditions=_samples(((0, True),)), start_ms=0, end_ms=100,
        meta={"book_view": {"levels_per_side": 500, "selection": "nearest_touch"}},
    )
    diff = compare_sessions(paper, replay_diff)
    assert diff["views"]["same_view"] is False
    assert diff["views"]["warnings"]
    assert "2000" in diff["views"]["warnings"][0] and "500" in diff["views"]["warnings"][0]

    import scripts.compare_paper_replay as cmp
    from types import SimpleNamespace
    ns = SimpleNamespace(
        replay_strategy="s", replay_from="2026-01-01", replay_to="2026-01-01",
        replay_strategies_dir="D:/s", replay_data_dir="D:/d", replay_output_dir="D:/o",
        replay_capital=500.0, replay_leverage=5, replay_fees_pct=0.055,
        replay_maker_fees_pct=0.02, replay_max_ticks=0, replay_verbose=False,
        l2_depth_levels=1500,
    )
    argv = cmp._replay_argv(ns)
    assert "--l2-depth-levels" in argv
    assert argv[argv.index("--l2-depth-levels") + 1] == "1500"



def test_observer_failures_are_logged_and_ignored(tmp_path, caplog):
    import logging
    from backend_nautilus.analysis.paper_replay.observer import TraceWriter, install_observer

    class BadStrategies:
        def items(self):
            raise RuntimeError("strategies boom")

        def __bool__(self):
            return True

    class Strategy:
        def __init__(self):
            self.calls = []
            self._strategies = BadStrategies()
            self._config = type("C", (), {"registry": object(), "live_mode": True})()
            self._trigger_evaluator = type("E", (), {"registry": object()})()
            self._on_change_depth_holds = {}
            self._last_signal_time = {}
            self._current_position = None
            self._native_open_trade = None

        def _maybe_evaluate_on_change(self, now_ms, ts_event, price, *, discontinuity=False):
            self.calls.append(int(now_ms))

    writer = TraceWriter(tmp_path / "trace.jsonl")
    handle = install_observer(Strategy, writer=writer, side="paper", clock_ms=lambda: 1)
    try:
        s = Strategy()
        with caplog.at_level(logging.WARNING):
            s._maybe_evaluate_on_change(10, 10_000_000, 100.0)
        assert s.calls == [10]
        assert any("observer failure" in rec.getMessage() for rec in caplog.records)
    finally:
        handle.uninstall()
        writer.close()


def test_run_paper_cli_refuses_flags_before_importing_launcher():
    import sys
    import scripts.compare_paper_replay as cmp

    had = "scripts.run_live_nautilus" in sys.modules
    code = cmp.main(["run-paper", "--strategy", "x", "--test", "--paper-trace", "unused.jsonl"])
    assert code == 2
    if not had:
        assert "scripts.run_live_nautilus" not in sys.modules
