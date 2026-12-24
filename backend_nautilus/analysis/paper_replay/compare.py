"""Pure, deterministic paper-vs-Replay comparison (S9 / T7a)."""
from __future__ import annotations

import math
from typing import Any, Iterable

from .models import ConditionSample, Decision, EvalPoint, SessionData, TradeLeg


# ---------------------------------------------------------------------------
# Small deterministic helpers
# ---------------------------------------------------------------------------

def _round(value: float | None, digits: int = 8) -> float | None:
    if value is None:
        return None
    if not math.isfinite(value):
        return None
    return round(float(value), digits)


def _bps(paper: float | None, replay: float | None) -> float | None:
    if paper is None or replay is None:
        return None
    try:
        p = float(paper)
        r = float(replay)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(p) and math.isfinite(r)) or r == 0.0:
        return None
    return round((p / r - 1.0) * 10_000.0, 4)


def _ms_delta(paper: int | None, replay: int | None) -> int | None:
    if paper is None or replay is None:
        return None
    return int(paper) - int(replay)


def _stats(values: Iterable[float | int | None]) -> dict[str, Any]:
    clean = sorted(float(v) for v in values if v is not None and math.isfinite(float(v)))
    if not clean:
        return {"count": 0, "min": None, "p50": None, "p95": None, "max": None}
    n = len(clean)
    p50 = clean[n // 2] if n % 2 else (clean[n // 2 - 1] + clean[n // 2]) / 2.0
    idx95 = min(n - 1, max(0, math.ceil(0.95 * n) - 1))
    return {
        "count": n,
        "min": _round(clean[0], 8),
        "p50": _round(p50, 8),
        "p95": _round(clean[idx95], 8),
        "max": _round(clean[-1], 8),
    }


def _values_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if set(a) != set(b):
        return False
    for key in a:
        va, vb = a[key], b[key]
        if isinstance(va, float) and isinstance(vb, float):
            if math.isnan(va) and math.isnan(vb):
                continue
            if va != vb:
                return False
        else:
            if va != vb:
                return False
    return True


def _state_at(samples: tuple[ConditionSample, ...] | list[ConditionSample], ts: int):
    if not samples:
        return None, None, None
    ordered = samples
    prev = None
    nxt = None
    for s in ordered:
        if int(s.timestamp_ms) <= ts:
            prev = s
        elif nxt is None:
            nxt = s
    state = prev
    if prev is not None and nxt is not None:
        past = ts - int(prev.timestamp_ms)
        future = int(nxt.timestamp_ms) - ts
        if past <= future:
            nearest_delta = -past
            nearest_dist = past
        else:
            nearest_delta = future
            nearest_dist = future
    elif prev is not None:
        nearest_dist = ts - int(prev.timestamp_ms)
        nearest_delta = -nearest_dist
    elif nxt is not None:
        nearest_dist = int(nxt.timestamp_ms) - ts
        nearest_delta = nearest_dist
    else:
        nearest_dist = None
        nearest_delta = None
    return state, nearest_dist, nearest_delta


def _condition_payload(sample: ConditionSample | None, ts: int, dist: int | None, delta: int | None) -> dict[str, Any] | None:
    if sample is None:
        return None
    return {
        "timestamp_ms": int(sample.timestamp_ms),
        "values": dict(sample.values),
        "required_met": dict(sample.required_met),
        "optional_met": dict(sample.optional_met),
        "full_condition": bool(sample.full_condition),
        "discontinuity": bool(sample.discontinuity),
        "position_open": sample.position_open,
        "nearest_change_distance_ms": dist,
        "nearest_change_delta_ms": delta,
    }


def _state_equal(paper_sample: ConditionSample | None, replay_sample: ConditionSample | None) -> bool | None:
    if paper_sample is None or replay_sample is None:
        return None
    return (
        bool(paper_sample.full_condition) == bool(replay_sample.full_condition)
        and dict(paper_sample.required_met) == dict(replay_sample.required_met)
        and dict(paper_sample.optional_met) == dict(replay_sample.optional_met)
        and _values_equal(dict(paper_sample.values), dict(replay_sample.values))
    )


def _true_intervals(samples: tuple[ConditionSample, ...] | list[ConditionSample], start: int, end: int) -> list[tuple[int, int]]:
    if not samples or end <= start:
        return []
    ordered = samples
    boundaries = {int(start), int(end)}
    for s in ordered:
        t = int(s.timestamp_ms)
        if start < t < end:
            boundaries.add(t)
    bounds = sorted(boundaries)
    intervals: list[tuple[int, int]] = []
    idx = -1
    n = len(ordered)
    for a, b in zip(bounds, bounds[1:]):
        if b <= a:
            continue
        while idx + 1 < n and int(ordered[idx + 1].timestamp_ms) <= a:
            idx += 1
        state = ordered[idx] if idx >= 0 and int(ordered[idx].timestamp_ms) <= a else None
        if state is not None and bool(state.full_condition):
            if intervals and intervals[-1][1] == a:
                intervals[-1] = (intervals[-1][0], b)
            else:
                intervals.append((a, b))
    return intervals


def _interval_ms(intervals: list[tuple[int, int]]) -> int:
    return sum(b - a for a, b in intervals)


def _intersection_ms(a: list[tuple[int, int]], b: list[tuple[int, int]]) -> int:
    total = 0
    i = j = 0
    while i < len(a) and j < len(b):
        lo = max(a[i][0], b[j][0])
        hi = min(a[i][1], b[j][1])
        if hi > lo:
            total += hi - lo
        if a[i][1] <= b[j][1]:
            i += 1
        else:
            j += 1
    return total


def _in_intervals(ts: int, intervals: list[tuple[int, int]]) -> bool:
    return any(a <= ts < b for a, b in intervals)


def _session_bounds(session: SessionData) -> tuple[int, int]:
    stamps: list[int] = []
    stamps.extend(int(d.timestamp_ms) for d in session.decisions)
    stamps.extend(int(s.timestamp_ms) for s in session.conditions)
    stamps.extend(int(t.entry_intended_time_ms) for t in session.trades)
    start = int(session.start_ms) if session.start_ms is not None else (min(stamps) if stamps else 0)
    end = int(session.end_ms) if session.end_ms is not None else (max(stamps) + 1 if stamps else start + 1)
    if end <= start:
        end = start + 1
    return start, end


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _match_by_time(
    paper: list[tuple[int, str]] | list[Decision],
    replay: list[tuple[int, str]] | list[Decision],
    tolerance_ms: int,
) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """Deterministic non-crossing nearest-in-time matching keyed by side.

    Within a side, pairs must preserve chronological order. Dynamic programming
    maximizes the number of matched pairs within tolerance and, among those,
    minimizes the summed absolute time delta (ties prefer earlier paper then
    earlier replay indices). Avoids a greedy nearest pair crossing neighbours.
    """
    def _key(item, idx):
        ts, side = item if isinstance(item, tuple) else (int(item.timestamp_ms), item.side)
        return int(ts), str(side), idx

    p_items = [_key(p, i) for i, p in enumerate(paper)]
    r_items = [_key(r, j) for j, r in enumerate(replay)]
    sides = sorted({x[1] for x in p_items} | {x[1] for x in r_items})
    matched: list[tuple[int, int]] = []
    used_p: set[int] = set()
    used_r: set[int] = set()
    for side in sides:
        ps = sorted([x for x in p_items if x[1] == side], key=lambda x: (x[0], x[2]))
        rs = sorted([x for x in r_items if x[1] == side], key=lambda x: (x[0], x[2]))
        n, m = len(ps), len(rs)
        if not n or not m:
            continue
        INF = (10**18, 10**18)
        # dp[i][j] = best (matched_count, -total_delta) on ps[:i], rs[:j]
        dp = [[(0, 0)] * (m + 1) for _ in range(n + 1)]
        for i in range(n + 1):
            for j in range(m + 1):
                best = (0, 0)
                if i > 0:
                    best = max(best, dp[i - 1][j])
                if j > 0:
                    best = max(best, dp[i][j - 1])
                if i > 0 and j > 0:
                    pts, _, pi = ps[i - 1]
                    rts, _, rj = rs[j - 1]
                    delta = abs(pts - rts)
                    if delta <= tolerance_ms:
                        prev = dp[i - 1][j - 1]
                        cand = (prev[0] + 1, prev[1] - delta)
                        if cand > best:
                            best = cand
                dp[i][j] = best
        i, j = n, m
        pairs: list[tuple[int, int]] = []
        while i > 0 and j > 0:
            pts, _, pi = ps[i - 1]
            rts, _, rj = rs[j - 1]
            delta = abs(pts - rts)
            if (delta <= tolerance_ms
                    and dp[i][j] == (dp[i - 1][j - 1][0] + 1, dp[i - 1][j - 1][1] - delta)):
                pairs.append((pi, rj))
                used_p.add(pi)
                used_r.add(rj)
                i -= 1
                j -= 1
            elif dp[i][j] == dp[i - 1][j]:
                i -= 1
            else:
                j -= 1
        matched.extend(pairs)
    matched.sort()
    paper_only = [i for i in range(len(paper)) if i not in used_p]
    replay_only = [j for j in range(len(replay)) if j not in used_r]
    return matched, paper_only, replay_only


def _group_trades(trades: tuple[TradeLeg, ...]) -> list[tuple[tuple[int, str], list[TradeLeg]]]:
    groups: dict[tuple[int, str], list[TradeLeg]] = {}
    for leg in trades:
        key = (int(leg.entry_intended_time_ms), str(leg.side))
        groups.setdefault(key, []).append(leg)
    result = []
    for key in sorted(groups):
        legs = sorted(groups[key], key=lambda l: (int(l.exit_time_ms or 0), str(l.exit_reason or "")))
        result.append((key, legs))
    return result


def _reason_list(legs: list[TradeLeg]) -> list[str]:
    return [str(l.exit_reason) for l in legs if l.exit_reason is not None]


def _trade_diff(key_p: tuple[int, str], p_legs: list[TradeLeg], key_r: tuple[int, str], r_legs: list[TradeLeg]) -> dict[str, Any]:
    p0, r0 = p_legs[0], r_legs[0]
    p_exits = [(int(l.exit_time_ms) if l.exit_time_ms is not None else None,
                _bps(l.exit_price, r_legs[min(i, len(r_legs) - 1)].exit_price) if i < len(r_legs) else None)
               for i, l in enumerate(p_legs)]
    # Per-leg exit deltas aligned by order when counts match; otherwise by reason index.
    exit_leg_deltas = []
    exit_time_deltas = []
    if len(p_legs) == len(r_legs):
        for pl, rl in zip(p_legs, r_legs):
            exit_leg_deltas.append(_bps(pl.exit_price, rl.exit_price))
            exit_time_deltas.append(_ms_delta(pl.exit_time_ms, rl.exit_time_ms))
    else:
        for pl in p_legs:
            match_r = next((rl for rl in r_legs if rl.exit_reason == pl.exit_reason), None)
            if match_r is not None:
                exit_leg_deltas.append(_bps(pl.exit_price, match_r.exit_price))
                exit_time_deltas.append(_ms_delta(pl.exit_time_ms, match_r.exit_time_ms))
    exit_price_delta = (
        round(sum(v for v in exit_leg_deltas if v is not None) / len([v for v in exit_leg_deltas if v is not None]), 4)
        if any(v is not None for v in exit_leg_deltas) else None
    )
    p_pnl = round(sum(float(l.pnl_net or 0.0) for l in p_legs), 8)
    r_pnl = round(sum(float(l.pnl_net or 0.0) for l in r_legs), 8)
    p_reasons = _reason_list(p_legs)
    r_reasons = _reason_list(r_legs)
    return {
        "direction": str(p0.side),
        "paper_decision_time_ms": int(key_p[0]),
        "replay_decision_time_ms": int(key_r[0]),
        "decision_time_delta_ms": _ms_delta(key_p[0], key_r[0]),
        "submit_time_delta_ms": _ms_delta(p0.entry_submit_time_ms, r0.entry_submit_time_ms),
        "fill_time_delta_ms": _ms_delta(p0.entry_fill_time_ms, r0.entry_fill_time_ms),
        "decision_price_delta_bps": _bps(p0.decision_price, r0.decision_price),
        "submit_price_delta_bps": _bps(p0.entry_submit_price, r0.entry_submit_price),
        "fill_price_delta_bps": _bps(p0.entry_price, r0.entry_price),
        "exit_price_delta_bps": exit_price_delta,
        "exit_leg_price_deltas_bps": exit_leg_deltas,
        "exit_time_delta_ms": next((v for v in exit_time_deltas if v is not None), None),
        "exit_time_deltas_ms": exit_time_deltas,
        "paper_exit_reasons": p_reasons,
        "replay_exit_reasons": r_reasons,
        "exit_reason_match": p_reasons == r_reasons,
        "paper_pnl_net_usdt": p_pnl,
        "replay_pnl_net_usdt": r_pnl,
        "pnl_net_delta_usdt": round(p_pnl - r_pnl, 8),
        "paper_legs": len(p_legs),
        "replay_legs": len(r_legs),
    }


# ---------------------------------------------------------------------------
# Main comparison
# ---------------------------------------------------------------------------

def compare_sessions(
    paper: SessionData,
    replay: SessionData,
    *,
    decision_tolerance_ms: int = 1000,
    trade_tolerance_ms: int = 1000,
) -> dict[str, Any]:
    """Compare one paper session against a fresh Replay of the same span."""
    p_dec = list(paper.decisions)
    r_dec = list(replay.decisions)
    d_matched, d_p_only, d_r_only = _match_by_time(p_dec, r_dec, decision_tolerance_ms)
    p_to_r = {i: j for i, j in d_matched}

    p_cond = sorted(paper.conditions, key=lambda s: int(s.timestamp_ms))
    r_cond = sorted(replay.conditions, key=lambda s: int(s.timestamp_ms))

    # -- Signals: decisions + condition state at each decision instant -------
    paper_decision_rows = []
    condition_state_agree = 0
    condition_state_total = 0
    for i, d in enumerate(p_dec):
        r_state, dist, delta = _state_at(r_cond, int(d.timestamp_ms))
        p_state, _, _ = _state_at(p_cond, int(d.timestamp_ms)) if p_cond else (None, None, None)
        r_payload = _condition_payload(r_state, int(d.timestamp_ms), dist, delta)
        p_payload = _condition_payload(p_state, int(d.timestamp_ms), None, None) if p_state is not None else None
        expected = bool(p_state.full_condition) if p_state is not None else True
        if r_state is not None:
            condition_state_total += 1
            if bool(r_state.full_condition) == expected:
                condition_state_agree += 1
        j = p_to_r.get(i)
        row = {
            "decision_time_ms": int(d.timestamp_ms),
            "side": str(d.side),
            "status": str(d.status),
            "decision_price": d.decision_price,
            "processing_delay_ms": d.processing_delay_ms,
            "matched_replay_time_ms": int(r_dec[j].timestamp_ms) if j is not None else None,
            "timing_delta_ms": _ms_delta(int(d.timestamp_ms), int(r_dec[j].timestamp_ms)) if j is not None else None,
            "replay_condition": r_payload,
            "paper_condition": p_payload,
            "condition_state_equal": _state_equal(p_state, r_state) if p_cond else None,
        }
        paper_decision_rows.append(row)

    replay_decision_rows = []
    matched_p_decisions = {j: i for i, j in d_matched}
    for j, d in enumerate(r_dec):
        p_state, p_dist, p_delta = _state_at(p_cond, int(d.timestamp_ms)) if p_cond else (None, None, None)
        r_state, r_dist, r_delta = _state_at(r_cond, int(d.timestamp_ms))
        row = {
            "decision_time_ms": int(d.timestamp_ms),
            "side": str(d.side),
            "status": str(d.status),
            "decision_price": d.decision_price,
            "processing_delay_ms": d.processing_delay_ms,
            "matched_paper_time_ms": int(p_dec[matched_p_decisions[j]].timestamp_ms) if j in matched_p_decisions else None,
            "timing_delta_ms": _ms_delta(int(p_dec[matched_p_decisions[j]].timestamp_ms), int(d.timestamp_ms)) if j in matched_p_decisions else None,
            "paper_state": _condition_payload(p_state, int(d.timestamp_ms), p_dist, p_delta),
            "paper_condition": _condition_payload(p_state, int(d.timestamp_ms), p_dist, p_delta),
            "replay_condition": _condition_payload(r_state, int(d.timestamp_ms), r_dist, r_delta),
            "condition_state_equal": _state_equal(p_state, r_state) if p_cond else None,
        }
        replay_decision_rows.append(row)

    # Decision agreement metrics.
    union_dec = len(p_dec) + len(r_dec) - len(d_matched)
    decision_agreement = round(len(d_matched) / union_dec * 100.0, 4) if union_dec else 100.0
    paper_cov = round(len(d_matched) / len(p_dec) * 100.0, 4) if p_dec else 100.0
    replay_cov = round(len(d_matched) / len(r_dec) * 100.0, 4) if r_dec else 100.0
    cond_state_pct = (
        round(condition_state_agree / condition_state_total * 100.0, 4)
        if condition_state_total else None
    )

    # -- Independent signal/condition interval agreement ---------------------
    p_start, p_end = _session_bounds(paper)
    r_start, r_end = _session_bounds(replay)
    p_intervals = _true_intervals(p_cond, p_start, p_end) if p_cond else None
    r_intervals = _true_intervals(r_cond, r_start, r_end) if r_cond else None
    interval_agreement = None
    condition_window = None
    if p_intervals is not None and r_intervals is not None:
        start = max(p_start, r_start)
        end = min(p_end, r_end)
        if end > start:
            # Recompute clipped to common comparison window.
            p_intervals_common = _true_intervals(p_cond, start, end)
            r_intervals_common = _true_intervals(r_cond, start, end)
            overlap = _intersection_ms(p_intervals_common, r_intervals_common)
            union = _interval_ms(p_intervals_common) + _interval_ms(r_intervals_common) - overlap
            interval_agreement = round(overlap / union * 100.0, 4) if union else 100.0
            condition_window = [int(start), int(end)]
            p_intervals_out = p_intervals_common
            r_intervals_out = r_intervals_common
        else:
            interval_agreement = 100.0
            p_intervals_out, r_intervals_out = [], []
    else:
        p_intervals_out = p_intervals or []
        r_intervals_out = r_intervals or []

    replay_true_intervals_without_paper_obs = []
    if r_intervals_out:
        paper_obs = [int(d.timestamp_ms) for d in p_dec] + [
            int(e.timestamp_ms) for e in paper.evaluations
        ]
        for a, b in r_intervals_out:
            if not any(a <= t < b for t in paper_obs):
                replay_true_intervals_without_paper_obs.append([int(a), int(b)])

    signals_section = {
        "decision_agreement_pct": decision_agreement,
        "paper_decision_coverage_pct": paper_cov,
        "replay_decision_coverage_pct": replay_cov,
        "matched": len(d_matched),
        "paper_only": len(d_p_only),
        "replay_only": len(d_r_only),
        "condition_state_at_paper_decisions_pct": cond_state_pct,
        "condition_interval_agreement_pct": interval_agreement,
        "condition_interval_window_ms": condition_window,
        "paper_condition_trace_available": bool(p_cond),
        "replay_condition_trace_available": bool(r_cond),
        "paper_true_intervals": [[int(a), int(b)] for a, b in p_intervals_out],
        "replay_true_intervals": [[int(a), int(b)] for a, b in r_intervals_out],
        "replay_true_intervals_without_paper_observation": replay_true_intervals_without_paper_obs,
        "paper_decisions": paper_decision_rows,
        "replay_decisions": replay_decision_rows,
        "paper_only_decisions": [paper_decision_rows[i] for i in d_p_only],
        "replay_only_decisions": [replay_decision_rows[j] for j in d_r_only],
    }

    # -- Trades: entry-group matching + fill diffs ---------------------------
    p_groups = _group_trades(paper.trades)
    r_groups = _group_trades(replay.trades)
    t_matched, t_p_only, t_r_only = _match_by_time(
        [k for k, _ in p_groups], [k for k, _ in r_groups], trade_tolerance_ms,
    )
    fill_diffs = [
        _trade_diff(p_groups[i][0], p_groups[i][1], r_groups[j][0], r_groups[j][1])
        for i, j in t_matched
    ]
    union_entries = len(p_groups) + len(r_groups) - len(t_matched)
    entry_agreement = round(len(t_matched) / union_entries * 100.0, 4) if union_entries else 100.0
    exit_reason_matches = sum(1 for d in fill_diffs if d["exit_reason_match"])
    distribution = {
        "decision_time_delta_ms": _stats(d["decision_time_delta_ms"] for d in fill_diffs),
        "submit_time_delta_ms": _stats(d["submit_time_delta_ms"] for d in fill_diffs),
        "fill_time_delta_ms": _stats(d["fill_time_delta_ms"] for d in fill_diffs),
        "decision_price_delta_bps": _stats(d["decision_price_delta_bps"] for d in fill_diffs),
        "submit_price_delta_bps": _stats(d["submit_price_delta_bps"] for d in fill_diffs),
        "fill_price_delta_bps": _stats(d["fill_price_delta_bps"] for d in fill_diffs),
        "exit_price_delta_bps": _stats(d["exit_price_delta_bps"] for d in fill_diffs),
        "exit_time_delta_ms": _stats(d["exit_time_delta_ms"] for d in fill_diffs),
        "pnl_net_delta_usdt": _stats(d["pnl_net_delta_usdt"] for d in fill_diffs),
        "paper_fill_latency_ms": _stats(
            (p_groups[i][1][0].entry_fill_time_ms - p_groups[i][1][0].entry_intended_time_ms)
            if p_groups[i][1][0].entry_fill_time_ms is not None else None
            for i, _ in t_matched
        ),
        "replay_fill_latency_ms": _stats(
            (r_groups[j][1][0].entry_fill_time_ms - r_groups[j][1][0].entry_intended_time_ms)
            if r_groups[j][1][0].entry_fill_time_ms is not None else None
            for _, j in t_matched
        ),
    }

    def _entry_summary(key, legs):
        return {
            "decision_time_ms": int(key[0]),
            "side": str(key[1]),
            "exit_reasons": _reason_list(legs),
            "pnl_net_usdt": round(sum(float(l.pnl_net or 0.0) for l in legs), 8),
            "entry_price": legs[0].entry_price,
            "legs": len(legs),
        }

    trades_section = {
        "entry_agreement_pct": entry_agreement,
        "matched": len(t_matched),
        "paper_only": len(t_p_only),
        "replay_only": len(t_r_only),
        "exit_reason_matches": exit_reason_matches,
        "exit_reason_match_pct": (
            round(exit_reason_matches / len(fill_diffs) * 100.0, 4) if fill_diffs else None
        ),
        "fill_differences": fill_diffs,
        "distribution": distribution,
        "paper_only_entries": [_entry_summary(p_groups[i][0], p_groups[i][1]) for i in t_p_only],
        "replay_only_entries": [_entry_summary(r_groups[j][0], r_groups[j][1]) for j in t_r_only],
    }

    # -- Unexplained differences (surface every non-zero divergence) --------
    unexplained: list[dict[str, Any]] = []
    for i in d_p_only:
        row = paper_decision_rows[i]
        unexplained.append({
            "kind": "decision_missing_in_replay",
            "decision_time_ms": row["decision_time_ms"],
            "side": row["side"],
            "status": row["status"],
            "replay_condition": row["replay_condition"],
        })
    for j in d_r_only:
        row = replay_decision_rows[j]
        unexplained.append({
            "kind": "decision_extra_in_replay",
            "decision_time_ms": row["decision_time_ms"],
            "side": row["side"],
            "status": row["status"],
            "paper_state": row["paper_state"],
        })
    for i, j in d_matched:
        p_row, r_row = paper_decision_rows[i], replay_decision_rows[j]
        if p_row["timing_delta_ms"] not in (None, 0):
            unexplained.append({
                "kind": "decision_timing_diff",
                "decision_time_ms": p_row["decision_time_ms"],
                "timing_delta_ms": p_row["timing_delta_ms"],
            })
        if p_cond and p_row.get("condition_state_equal") is False:
            unexplained.append({
                "kind": "decision_condition_state_diff",
                "decision_time_ms": p_row["decision_time_ms"],
                "paper_condition": p_row["paper_condition"],
                "replay_condition": p_row["replay_condition"],
            })
    for i in t_p_only:
        unexplained.append({
            "kind": "trade_missing_in_replay",
            "decision_time_ms": int(p_groups[i][0][0]),
            "side": str(p_groups[i][0][1]),
        })
    for j in t_r_only:
        unexplained.append({
            "kind": "trade_extra_in_replay",
            "decision_time_ms": int(r_groups[j][0][0]),
            "side": str(r_groups[j][0][1]),
        })
    for diff in fill_diffs:
        ts = diff["paper_decision_time_ms"]
        if diff["decision_time_delta_ms"] not in (0, None):
            unexplained.append({"kind": "decision_timing_diff", "decision_time_ms": ts, "delta_ms": diff["decision_time_delta_ms"]})
        if diff["submit_time_delta_ms"] not in (0, None):
            unexplained.append({"kind": "submit_timing_diff", "decision_time_ms": ts, "delta_ms": diff["submit_time_delta_ms"]})
        if diff["fill_time_delta_ms"] not in (0, None):
            unexplained.append({"kind": "fill_timing_diff", "decision_time_ms": ts, "delta_ms": diff["fill_time_delta_ms"]})
        if diff["submit_price_delta_bps"] not in (0.0, None):
            unexplained.append({"kind": "submit_price_diff", "decision_time_ms": ts, "delta_bps": diff["submit_price_delta_bps"]})
        if diff["fill_price_delta_bps"] not in (0.0, None):
            unexplained.append({"kind": "fill_price_diff", "decision_time_ms": ts, "delta_bps": diff["fill_price_delta_bps"]})
        if diff["exit_time_delta_ms"] not in (0, None):
            unexplained.append({"kind": "exit_timing_diff", "decision_time_ms": ts, "delta_ms": diff["exit_time_delta_ms"]})
        if diff["exit_price_delta_bps"] not in (0.0, None):
            unexplained.append({"kind": "exit_price_diff", "decision_time_ms": ts, "delta_bps": diff["exit_price_delta_bps"]})
        if not diff["exit_reason_match"]:
            unexplained.append({
                "kind": "exit_reason_diff",
                "decision_time_ms": ts,
                "paper_exit_reasons": diff["paper_exit_reasons"],
                "replay_exit_reasons": diff["replay_exit_reasons"],
            })
        if diff["pnl_net_delta_usdt"] not in (0.0, None):
            unexplained.append({"kind": "pnl_diff", "decision_time_ms": ts, "delta_usdt": diff["pnl_net_delta_usdt"]})

    return {
        "schema_version": "1.0",
        "config": {
            "decision_tolerance_ms": int(decision_tolerance_ms),
            "trade_tolerance_ms": int(trade_tolerance_ms),
        },
        "paper": {
            "name": paper.name,
            "start_ms": paper.start_ms,
            "end_ms": paper.end_ms,
            "decisions": len(p_dec),
            "trades": len(paper.trades),
            "condition_samples": len(paper.conditions),
            "evaluations": len(paper.evaluations),
            "meta": dict(paper.meta),
        },
        "replay": {
            "name": replay.name,
            "start_ms": replay.start_ms,
            "end_ms": replay.end_ms,
            "decisions": len(r_dec),
            "trades": len(replay.trades),
            "condition_samples": len(replay.conditions),
            "evaluations": len(replay.evaluations),
            "meta": dict(replay.meta),
        },
        "signals": signals_section,
        "trades": trades_section,
        "unexplained_differences": unexplained,
    }


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------

def render_markdown(result: dict[str, Any]) -> str:
    """Short deterministic Markdown table report."""
    sig = result.get("signals", {})
    tr = result.get("trades", {})
    lines = [
        "# Paper vs Replay comparison",
        "",
        f"- schema: `{result.get('schema_version')}`",
        f"- paper: `{result.get('paper', {}).get('name')}` "
        f"decisions={result.get('paper', {}).get('decisions')} trades={result.get('paper', {}).get('trades')}",
        f"- replay: `{result.get('replay', {}).get('name')}` "
        f"decisions={result.get('replay', {}).get('decisions')} trades={result.get('replay', {}).get('trades')}",
        "",
        "## Signals",
        "",
        "| metric | value |",
        "|---|---|",
        f"| decision agreement % | {sig.get('decision_agreement_pct')} |",
        f"| paper decision coverage % | {sig.get('paper_decision_coverage_pct')} |",
        f"| replay decision coverage % | {sig.get('replay_decision_coverage_pct')} |",
        f"| matched / paper-only / replay-only | {sig.get('matched')} / {sig.get('paper_only')} / {sig.get('replay_only')} |",
        f"| condition state at paper decisions % | {sig.get('condition_state_at_paper_decisions_pct')} |",
        f"| condition interval agreement % | {sig.get('condition_interval_agreement_pct')} |",
        "",
        "## Trades",
        "",
        "| metric | value |",
        "|---|---|",
        f"| entry agreement % | {tr.get('entry_agreement_pct')} |",
        f"| matched / paper-only / replay-only | {tr.get('matched')} / {tr.get('paper_only')} / {tr.get('replay_only')} |",
        f"| exit reason match % | {tr.get('exit_reason_match_pct')} |",
        "",
        "### Fill difference distribution (paper - replay)",
        "",
        "| metric | n | min | p50 | p95 | max |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, stats in (tr.get("distribution") or {}).items():
        lines.append(
            f"| {name} | {stats.get('count')} | {stats.get('min')} | {stats.get('p50')} | "
            f"{stats.get('p95')} | {stats.get('max')} |"
        )
    unexplained = result.get("unexplained_differences", [])
    lines.extend([
        "",
        f"## Unexplained differences ({len(unexplained)})",
        "",
    ])
    if not unexplained:
        lines.append("None.")
    else:
        counts: dict[str, int] = {}
        for item in unexplained:
            kind = str(item.get("kind"))
            counts[kind] = counts.get(kind, 0) + 1
        lines.append("| kind | count |")
        lines.append("|---|---:|")
        for kind in sorted(counts):
            lines.append(f"| {kind} | {counts[kind]} |")
    lines.append("")
    return "\n".join(lines)
