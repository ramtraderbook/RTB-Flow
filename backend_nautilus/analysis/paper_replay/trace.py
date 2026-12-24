"""Read Replay output artifacts + evaluation trace into a ReplaySession."""
from __future__ import annotations

import json
import os
from typing import Any

from .models import ConditionSample, Decision, EvalPoint, ReplaySession, TradeLeg


def _ns_to_ms(value: Any) -> int | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not (v == v) or v <= 0:
        return None
    return int(v // 1_000_000)


def _num(value: Any) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v == v else None


def _read_trace(trace_path: str) -> tuple[list[ConditionSample], list[EvalPoint], list[dict[str, Any]]]:
    conditions: list[ConditionSample] = []
    evaluations: list[EvalPoint] = []
    submissions: list[dict[str, Any]] = []
    if not trace_path or not os.path.isfile(trace_path):
        return conditions, evaluations, submissions
    with open(trace_path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = row.get("kind")
            if kind == "condition":
                conditions.append(ConditionSample(
                    timestamp_ms=int(row.get("ts_ms", 0)),
                    values=dict(row.get("values") or {}),
                    required_met={str(k): bool(v) for k, v in (row.get("required_met") or {}).items()},
                    optional_met={str(k): bool(v) for k, v in (row.get("optional_met") or {}).items()},
                    full_condition=bool(row.get("full_condition", False)),
                    discontinuity=bool(row.get("discontinuity", False)),
                    position_open=row.get("position_open"),
                ))
            elif kind == "evaluation":
                evaluations.append(EvalPoint(
                    timestamp_ms=int(row.get("ts_ms", 0)),
                    signal=str(row.get("signal", "")),
                    required_met=dict(row.get("required_met") or {}) or None,
                    optional_met=dict(row.get("optional_met") or {}) or None,
                ))
            elif kind == "entry_submit":
                submissions.append(row)
    conditions.sort(key=lambda s: (s.timestamp_ms, json.dumps(s.values, sort_keys=True, default=str)))
    evaluations.sort(key=lambda e: (e.timestamp_ms, e.signal))
    return conditions, evaluations, submissions


def parse_replay_session(output_dir: str, trace_path: str | None = None) -> ReplaySession:
    trades_path = os.path.join(output_dir, "trades.json")
    metrics_path = os.path.join(output_dir, "metrics.json")
    with open(metrics_path, "r", encoding="utf-8") as fh:
        metrics = json.load(fh)
    with open(trades_path, "r", encoding="utf-8") as fh:
        raw_trades = json.load(fh)

    conditions, evaluations, submissions = _read_trace(trace_path or "")

    trades: list[TradeLeg] = []
    trade_groups: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for row in raw_trades:
        intended_ms = int(row.get("entry_intended_time") or _ns_to_ms(row.get("entry_time")) or 0)
        side = str(row.get("direction") or "LONG")
        exit_time_ms = _ns_to_ms(row.get("exit_fill_time_ms")) if row.get("exit_fill_time_ms") is not None else _ns_to_ms(row.get("exit_time"))
        if row.get("exit_fill_time_ms") is not None:
            try:
                exit_time_ms = int(row["exit_fill_time_ms"])
            except (TypeError, ValueError):
                pass
        closed = str(row.get("status") or "") == "CLOSED"
        trades.append(TradeLeg(
            entry_intended_time_ms=intended_ms,
            side=side,
            decision_price=_num(row.get("entry_intended_price")),
            entry_submit_time_ms=int(row["entry_submit_time"]) if row.get("entry_submit_time") is not None else None,
            entry_submit_price=_num(row.get("entry_submit_price")),
            entry_fill_time_ms=_ns_to_ms(row.get("entry_time")),
            entry_price=_num(row.get("entry_price")),
            exit_time_ms=exit_time_ms if closed else None,
            exit_price=_num(row.get("exit_price")) if closed else None,
            exit_reason=str(row.get("exit_reason") or "") if closed else None,
            pnl_net=_num(row.get("pnl_net")) if closed else None,
            entry_fee=_num(row.get("entry_fee")),
            exit_fee=_num(row.get("exit_fee")),
            is_partial=bool(row.get("is_partial")),
            quantity=_num(row.get("entry_quantity")),
            client_order_id=row.get("client_order_id"),
        ))
        trade_groups.setdefault((intended_ms, side), []).append(row)

    # Merge fills into trace submissions by decision timestamp + side.
    decisions: list[Decision] = []
    filled_by_ts_side: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for row in raw_trades:
        intended_ms = int(row.get("entry_intended_time") or _ns_to_ms(row.get("entry_time")) or 0)
        side = str(row.get("direction") or "LONG")
        filled_by_ts_side.setdefault((intended_ms, side), []).append(row)

    for sub in submissions:
        ts = sub.get("decision_time_ms")
        if ts is None:
            continue
        side = str(sub.get("side") or "LONG")
        if side in ("BUY",):
            side = "LONG"
        elif side in ("SELL",):
            side = "SHORT"
        matched = filled_by_ts_side.get((int(ts), side))
        if not matched and side not in ("LONG", "SHORT"):
            for key in filled_by_ts_side:
                if key[0] == int(ts):
                    matched = filled_by_ts_side[key]
                    side = key[1]
                    break
        if matched:
            row = matched[0]
            decisions.append(Decision(
                timestamp_ms=int(ts),
                side=side,
                decision_price=_num(sub.get("decision_price")),
                submit_time_ms=int(sub["submit_time_ms"]) if sub.get("submit_time_ms") is not None else None,
                submit_price=_num(sub.get("submit_price")),
                fill_time_ms=_ns_to_ms(row.get("entry_time")),
                fill_price=_num(row.get("entry_price")),
                status="filled",
                client_order_id=str(sub.get("client_order_id") or row.get("client_order_id") or ""),
                processing_delay_ms=None,
            ))
        else:
            killed = not bool(sub.get("result")) or str(sub.get("outcome") or "") in ("refused",)
            decisions.append(Decision(
                timestamp_ms=int(ts),
                side=side,
                decision_price=_num(sub.get("decision_price")),
                submit_time_ms=int(sub["submit_time_ms"]) if sub.get("submit_time_ms") is not None else None,
                submit_price=_num(sub.get("submit_price")),
                fill_time_ms=None,
                fill_price=None,
                status="killed" if killed else "submitted",
                client_order_id=str(sub.get("client_order_id") or ""),
                processing_delay_ms=None,
            ))
    if not submissions:
        # Fallback: one decision per unique trade entry group.
        for (ts, side), rows in sorted(trade_groups.items()):
            row = rows[0]
            decisions.append(Decision(
                timestamp_ms=int(ts),
                side=side,
                decision_price=_num(row.get("entry_intended_price")),
                submit_time_ms=int(row["entry_submit_time"]) if row.get("entry_submit_time") is not None else None,
                submit_price=_num(row.get("entry_submit_price")),
                fill_time_ms=_ns_to_ms(row.get("entry_time")),
                fill_price=_num(row.get("entry_price")),
                status="filled",
                client_order_id=str(row.get("client_order_id") or ""),
            ))
    decisions.sort(key=lambda d: (d.timestamp_ms, 0 if d.status == "filled" else 1, d.client_order_id or ""))

    meta = {
        "source": "replay_output",
        "execution_mode": metrics.get("execution_mode"),
        "validation_status": metrics.get("validation_status"),
        "result_class": metrics.get("result_class"),
        "capital": metrics.get("capital"),
        "leverage": metrics.get("leverage"),
        "entry_order": metrics.get("entry_order"),
        "max_slippage_bps": metrics.get("max_slippage_bps"),
        "liquidity_assumption": metrics.get("liquidity_assumption"),
        "entries_killed": metrics.get("entries_killed"),
        "limit_tif_entry": metrics.get("limit_tif_entry"),
        "evaluation_mode": metrics.get("evaluation_mode"),
        "evaluation_l2_update_ms": metrics.get("evaluation_l2_update_ms"),
        "strategy_yaml_sha256": metrics.get("strategy_yaml_sha256"),
        "total_trades": metrics.get("total_trades"),
        "total_pnl": metrics.get("total_pnl"),
        "replay_end_decision_ms": metrics.get("replay_end_decision_ms"),
        "days_missing": metrics.get("days_missing"),
        "max_ticks": metrics.get("max_ticks"),
        "latency_model_ms": metrics.get("latency_model_ms"),
        "entry_signal_count": metrics.get("entry_signal_count"),
        "trace_conditions": len(conditions),
        "trace_evaluations": len(evaluations),
        "trace_submissions": len(submissions),
    }
    all_ts = [c.timestamp_ms for c in conditions] + [d.timestamp_ms for d in decisions] + [e.timestamp_ms for e in evaluations]
    for t in trades:
        if t.entry_fill_time_ms is not None:
            all_ts.append(t.entry_fill_time_ms)
    start_ms = min(all_ts) if all_ts else None
    end_ms = max(all_ts) if all_ts else None
    if start_ms is not None and end_ms is not None and end_ms <= start_ms:
        end_ms = start_ms + 1
    return ReplaySession(
        name=os.path.basename(os.path.normpath(output_dir)),
        decisions=tuple(decisions),
        trades=tuple(trades),
        conditions=tuple(conditions),
        evaluations=tuple(evaluations),
        start_ms=start_ms,
        end_ms=end_ms,
        meta=meta,
    )
