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


def _session(name, decisions, trades, cond_points=((0, True), (1000, False)), start=0, end=2000):
    return SessionData(
        name=name,
        decisions=tuple(decisions),
        trades=tuple(trades),
        conditions=_samples(cond_points),
        evaluations=(),
        start_ms=start,
        end_ms=end,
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
