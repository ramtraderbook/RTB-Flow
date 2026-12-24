"""Read Replay output artifacts + compact/legacy trace into a ReplaySession."""
from __future__ import annotations

import gzip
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


def _bits_to_map(bits: Any, keys: list[str], legacy: Any = None) -> dict[str, bool]:
    if isinstance(legacy, dict) and legacy:
        return {str(k): bool(v) for k, v in legacy.items()}
    if isinstance(bits, str):
        return {k: (i < len(bits) and bits[i] == "1") for i, k in enumerate(keys)}
    return {}


def _open_trace_file(path: str):
    try:
        with open(path, "rb") as probe:
            magic = probe.read(2)
        if path.endswith(".gz") or magic == b"\x1f\x8b":
            return gzip.open(path, "rt", encoding="utf-8")
    except OSError:
        pass
    return open(path, "r", encoding="utf-8")


def read_trace_file(path: str) -> dict[str, Any]:
    """Read compact v2 and legacy v1 JSONL traces into one normalized dict."""
    out: dict[str, Any] = {
        "header": {},
        "conditions": [],
        "evaluations": [],
        "entry_submits": [],
        "fills": [],
        "forced_entries": [],
    }
    if not path or not os.path.isfile(path):
        return out
    header: dict[str, Any] = {}
    try:
        with _open_trace_file(path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = row.get("kind")
                if kind == "trace_header":
                    header = dict(row)
                    out["header"] = header
                    continue
                if kind == "condition":
                    out["conditions"].append(ConditionSample(
                        timestamp_ms=int(row.get("ts_ms", 0)),
                        values=dict(row.get("values") or {}),
                        required_met={str(k): bool(v) for k, v in (row.get("required_met") or {}).items()},
                        optional_met={str(k): bool(v) for k, v in (row.get("optional_met") or {}).items()},
                        full_condition=bool(row.get("full_condition", False)),
                        discontinuity=bool(row.get("discontinuity", False)),
                        position_open=row.get("position_open"),
                        processing_time_ms=row.get("processing_time_ms"),
                        cooldown_remaining_ms=row.get("cooldown_remaining_ms"),
                        position_side=row.get("position_side"),
                        position_quantity=_num(row.get("position_quantity")),
                        held_keys=tuple(str(k) for k in (row.get("held_keys") or [])),
                        skipped_snapshots=row.get("skipped_snapshots"),
                        pending_deferred=row.get("pending_deferred"),
                        limit_entry=row.get("limit_entry"),
                    ))
                    continue
                if kind == "evaluation":
                    out["evaluations"].append(EvalPoint(
                        timestamp_ms=int(row.get("ts_ms", 0)),
                        signal=str(row.get("signal", "")),
                        required_met=dict(row.get("required_met") or {}) or None,
                        optional_met=dict(row.get("optional_met") or {}) or None,
                    ))
                    continue
                if kind == "entry_submit":
                    out["entry_submits"].append({
                        "strategy": str(row.get("strategy", "")),
                        "decision_time_ms": row.get("decision_time_ms"),
                        "processing_time_ms": row.get("processing_time_ms"),
                        "decision_price": _num(row.get("decision_price")),
                        "submit_time_ms": row.get("submit_time_ms"),
                        "submit_price": _num(row.get("submit_price")),
                        "side": row.get("side"),
                        "result": row.get("result"),
                        "outcome": row.get("outcome"),
                        "client_order_id": row.get("client_order_id"),
                        "best_bid": _num(row.get("best_bid")),
                        "best_ask": _num(row.get("best_ask")),
                        "quote_ts_ms": row.get("quote_ts_ms"),
                        "fn": row.get("fn"),
                        "limit_price": _num(row.get("limit_price")),
                    })
                    continue
                if kind == "fill":
                    out["fills"].append(dict(row))
                    continue
                if kind == "forced_entry":
                    out["forced_entries"].append(dict(row))
                    continue
                k = row.get("k")
                if k == "c":
                    strategies = header.get("strategies") or {}
                    info = strategies.get(str(row.get("s"))) or {}
                    keys = info.get("watched_keys") or []
                    vals_raw = row.get("v") or []
                    values = {str(key): vals_raw[i] for i, key in enumerate(keys) if i < len(vals_raw)}
                    req_keys = info.get("required") or []
                    opt_keys = info.get("optional") or []
                    req = _bits_to_map(row.get("r"), req_keys)
                    opt = _bits_to_map(row.get("o"), opt_keys)
                    out["conditions"].append(ConditionSample(
                        timestamp_ms=int(row.get("t", 0)),
                        values=values,
                        required_met=req,
                        optional_met=opt,
                        full_condition=bool(row.get("f", 0)),
                        discontinuity=bool(row.get("d", 0)),
                        position_open=bool(row.get("z", 0)) if "z" in row else None,
                        processing_time_ms=int(row["p"]) if row.get("p") is not None else None,
                        cooldown_remaining_ms=int(row.get("cd", 0) or 0),
                        position_side=row.get("ps"),
                        position_quantity=_num(row.get("pq")),
                        held_keys=tuple(str(x) for x in (row.get("h") or [])),
                        skipped_snapshots=int(row["sk"]) if row.get("sk") is not None else None,
                        pending_deferred=bool(row.get("pd", 0)),
                        limit_entry=bool(row.get("le", 0)),
                    ))
                    continue
                if k == "e":
                    strategies = header.get("strategies") or {}
                    info = strategies.get(str(row.get("s"))) or {}
                    out["evaluations"].append(EvalPoint(
                        timestamp_ms=int(row.get("t", 0)),
                        signal=str(row.get("g", "")),
                        required_met=_bits_to_map(row.get("r"), info.get("required") or []) or None,
                        optional_met=_bits_to_map(row.get("o"), info.get("optional") or []) or None,
                    ))
                    continue
                if k == "s":
                    out["entry_submits"].append({
                        "strategy": str(row.get("s", "")),
                        "decision_time_ms": row.get("t"),
                        "processing_time_ms": row.get("p"),
                        "decision_price": _num(row.get("dp")),
                        "submit_time_ms": row.get("st"),
                        "submit_price": _num(row.get("sp")),
                        "side": row.get("side"),
                        "result": bool(row.get("ok", 0)),
                        "outcome": row.get("out"),
                        "client_order_id": row.get("cid"),
                        "best_bid": _num(row.get("bid")),
                        "best_ask": _num(row.get("ask")),
                        "quote_ts_ms": row.get("qts"),
                        "fn": row.get("fn"),
                        "limit_price": _num(row.get("lim")),
                    })
                    continue
                if k == "f":
                    out["fills"].append({
                        "timestamp_ms": row.get("t"),
                        "processing_time_ms": row.get("p"),
                        "client_order_id": row.get("cid"),
                        "side": row.get("side"),
                        "order_type": row.get("ot"),
                        "role": row.get("role"),
                        "target": bool(row.get("target", 0)),
                        "price": _num(row.get("px")),
                        "quantity": _num(row.get("qty")),
                        "best_bid": _num(row.get("bid")),
                        "best_ask": _num(row.get("ask")),
                        "quote_ts_ms": row.get("qts"),
                        "commission": _num(row.get("comm")),
                        "liquidity_side": row.get("liq"),
                    })
                    continue
                if k == "fe":
                    out["forced_entries"].append(dict(row))
                    continue
    except Exception:
        return out
    out["conditions"].sort(key=lambda s: (s.timestamp_ms, json.dumps(s.values, sort_keys=True, default=str)))
    out["evaluations"].sort(key=lambda e: (e.timestamp_ms, e.signal))
    return out


def parse_replay_session(output_dir: str, trace_path: str | None = None) -> ReplaySession:
    trades_path = os.path.join(output_dir, "trades.json")
    metrics_path = os.path.join(output_dir, "metrics.json")
    with open(metrics_path, "r", encoding="utf-8") as fh:
        metrics = json.load(fh)
    with open(trades_path, "r", encoding="utf-8") as fh:
        raw_trades = json.load(fh)

    trace = read_trace_file(trace_path or "")
    conditions = trace["conditions"]
    evaluations = trace["evaluations"]
    submissions = trace["entry_submits"]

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
                best_bid=_num(sub.get("best_bid")),
                best_ask=_num(sub.get("best_ask")),
                quote_ts_ms=sub.get("quote_ts_ms"),
            ))
        else:
            decisions.append(Decision(
                timestamp_ms=int(ts),
                side=side,
                decision_price=_num(sub.get("decision_price")),
                submit_time_ms=int(sub["submit_time_ms"]) if sub.get("submit_time_ms") is not None else None,
                submit_price=_num(sub.get("submit_price")),
                fill_time_ms=None,
                fill_price=None,
                status="killed",
                client_order_id=str(sub.get("client_order_id") or ""),
                processing_delay_ms=None,
                best_bid=_num(sub.get("best_bid")),
                best_ask=_num(sub.get("best_ask")),
                quote_ts_ms=sub.get("quote_ts_ms"),
            ))
    if not submissions:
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

    header = trace.get("header") or {}
    book_view = (
        metrics.get("raw_l2_book_view") or metrics.get("book_view")
        or header.get("book_view")
    )
    strategy_meta = header.get("strategies") or {}
    cooldown_ms = 0
    for entry in strategy_meta.values():
        try:
            cooldown_ms = max(cooldown_ms, int(entry.get("cooldown_ms", 0) or 0))
        except (TypeError, ValueError):
            pass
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
        "trace_fills": len(trace["fills"]),
        "book_view": book_view,
        "book_view_details": dict(book_view) if isinstance(book_view, dict) else None,
        "l2_depth_levels": header.get("l2_depth_levels"),
        "cooldown_ms": cooldown_ms,
        "forced_entries": list(trace["forced_entries"]),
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
