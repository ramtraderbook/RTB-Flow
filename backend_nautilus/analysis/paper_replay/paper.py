"""Parse paper-session artifacts (snapshot.json + live log) into a session."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import re
from typing import Any

from .models import Decision, EvalPoint, PaperSession, TradeLeg
from .trace import read_trace_file

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_STD_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}) UTC")
_ISO_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+)Z")
_EVAL_RE = re.compile(
    r"signals\.trigger_evaluator \| \[([^\]]+)\] signal=(\w+) convergence=(\d+) "
    r"required_ok=(\w+) optional_ok=(\w+)\((\d+)/(\d+)\)"
)
_DEFERRED_RE = re.compile(
    r"signals\.yaml_signal_strategy \| \[([^\]]+)\] native entry deferred "
    r"signal=(\w+) price=([\d.]+) ts=(\d+)"
)
_SUBMITTED_RE = re.compile(
    r"signals\.yaml_signal_strategy \| \[([^\]]+)\] native entry submitted "
    r"signal=(\w+) price=([\d.]+) ts=(\d+)"
)
_FILL_RE = re.compile(
    r"entry fill cid=(\S+) decision_time=(\d+) decision_price=([\d.]+) "
    r"submit_time=(\d+) submit_price=([\d.]+) fill_time=(\d+) fill_price=([\d.]+)"
)
_INIT_RE = re.compile(
    r"OrderInitialized\(instrument_id=[^,]+(?:, [^)]*?)?client_order_id=([^,]+), "
    r"side=(\w+), type=(\w+), quantity=([\d.]+), time_in_force=(\w+)"
)
_SUBMITTED_EVT_RE = re.compile(
    r"\[EVT\] OrderSubmitted\(.*?client_order_id=([^,]+).*?ts_event=(\d+)"
)


def _wall_ms(line: str) -> int | None:
    m = _STD_TS_RE.match(line)
    if m:
        dt = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=timezone.utc)
        return int(round(dt.timestamp() * 1000.0))
    m = _ISO_TS_RE.match(line)
    if m:
        raw = m.group(1)
        # Nautilus ISO timestamps may carry nanoseconds; datetime handles micros.
        if "." in raw:
            head, frac = raw.split(".", 1)
            frac = (frac + "000000")[:6]
            raw = f"{head}.{frac}"
        dt = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S.%f").replace(tzinfo=timezone.utc)
        return int(round(dt.timestamp() * 1000.0))
    return None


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


def parse_paper_session(
    log_path: str,
    snapshot_path: str,
    *,
    strategy_name: str | None = None,
    trace_path: str | None = None,
) -> PaperSession:
    with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
        log_text = _ANSI_RE.sub("", fh.read())
    with open(snapshot_path, "r", encoding="utf-8") as fh:
        snapshot = json.load(fh)

    lines = log_text.splitlines()
    cid_side: dict[str, str] = {}
    cid_order_type: dict[str, str] = {}
    cid_init_line: dict[str, int] = {}
    init_order: list[str] = []
    fill_rows: list[dict[str, Any]] = []
    submitted_rows: list[dict[str, Any]] = []
    deferred_wall_by_ts: dict[int, int] = {}
    evaluator_rows: list[dict[str, Any]] = []
    submitted_evt_line_ts: dict[int, int] = {}

    for line_no, line in enumerate(lines):
        wall = _wall_ms(line)
        m = _INIT_RE.search(line)
        if m:
            cid, side_raw, otype = m.group(1), m.group(2), m.group(3)
            cid_side[cid] = "LONG" if side_raw == "BUY" else "SHORT"
            cid_order_type[cid] = otype
            cid_init_line[cid] = line_no
            init_order.append(cid)
        m = _EVAL_RE.search(line)
        if m:
            evaluator_rows.append({
                "line_no": line_no,
                "wall_ms": wall,
                "strategy": m.group(1),
                "signal": m.group(2),
                "convergence": int(m.group(3)),
                "required_ok": m.group(4) == "True",
                "optional_ok": m.group(5) == "True",
                "optional_passed": int(m.group(6)),
                "optional_total": int(m.group(7)),
            })
        m = _DEFERRED_RE.search(line)
        if m:
            ts = int(m.group(4))
            if wall is not None:
                deferred_wall_by_ts[ts] = wall
            submitted_rows.append({
                "line_no": line_no,
                "wall_ms": wall,
                "strategy": m.group(1),
                "signal": m.group(2),
                "price": float(m.group(3)),
                "ts": ts,
                "kind": "deferred",
            })
            continue
        m = _SUBMITTED_RE.search(line)
        if m:
            ts = int(m.group(4))
            if wall is not None:
                submitted_evt_line_ts[ts] = wall
            submitted_rows.append({
                "line_no": line_no,
                "wall_ms": wall,
                "strategy": m.group(1),
                "signal": m.group(2),
                "price": float(m.group(3)),
                "ts": ts,
                "kind": "submitted",
            })
            continue
        m = _FILL_RE.search(line)
        if m:
            fill_rows.append({
                "line_no": line_no,
                "wall_ms": wall,
                "cid": m.group(1),
                "decision_time": int(m.group(2)),
                "decision_price": float(m.group(3)),
                "submit_time": int(m.group(4)),
                "submit_price": float(m.group(5)),
                "fill_time": int(m.group(6)),
                "fill_price": float(m.group(7)),
            })

    trades_raw = snapshot.get("trade_history") or []
    trade_by_intended: dict[int, list[dict[str, Any]]] = {}
    for row in trades_raw:
        key = int(row.get("entry_intended_time") or 0)
        trade_by_intended.setdefault(key, []).append(row)

    # Filled decisions from the explicit entry-fill log line.
    decisions: list[Decision] = []
    used_submitted_lines: set[int] = set()
    for row in fill_rows:
        ts = int(row["decision_time"])
        side = cid_side.get(row["cid"])
        if side is None:
            for tr in trade_by_intended.get(ts, []):
                if tr.get("direction"):
                    side = str(tr["direction"])
                    break
        side = side or "LONG"
        # Match the submitted log line by submit timestamp / decision timestamp.
        submit_line = None
        for cand in submitted_rows:
            if cand["line_no"] in used_submitted_lines:
                continue
            if int(cand["ts"]) == int(row["submit_time"]):
                submit_line = cand
                break
        if submit_line is None:
            for cand in submitted_rows:
                if cand["line_no"] in used_submitted_lines:
                    continue
                if int(cand["ts"]) == ts and cand["kind"] == "submitted":
                    submit_line = cand
                    break
        if submit_line is not None:
            used_submitted_lines.add(submit_line["line_no"])
        deferred_wall = deferred_wall_by_ts.get(ts)
        processing_delay = (deferred_wall - ts) if deferred_wall is not None else None
        decisions.append(Decision(
            timestamp_ms=ts,
            side=side,
            decision_price=float(row["decision_price"]),
            submit_time_ms=int(row["submit_time"]),
            submit_price=float(row["submit_price"]),
            fill_time_ms=int(row["fill_time"]),
            fill_price=float(row["fill_price"]),
            status="filled",
            client_order_id=row["cid"],
            processing_delay_ms=processing_delay,
        ))

    # Remaining submitted entries are killed/unfilled decisions.
    for cand in submitted_rows:
        if cand["kind"] != "submitted" and any(
            int(c["ts"]) == int(cand["ts"]) and c["kind"] == "submitted"
            for c in submitted_rows
        ):
            # Prefer the paired submitted line over the deferred line for the
            # same decision timestamp; avoid double counting.
            continue
        if cand["line_no"] in used_submitted_lines:
            continue
        if any(dec.timestamp_ms == int(cand["ts"]) for dec in decisions):
            continue
        # Skip a deferred entry that has a paired submitted line later/earlier.
        if cand["kind"] == "deferred" and any(
            c["kind"] == "submitted" and int(c["ts"]) == int(cand["ts"])
            for c in submitted_rows
        ):
            continue
        signal = str(cand["signal"])
        side = "SHORT" if signal == "SHORT" else ("LONG" if signal in ("LONG", "BUY") else signal)
        wall = cand.get("wall_ms")
        processing_delay = (wall - int(cand["ts"])) if wall is not None else None
        decisions.append(Decision(
            timestamp_ms=int(cand["ts"]),
            side=side,
            decision_price=float(cand["price"]),
            submit_time_ms=None,
            submit_price=None,
            fill_time_ms=None,
            fill_price=None,
            status="killed",
            processing_delay_ms=processing_delay,
        ))
    decisions.sort(key=lambda d: (d.timestamp_ms, 0 if d.status == "filled" else 1, d.client_order_id or ""))

    evaluations: list[EvalPoint] = []
    for row in evaluator_rows:
        if row["wall_ms"] is None:
            continue
        evaluations.append(EvalPoint(
            timestamp_ms=int(row["wall_ms"]),
            signal=str(row["signal"]),
            required_met=None,
            optional_met=None,
        ))
    for sig in snapshot.get("signal_log") or []:
        ts = _num(sig.get("ts"))
        ev = sig.get("evaluation") or {}
        if ts is None:
            continue
        evaluations.append(EvalPoint(
            timestamp_ms=int(ts),
            signal=str(sig.get("type") or ""),
            required_met=dict(ev.get("required_met") or {}) or None,
            optional_met=dict(ev.get("optional_met") or {}) or None,
        ))
    evaluations.sort(key=lambda e: (e.timestamp_ms, e.signal))

    trades: list[TradeLeg] = []
    for row in trades_raw:
        intended = int(row.get("entry_intended_time") or 0)
        side = str(row.get("direction") or "LONG")
        exit_time_ms = _ns_to_ms(row.get("exit_time"))
        status = str(row.get("status") or "")
        closed = status == "CLOSED" and exit_time_ms is not None
        trades.append(TradeLeg(
            entry_intended_time_ms=intended,
            side=side,
            decision_price=_num(row.get("entry_price_raw")),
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
            client_order_id=None,
        ))

    depth_feed = snapshot.get("depth_feed") or {}
    trace = read_trace_file(trace_path or "")
    trace_conditions = trace["conditions"]
    trace_evaluations = trace["evaluations"]
    book_view = (
        snapshot.get("raw_l2_book_view")
        or snapshot.get("book_view")
        or depth_feed.get("book_view")
        or trace.get("header", {}).get("book_view")
    )
    header_strategies = trace.get("header", {}).get("strategies") or {}
    cooldown_ms = 0
    for entry in header_strategies.values():
        try:
            cooldown_ms = max(cooldown_ms, int(entry.get("cooldown_ms", 0) or 0))
        except (TypeError, ValueError):
            pass
    meta = {
        "source": "paper_log_snapshot",
        "session_id": snapshot.get("session_id"),
        "snapshot_status": snapshot.get("status"),
        "strategy_yaml_sha256": snapshot.get("strategy_yaml_sha256"),
        "capital": snapshot.get("initial_capital", snapshot.get("capital")),
        "leverage": 5,
        "entry_order": snapshot.get("entry_order"),
        "max_slippage_bps": snapshot.get("max_slippage_bps"),
        "liquidity_assumption": snapshot.get("liquidity_assumption"),
        "evaluation_mode": snapshot.get("evaluation_mode"),
        "evaluation_l2_update_ms": snapshot.get("evaluation_l2_update_ms"),
        "entries_refused": snapshot.get("entries_refused"),
        "entries_refused_by_reason": dict(snapshot.get("entries_refused_by_reason") or {}),
        "entries_killed": snapshot.get("entries_killed"),
        "limit_tif_entry": dict(snapshot.get("limit_tif_entry") or {}),
        "pnl_total": snapshot.get("pnl_total"),
        "signals_today": snapshot.get("signals_today"),
        "depth_feed": {
            key: depth_feed.get(key)
            for key in (
                "state", "book_valid", "gap_snapshots", "skipped_total",
                "raw_snapshots", "bucketed_snapshots", "processed",
                "recovery_events",
            )
            if key in depth_feed
        },
        "bucketed_warmup": (
            dict(depth_feed.get("bucketed_warmup") or {})
            if isinstance(depth_feed.get("bucketed_warmup"), dict) else None
        ),
        "bucketed_warmup_completed_ts_ms": (
            (depth_feed.get("bucketed_warmup") or {}).get("completed_ts_ms")
            if isinstance(depth_feed.get("bucketed_warmup"), dict) else None
        ),
        "loop_lag": snapshot.get("loop_lag"),
        "log_evaluations": len(evaluator_rows),
        "log_submitted": len(submitted_rows),
        "log_filled": len(fill_rows),
        "book_view": book_view,
        "book_view_details": dict(depth_feed.get("book_view") or {}) if isinstance(depth_feed.get("book_view"), dict) else None,
        "l2_depth_levels": trace.get("header", {}).get("l2_depth_levels"),
        "cooldown_ms": cooldown_ms,
        "trace_available": bool(trace_path and os.path.isfile(trace_path)),
        "trace_conditions": len(trace_conditions),
        "trace_evaluations": len(trace_evaluations),
        "trace_entry_submits": trace["entry_submits"],
        "trace_fills": trace["fills"],
    }
    heartbeat = snapshot.get("heartbeat_ts")
    conditions = tuple(trace_conditions) if trace_conditions else ()
    eval_points = tuple(trace_evaluations) if trace_evaluations else tuple(evaluations)
    all_ts = (
        [d.timestamp_ms for d in decisions]
        + [e.timestamp_ms for e in eval_points]
        + [c.timestamp_ms for c in conditions]
    )
    start_ms = min(all_ts) if all_ts else None
    if conditions:
        meta["session_start_ms"] = int(min(c.timestamp_ms for c in conditions))
    end_ms = int(heartbeat) if isinstance(heartbeat, (int, float)) and heartbeat > 0 else (max(all_ts) if all_ts else None)
    if start_ms is not None and end_ms is not None and end_ms <= start_ms:
        end_ms = start_ms + 1
    return PaperSession(
        name=str(snapshot.get("session_id") or os.path.basename(os.path.dirname(snapshot_path)) or "paper"),
        decisions=tuple(decisions),
        trades=tuple(trades),
        conditions=conditions,
        evaluations=eval_points,
        start_ms=start_ms,
        end_ms=end_ms,
        meta=meta,
    )
