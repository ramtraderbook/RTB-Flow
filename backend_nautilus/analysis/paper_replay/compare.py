"""Pure, deterministic paper-vs-Replay comparison (S9 / T7a + extension)."""
from __future__ import annotations

import math
from typing import Any, Iterable

from .models import ConditionSample, Decision, EvalPoint, SessionData, TradeLeg

_DEFAULT_WARMUP_MS = 300_000  # 5-minute indicator windows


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
        "processing_time_ms": sample.processing_time_ms,
        "cooldown_remaining_ms": sample.cooldown_remaining_ms,
        "position_side": sample.position_side,
        "position_quantity": sample.position_quantity,
        "held_keys": list(sample.held_keys),
        "skipped_snapshots": sample.skipped_snapshots,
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
    """Deterministic non-crossing nearest-in-time matching keyed by side."""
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
        dp = [[(0, 0)] * (m + 1) for _ in range(n + 1)]
        for i in range(n + 1):
            for j in range(m + 1):
                best = (0, 0)
                if i > 0:
                    best = max(best, dp[i - 1][j])
                if j > 0:
                    best = max(best, dp[i][j - 1])
                if i > 0 and j > 0:
                    pts, _, _pi = ps[i - 1]
                    rts, _, _rj = rs[j - 1]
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


def _align_legs(p_legs: list[TradeLeg], r_legs: list[TradeLeg]) -> list[tuple[TradeLeg, TradeLeg]]:
    if len(p_legs) == len(r_legs):
        return list(zip(p_legs, r_legs))
    pairs = []
    used_r: set[int] = set()
    for pl in p_legs:
        idx = next((i for i, rl in enumerate(r_legs) if i not in used_r and rl.exit_reason == pl.exit_reason), None)
        if idx is not None:
            used_r.add(idx)
            pairs.append((pl, r_legs[idx]))
    return pairs


def _trade_diff(key_p: tuple[int, str], p_legs: list[TradeLeg], key_r: tuple[int, str], r_legs: list[TradeLeg]) -> dict[str, Any]:
    p0, r0 = p_legs[0], r_legs[0]
    exit_leg_deltas = []
    exit_time_deltas = []
    exit_leg_differences = []
    for pl, rl in _align_legs(p_legs, r_legs):
        price_delta = _bps(pl.exit_price, rl.exit_price)
        time_delta = _ms_delta(pl.exit_time_ms, rl.exit_time_ms)
        reason_match = (pl.exit_reason == rl.exit_reason)
        exit_leg_deltas.append(price_delta)
        exit_time_deltas.append(time_delta)
        exit_leg_differences.append({
            "exit_reason": pl.exit_reason,
            "replay_exit_reason": rl.exit_reason,
            "reason_match": reason_match,
            "paper_exit_time_ms": pl.exit_time_ms,
            "replay_exit_time_ms": rl.exit_time_ms,
            "exit_time_delta_ms": time_delta,
            "paper_exit_price": pl.exit_price,
            "replay_exit_price": rl.exit_price,
            "exit_price_delta_bps": price_delta,
        })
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
        "exit_leg_differences": exit_leg_differences,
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
# Condition interval / warmup / view helpers
# ---------------------------------------------------------------------------

def _interval_metrics(p_cond, r_cond, start: int, end: int) -> dict[str, Any] | None:
    if end <= start or not p_cond or not r_cond:
        return None
    p_iv = _true_intervals(p_cond, start, end)
    r_iv = _true_intervals(r_cond, start, end)
    p_ms = _interval_ms(p_iv)
    r_ms = _interval_ms(r_iv)
    overlap = _intersection_ms(p_iv, r_iv)
    union = p_ms + r_ms - overlap
    duration = end - start
    both_false = max(0, duration - p_ms - r_ms + overlap)
    return {
        "p_intervals": p_iv,
        "r_intervals": r_iv,
        "overlap_ms": overlap,
        "union_ms": union,
        "true_agreement_pct": round(overlap / union * 100.0, 4) if union else 100.0,
        "state_time_agreement_pct": (
            round((overlap + both_false) / duration * 100.0, 4) if duration else None
        ),
    }


def _match_edges(paper_intervals, replay_intervals, tolerance_ms: int) -> dict[str, Any]:
    p_starts = [a for a, _ in paper_intervals]
    p_ends = [b for _, b in paper_intervals]
    r_starts = [a for a, _ in replay_intervals]
    r_ends = [b for _, b in replay_intervals]

    def _one(p_times, r_times):
        matched, p_only, r_only = _match_by_time(
            [(int(t), "edge") for t in p_times],
            [(int(t), "edge") for t in r_times],
            int(tolerance_ms),
        )
        deltas = [int(p_times[i]) - int(r_times[j]) for i, j in matched]
        return {
            **_stats(deltas),
            "matched": len(matched),
            "paper_only": len(p_only),
            "replay_only": len(r_only),
            "deltas_ms": deltas,
        }

    starts = _one(p_starts, r_starts)
    ends = _one(p_ends, r_ends)
    all_deltas = starts["deltas_ms"] + ends["deltas_ms"]
    return {
        "tolerance_ms": int(tolerance_ms),
        "starts": starts,
        "ends": ends,
        "all": _stats(all_deltas),
    }


def _normalize_view(view: Any) -> dict[str, Any] | None:
    if not isinstance(view, dict) or not view:
        return None
    levels = view.get("levels_per_side", view.get("levels"))
    return {
        "levels_per_side": int(levels) if isinstance(levels, (int, float)) and not isinstance(levels, bool) else levels,
        "selection": view.get("selection"),
        "default_levels": view.get("default_levels"),
    }


def _views_section(paper: SessionData, replay: SessionData) -> dict[str, Any]:
    p_view = _normalize_view(paper.meta.get("book_view"))
    r_view = _normalize_view(replay.meta.get("book_view"))
    warnings: list[str] = []
    same = None
    if p_view is not None and r_view is not None:
        same = (
            p_view.get("levels_per_side") == r_view.get("levels_per_side")
            and p_view.get("selection") == r_view.get("selection")
        )
        if not same:
            warnings.append(
                "book view differs: paper levels_per_side="
                f"{p_view.get('levels_per_side')} selection={p_view.get('selection')} vs "
                f"replay levels_per_side={r_view.get('levels_per_side')} "
                f"selection={r_view.get('selection')}"
            )
    elif p_view is not None or r_view is not None:
        missing = "replay" if p_view is not None else "paper"
        warnings.append(f"book view not recorded on {missing} side")
    p_details = paper.meta.get("book_view_details")
    r_details = replay.meta.get("book_view_details")
    if isinstance(p_details, dict) and p_details.get("may_differ_from_replay"):
        sources = ", ".join(str(x) for x in (p_details.get("difference_sources") or []))
        warnings.append(
            "paper live book view may differ from replay"
            + (f": {sources}" if sources else "")
        )
    return {
        "paper": p_view,
        "replay": r_view,
        "paper_details": dict(p_details) if isinstance(p_details, dict) else None,
        "replay_details": dict(r_details) if isinstance(r_details, dict) else None,
        "same_view": same,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Unmatched classification + position-independent exit check
# ---------------------------------------------------------------------------

def _cooldown_ms(session: SessionData) -> int:
    meta = session.meta or {}
    if meta.get("cooldown_ms") is not None:
        try:
            return max(0, int(meta.get("cooldown_ms") or 0))
        except (TypeError, ValueError):
            return 0
    if meta.get("cooldown_seconds") is not None:
        try:
            return max(0, int(float(meta.get("cooldown_seconds")) * 1000))
        except (TypeError, ValueError):
            return 0
    return 0


def _paper_ready_ts_ms(paper: SessionData) -> int | None:
    """Latest exchange time before which live paper could not evaluate yet.

    The live bucketed 300 s warm-up has no Replay equivalent; paper also
    starts evaluating only once its first evaluation point exists.  Entries
    before this instant are left out of the match (reported separately).
    """
    meta = paper.meta or {}
    candidates: list[int] = []
    raw_ready = meta.get("paper_ready_ts_ms")
    if isinstance(raw_ready, (int, float)) and not isinstance(raw_ready, bool):
        if raw_ready > 0:
            candidates.append(int(raw_ready))
    raw_warmup = meta.get("bucketed_warmup_completed_ts_ms")
    if isinstance(raw_warmup, (int, float)) and not isinstance(raw_warmup, bool):
        if raw_warmup > 0:
            candidates.append(int(raw_warmup))
    warmup = meta.get("bucketed_warmup")
    if isinstance(warmup, dict):
        v = warmup.get("completed_ts_ms")
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            candidates.append(int(v))
    eval_ts = [
        int(e.timestamp_ms) for e in (paper.evaluations or ())
        if getattr(e, "timestamp_ms", None) is not None and int(e.timestamp_ms) > 0
    ]
    if eval_ts:
        candidates.append(min(eval_ts))
    return max(candidates) if candidates else None


def _group_spans(groups: list[tuple[tuple[int, str], list[TradeLeg]]]) -> dict[tuple[int, str], dict[str, Any]]:
    spans = {}
    for key, legs in groups:
        starts = [
            int(l.entry_fill_time_ms if l.entry_fill_time_ms is not None else l.entry_intended_time_ms)
            for l in legs
        ]
        start = min(starts) if starts else int(key[0])
        exits = [l.exit_time_ms for l in legs]
        if any(e is None for e in exits):
            end = None
        else:
            end = max(int(e) for e in exits)
        spans[key] = {"start": start, "end": end, "legs": legs}
    return spans


def _root_exit_events(fill_diffs: list[dict[str, Any]]) -> dict[tuple[int, str], dict[str, Any]]:
    roots: dict[tuple[int, str], dict[str, Any]] = {}
    for diff in fill_diffs:
        pkey = (int(diff["paper_decision_time_ms"]), str(diff["direction"]))
        candidates = []
        for leg in diff.get("exit_leg_differences") or []:
            changed = (
                leg.get("exit_time_delta_ms") not in (0, None)
                or not leg.get("reason_match", True)
                or leg.get("exit_price_delta_bps") not in (0.0, None)
            )
            if changed:
                latest = max(
                    int(leg.get("paper_exit_time_ms") or 0),
                    int(leg.get("replay_exit_time_ms") or 0),
                )
                candidates.append((latest, leg))
        if candidates:
            candidates.sort(key=lambda item: item[0])
            leg = candidates[-1][1]
            roots[pkey] = {
                "matched_entry_decision_ms": int(diff["paper_decision_time_ms"]),
                "direction": str(diff["direction"]),
                "exit_reason": leg.get("exit_reason") or leg.get("replay_exit_reason"),
                "paper_exit_reason": leg.get("exit_reason"),
                "replay_exit_reason": leg.get("replay_exit_reason"),
                "paper_exit_time_ms": leg.get("paper_exit_time_ms"),
                "replay_exit_time_ms": leg.get("replay_exit_time_ms"),
                "exit_time_delta_ms": leg.get("exit_time_delta_ms"),
                "paper_exit_price": leg.get("paper_exit_price"),
                "replay_exit_price": leg.get("replay_exit_price"),
                "exit_price_delta_bps": leg.get("exit_price_delta_bps"),
            }
    return roots


def _classify_unmatched(
    paper: SessionData,
    replay: SessionData,
    p_groups: list[tuple[tuple[int, str], list[TradeLeg]]],
    r_groups: list[tuple[tuple[int, str], list[TradeLeg]]],
    fill_diffs: list[dict[str, Any]],
    t_matched: list[tuple[int, int]],
    t_p_only: list[int],
    t_r_only: list[int],
    decision_tolerance_ms: int,
    trade_tolerance_ms: int,
) -> dict[str, Any]:
    p_spans = _group_spans(p_groups)
    r_spans = _group_spans(r_groups)
    p_to_r = {p_groups[i][0]: r_groups[j][0] for i, j in t_matched}
    r_to_p = {r_groups[j][0]: p_groups[i][0] for i, j in t_matched}
    roots = _root_exit_events(fill_diffs)
    cooldown_by_side = {"paper": _cooldown_ms(paper), "replay": _cooldown_ms(replay)}
    memo: dict[tuple[str, tuple[int, str]], dict[str, Any]] = {}
    stack: set[tuple[str, tuple[int, str]]] = set()

    def _killed_decision(session: SessionData, t: int, direction: str, tol: int):
        for d in session.decisions:
            if str(d.status) not in ("killed", "refused"):
                continue
            if str(d.side) not in (direction, "LONG", "SHORT"):
                continue
            if abs(int(d.timestamp_ms) - int(t)) <= max(int(tol), 1):
                return d
        return None

    def _root_for_other(other_side: str, okey: tuple[int, str]) -> dict[str, Any] | None:
        if other_side == "paper":
            matched_pair_p = okey if okey in p_to_r else None
            if matched_pair_p is not None:
                return roots.get(matched_pair_p)
        else:
            matched_pair_p = r_to_p.get(okey)
            if matched_pair_p is not None:
                return roots.get(matched_pair_p)
        return None

    def _other_state(session: SessionData, t: int):
        if not session.conditions:
            return None
        state, _dist, _delta = _state_at(sorted(session.conditions, key=lambda s: int(s.timestamp_ms)), int(t))
        return state

    def _cause_from_sub(sub: dict[str, Any], other: str, okey: tuple[int, str]) -> dict[str, Any]:
        """Follow an earlier unmatched entry to its first cause (chain)."""
        details = dict(sub.get("details") or {})
        if sub.get("classification") == "position_or_cooldown_shift":
            root_cause = details.get("root_cause")
            if root_cause is None and sub.get("named_exit") is not None:
                root_cause = {
                    "side": other,
                    "decision_time_ms": int(okey[0]),
                    "direction": str(okey[1]),
                    "classification": sub["classification"],
                    "matched_entry_decision_ms": (
                        sub["named_exit"].get("matched_entry_decision_ms")
                        if isinstance(sub.get("named_exit"), dict) else None
                    ),
                }
            if root_cause is None:
                root_cause = {
                    "side": other,
                    "decision_time_ms": int(okey[0]),
                    "direction": str(okey[1]),
                    "classification": sub["classification"],
                }
            return root_cause
        return {
            "side": other,
            "decision_time_ms": int(okey[0]),
            "direction": str(okey[1]),
            "classification": sub.get("classification"),
        }

    def _consequence(sub: dict[str, Any], other: str, okey: tuple[int, str],
                     cause: str) -> dict[str, Any]:
        details: dict[str, Any] = {
            "blocked_by_entry_decision_ms": int(okey[0]),
            "blocked_by_side": other,
            "cause": cause,
            "root_cause": _cause_from_sub(sub, other, okey),
        }
        return {
            "classification": "position_or_cooldown_shift",
            "named_exit": sub.get("named_exit"),
            "details": details,
        }

    def classify(which: str, key: tuple[int, str], depth: int = 0, *, source_killed: bool = False) -> dict[str, Any]:
        if source_killed:
            return {
                "classification": "refused_or_killed_entry",
                "named_exit": None,
                "details": {"source_decision_killed": True},
            }
        memo_key = (which, key)
        if memo_key in memo:
            return memo[memo_key]
        if depth > 512 or memo_key in stack:
            return {"classification": "unexplained", "named_exit": None, "details": {"reason": "causal_cycle"}}
        stack.add(memo_key)
        try:
            t = int(key[0])
            direction = str(key[1])
            other = "replay" if which == "paper" else "paper"
            other_session = replay if other == "replay" else paper
            this_session = paper if which == "paper" else replay
            # 1) the missing side has a killed/refused decision at that instant
            killed = _killed_decision(
                other_session, t, direction,
                decision_tolerance_ms if which == "paper" else decision_tolerance_ms,
            )
            if killed is not None:
                return {
                    "classification": "refused_or_killed_entry",
                    "named_exit": None,
                    "details": {
                        "killed_decision_time_ms": int(killed.timestamp_ms),
                        "killed_side": other,
                        "killed_status": str(killed.status),
                    },
                }
            # 2) other side has an open position at t
            other_spans = r_spans if other == "replay" else p_spans
            open_candidates = [
                (span["start"], okey) for okey, span in other_spans.items()
                if span["start"] <= t and (span["end"] is None or t < span["end"])
            ]
            if open_candidates:
                open_candidates.sort(key=lambda item: (item[0], item[1]))
                _, okey = open_candidates[-1]
                root = _root_for_other(other, okey)
                if root is not None:
                    return {
                        "classification": "position_or_cooldown_shift",
                        "named_exit": root,
                        "details": {
                            "blocked_by_entry_decision_ms": int(okey[0]),
                            "blocked_by_side": other,
                            "cause": "position_open",
                        },
                    }
                other_matched = (okey in (p_to_r if other == "paper" else r_to_p))
                if not other_matched:
                    sub = classify(other, okey, depth + 1)
                    return _consequence(sub, other, okey, "position_open")
            # 3) other side is in cooldown after a closed position.  Follow the
            # whole chain of earlier entries/cooldowns on either side to the
            # first cause, not just one link.
            cooldown_ms = cooldown_by_side.get(other, 0)
            if cooldown_ms > 0:
                closed = [
                    (span["end"], okey) for okey, span in other_spans.items()
                    if span["end"] is not None and span["end"] <= t < span["end"] + cooldown_ms
                ]
                if closed:
                    closed.sort(key=lambda item: (item[0], item[1]))
                    _, okey = closed[-1]
                    root = _root_for_other(other, okey)
                    if root is not None:
                        return {
                            "classification": "position_or_cooldown_shift",
                            "named_exit": root,
                            "details": {
                                "blocked_by_entry_decision_ms": int(okey[0]),
                                "blocked_by_side": other,
                                "cause": "cooldown_after_exit",
                            },
                        }
                    other_matched = (okey in (p_to_r if other == "paper" else r_to_p))
                    if not other_matched:
                        sub = classify(other, okey, depth + 1)
                        return _consequence(sub, other, okey, "cooldown_after_exit")
            # 4) condition difference at the same exchange instant
            p_state = _other_state(paper, t)
            r_state = _other_state(replay, t)
            if p_state is not None and r_state is not None:
                if bool(p_state.full_condition) != bool(r_state.full_condition):
                    return {
                        "classification": "signal_difference",
                        "named_exit": None,
                        "details": {
                            "paper_full_condition": bool(p_state.full_condition),
                            "replay_full_condition": bool(r_state.full_condition),
                            "paper_values": dict(p_state.values),
                            "replay_values": dict(r_state.values),
                        },
                    }
            return {
                "classification": "unexplained",
                "named_exit": None,
                "details": {"reason": "no_kill_position_cooldown_or_condition_cause"},
            }
        finally:
            stack.discard(memo_key)
            if memo_key in stack:
                pass

    items: list[dict[str, Any]] = []
    for i in t_p_only:
        key, legs = p_groups[i]
        res = classify("paper", key)
        item = {
            "unmatched_side": "paper_only",
            "decision_time_ms": int(key[0]),
            "direction": str(key[1]),
            "exit_reasons": _reason_list(legs),
            "classification": res["classification"],
            "named_exit": res["named_exit"],
            "details": res["details"],
            "defect_candidate": res["classification"] == "unexplained",
        }
        items.append(item)
        memo[("paper", key)] = res
    for j in t_r_only:
        key, legs = r_groups[j]
        res = classify("replay", key)
        item = {
            "unmatched_side": "replay_only",
            "decision_time_ms": int(key[0]),
            "direction": str(key[1]),
            "exit_reasons": _reason_list(legs),
            "classification": res["classification"],
            "named_exit": res["named_exit"],
            "details": res["details"],
            "defect_candidate": res["classification"] == "unexplained",
        }
        items.append(item)
        memo[("replay", key)] = res
    items.sort(key=lambda x: (x["decision_time_ms"], x["unmatched_side"]))
    counts: dict[str, int] = {}
    for item in items:
        counts[item["classification"]] = counts.get(item["classification"], 0) + 1
    consequences = [
        {
            "unmatched_side": x["unmatched_side"],
            "decision_time_ms": x["decision_time_ms"],
            "direction": x["direction"],
            "root_cause": (x.get("details") or {}).get("root_cause"),
            "matched_entry_decision_ms": (
                x["named_exit"].get("matched_entry_decision_ms")
                if isinstance(x.get("named_exit"), dict) else None
            ),
        }
        for x in items if x["classification"] == "position_or_cooldown_shift"
    ]
    first_causes = [
        {
            "unmatched_side": x["unmatched_side"],
            "decision_time_ms": x["decision_time_ms"],
            "direction": x["direction"],
            "classification": x["classification"],
            "defect_candidate": x["defect_candidate"],
        }
        for x in items if x["classification"] != "position_or_cooldown_shift"
    ]
    return {
        "items": items,
        "counts": counts,
        "defect_candidates": [x for x in items if x["defect_candidate"]],
        "first_cause_count": len(first_causes),
        "consequence_count": len(consequences),
        "first_causes": first_causes,
        "consequences": consequences,
    }


def compare_position_independent_exits(
    paper: SessionData,
    forced_replay: SessionData,
    *,
    tolerance_ms: int = 2000,
) -> dict[str, Any]:
    """Compare only exits for paper entries replayed as given (forced Replay)."""
    p_groups = _group_trades(paper.trades)
    f_groups = _group_trades(forced_replay.trades)
    forced_meta = forced_replay.meta.get("forced_entries") or []
    forced_by_idx = {
        int(e.get("idx", e.get("index"))): e
        for e in forced_meta
        if isinstance(e, dict) and (e.get("idx", e.get("index")) is not None)
    }
    f_by_cid: dict[str, tuple[tuple[int, str], list[TradeLeg]]] = {}
    for key, legs in f_groups:
        for leg in legs:
            if leg.client_order_id:
                f_by_cid[str(leg.client_order_id)] = (key, legs)
    diffs: list[dict[str, Any]] = []
    unmatched: list[dict[str, Any]] = []
    skipped_forced: list[dict[str, Any]] = []
    open_excluded = 0
    used_f: set[tuple[int, str]] = set()

    def _find_forced(idx: int, pkey: tuple[int, str], rec: dict[str, Any] | None):
        if rec is not None:
            ok = rec.get("ok", True)
            if ok in (0, False, "0", "false"):
                return None, "forced_entry_skipped"
            cid = rec.get("cid", rec.get("client_order_id"))
            if cid and str(cid) in f_by_cid:
                return f_by_cid[str(cid)], None
            event_t = rec.get("t", rec.get("event_time_ms"))
            target_ts = int(event_t) if event_t is not None else int(pkey[0])
            side = str(rec.get("side") or pkey[1])
        else:
            target_ts = int(pkey[0])
            side = key_side = pkey[1]
        # nearest unused forced trade group by side/time
        best = None
        for fkey, legs in f_groups:
            if fkey in used_f:
                continue
            if str(fkey[1]) != str(side):
                continue
            delta = abs(int(fkey[0]) - int(target_ts))
            if best is None or delta < best[0]:
                best = (delta, fkey, legs)
        if best is not None and best[0] <= max(int(tolerance_ms), 1):
            return (best[1], best[2]), None
        if rec is None and idx < len(f_groups):
            fkey, legs = f_groups[idx]
            if fkey not in used_f and str(fkey[1]) == str(pkey[1]):
                return (fkey, legs), None
        return None, "no_matching_forced_exit"

    for idx, (pkey, p_legs) in enumerate(p_groups):
        if not any(l.exit_time_ms is not None for l in p_legs):
            open_excluded += 1
            continue
        rec = forced_by_idx.get(idx)
        found, why = _find_forced(idx, pkey, rec)
        if found is None:
            if why == "forced_entry_skipped":
                skipped_forced.append({
                    "paper_decision_time_ms": int(pkey[0]),
                    "direction": str(pkey[1]),
                    "reason": (rec or {}).get("why"),
                })
            else:
                unmatched.append({
                    "paper_decision_time_ms": int(pkey[0]),
                    "direction": str(pkey[1]),
                    "reason": why,
                })
            continue
        fkey, f_legs = found
        used_f.add(fkey)
        exit_diffs = []
        for pl, rl in _align_legs(p_legs, f_legs):
            exit_diffs.append({
                "exit_reason": pl.exit_reason,
                "replay_exit_reason": rl.exit_reason,
                "reason_match": pl.exit_reason == rl.exit_reason,
                "paper_exit_time_ms": pl.exit_time_ms,
                "replay_exit_time_ms": rl.exit_time_ms,
                "exit_time_delta_ms": _ms_delta(pl.exit_time_ms, rl.exit_time_ms),
                "paper_exit_price": pl.exit_price,
                "replay_exit_price": rl.exit_price,
                "exit_price_delta_bps": _bps(pl.exit_price, rl.exit_price),
            })
        p_reasons = _reason_list(p_legs)
        r_reasons = _reason_list(f_legs)
        time_deltas = [e["exit_time_delta_ms"] for e in exit_diffs if e["exit_time_delta_ms"] is not None]
        price_deltas = [e["exit_price_delta_bps"] for e in exit_diffs if e["exit_price_delta_bps"] is not None]
        diffs.append({
            "paper_decision_time_ms": int(pkey[0]),
            "direction": str(pkey[1]),
            "paper_exit_reasons": p_reasons,
            "replay_exit_reasons": r_reasons,
            "exit_reason_match": p_reasons == r_reasons,
            "exit_time_delta_ms": time_deltas[0] if time_deltas else None,
            "exit_time_deltas_ms": time_deltas,
            "exit_price_delta_bps": (
                round(sum(price_deltas) / len(price_deltas), 4) if price_deltas else None
            ),
            "exit_leg_differences": exit_diffs,
        })
    match_n = len(diffs)
    reason_matches = sum(1 for d in diffs if d["exit_reason_match"])
    time_vals = []
    price_vals = []
    for d in diffs:
        time_vals.extend(d["exit_time_deltas_ms"])
        for leg in d["exit_leg_differences"]:
            if leg.get("exit_price_delta_bps") is not None:
                price_vals.append(leg["exit_price_delta_bps"])
    return {
        "available": True,
        "mode": "paper_entries_as_given",
        "paper_entries": len(p_groups),
        "paper_open_excluded": open_excluded,
        "matched": match_n,
        "unmatched_paper_entries": len(unmatched),
        "unmatched": unmatched,
        "skipped_forced_entries": skipped_forced,
        "exit_reason_matches": reason_matches,
        "exit_reason_match_pct": round(reason_matches / match_n * 100.0, 4) if match_n else None,
        "exit_differences": diffs,
        "distribution": {
            "exit_time_delta_ms": _stats(time_vals),
            "exit_price_delta_bps": _stats(price_vals),
        },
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
    condition_edge_tolerance_ms: int = 1000,
    warmup_ms: int = _DEFAULT_WARMUP_MS,
    forced_replay: SessionData | None = None,
) -> dict[str, Any]:
    """Compare one paper session against a fresh Replay of the same span."""
    p_dec = list(paper.decisions)
    r_dec_all = list(replay.decisions)
    paper_ready_ms = _paper_ready_ts_ms(paper)
    if paper_ready_ms is not None:
        r_dec_excluded = [d for d in r_dec_all if int(d.timestamp_ms) < paper_ready_ms]
        r_dec = [d for d in r_dec_all if int(d.timestamp_ms) >= paper_ready_ms]
    else:
        r_dec_excluded = []
        r_dec = r_dec_all
    excluded_before_paper_ready = {
        "paper_ready_ms": paper_ready_ms,
        "replay_decisions": len(r_dec_excluded),
        "replay_entries": 0,
        "decisions": [
            {
                "decision_time_ms": int(d.timestamp_ms),
                "side": str(d.side),
                "status": str(d.status),
            }
            for d in r_dec_excluded
        ],
        "entries": [],
    }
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
            "best_bid": d.best_bid,
            "best_ask": d.best_ask,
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
            "best_bid": d.best_bid,
            "best_ask": d.best_ask,
        }
        replay_decision_rows.append(row)

    union_dec = len(p_dec) + len(r_dec) - len(d_matched)
    decision_agreement = round(len(d_matched) / union_dec * 100.0, 4) if union_dec else 100.0
    paper_cov = round(len(d_matched) / len(p_dec) * 100.0, 4) if p_dec else 100.0
    replay_cov = round(len(d_matched) / len(r_dec) * 100.0, 4) if r_dec else 100.0
    cond_state_pct = (
        round(condition_state_agree / condition_state_total * 100.0, 4)
        if condition_state_total else None
    )

    # -- Independent condition intervals / warmup / edge differences ---------
    p_start, p_end = _session_bounds(paper)
    r_start, r_end = _session_bounds(replay)
    common_start = max(p_start, r_start)
    common_end = min(p_end, r_end)
    full = _interval_metrics(p_cond, r_cond, common_start, common_end) if common_end > common_start else None
    if full is not None:
        interval_agreement = full["true_agreement_pct"]
        state_time_agreement = full["state_time_agreement_pct"]
        condition_window = [int(common_start), int(common_end)]
        p_intervals_out = full["p_intervals"]
        r_intervals_out = full["r_intervals"]
    else:
        interval_agreement = 100.0 if (p_cond and r_cond) else None
        state_time_agreement = 100.0 if (p_cond and r_cond) else None
        condition_window = None
        p_intervals_out = _true_intervals(p_cond, p_start, p_end) if p_cond else []
        r_intervals_out = _true_intervals(r_cond, r_start, r_end) if r_cond else []

    paper_trace_start = paper.meta.get("session_start_ms")
    if paper_trace_start is None:
        paper_trace_start = paper.start_ms if paper.start_ms is not None else (
            p_cond[0].timestamp_ms if p_cond else p_start
        )
    paper_trace_start = int(paper_trace_start)
    warmup_end = paper_trace_start + int(warmup_ms)
    warmup_period = [paper_trace_start, warmup_end]
    warm_metrics = None
    post_metrics = None
    if p_cond and r_cond and common_end > common_start:
        w_start = max(common_start, paper_trace_start)
        w_end = min(common_end, warmup_end)
        if w_end > w_start:
            warm_metrics = _interval_metrics(p_cond, r_cond, w_start, w_end)
        post_start = max(common_start, warmup_end)
        if common_end > post_start:
            post_metrics = _interval_metrics(p_cond, r_cond, post_start, common_end)

    edge_diffs = _match_edges(p_intervals_out, r_intervals_out, condition_edge_tolerance_ms) if (p_cond and r_cond) else None

    replay_true_intervals_without_paper_obs = []
    if r_intervals_out:
        paper_obs = [int(d.timestamp_ms) for d in p_dec] + [int(e.timestamp_ms) for e in paper.evaluations]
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
        "condition_state_time_agreement_pct": state_time_agreement,
        "condition_interval_window_ms": condition_window,
        "paper_warmup_period_ms": warmup_period,
        "paper_warmup_ms": int(warmup_ms),
        "condition_interval_agreement_warmup_pct": (
            warm_metrics["true_agreement_pct"] if warm_metrics else None
        ),
        "condition_state_time_agreement_warmup_pct": (
            warm_metrics["state_time_agreement_pct"] if warm_metrics else None
        ),
        "condition_interval_agreement_post_warmup_pct": (
            post_metrics["true_agreement_pct"] if post_metrics else None
        ),
        "condition_state_time_agreement_post_warmup_pct": (
            post_metrics["state_time_agreement_pct"] if post_metrics else None
        ),
        "condition_edge_differences": edge_diffs,
        "excluded_before_paper_ready": excluded_before_paper_ready,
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
    r_groups_all = _group_trades(replay.trades)
    if paper_ready_ms is not None:
        r_groups_excluded = [
            (key, legs) for key, legs in r_groups_all
            if int(key[0]) < paper_ready_ms
        ]
        r_groups = [
            (key, legs) for key, legs in r_groups_all
            if int(key[0]) >= paper_ready_ms
        ]
    else:
        r_groups_excluded = []
        r_groups = r_groups_all
    excluded_before_paper_ready["replay_entries"] = len(r_groups_excluded)
    excluded_before_paper_ready["entries"] = [
        {
            "decision_time_ms": int(key[0]),
            "side": str(key[1]),
            "exit_reasons": _reason_list(legs),
            "pnl_net_usdt": round(
                sum(float(l.pnl_net or 0.0) for l in legs), 8,
            ),
        }
        for key, legs in r_groups_excluded
    ]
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

    # -- Automatic unmatched classification ----------------------------------
    trade_classification = _classify_unmatched(
        paper, replay, p_groups, r_groups, fill_diffs,
        t_matched, t_p_only, t_r_only,
        decision_tolerance_ms, trade_tolerance_ms,
    )
    # Unmatched decisions get the same classifier (source decisions marked killed first).
    decision_items: list[dict[str, Any]] = []
    p_decision_groups: list[tuple[tuple[int, str], list[TradeLeg]]] = []
    # Build helper classification wrapper for decisions using existing trade spans/roots.
    p_spans = _group_spans(p_groups)
    r_spans = _group_spans(r_groups)
    p_to_r_keys = {p_groups[i][0]: r_groups[j][0] for i, j in t_matched}
    r_to_p_keys = {r_groups[j][0]: p_groups[i][0] for i, j in t_matched}
    roots = _root_exit_events(fill_diffs)
    cooldown_map = {"paper": _cooldown_ms(paper), "replay": _cooldown_ms(replay)}

    def _trade_item_for(other: str, okey: tuple[int, str]):
        side_key = f"{other}_only"
        for item in trade_classification["items"]:
            if (
                item["unmatched_side"] == side_key
                and int(item["decision_time_ms"]) == int(okey[0])
                and str(item["direction"]) == str(okey[1])
            ):
                return item
        return None

    def _decision_cause(other: str, okey: tuple[int, str]):
        item = _trade_item_for(other, okey)
        if item is None:
            return {
                "side": other,
                "decision_time_ms": int(okey[0]),
                "direction": str(okey[1]),
                "classification": None,
            }, None
        if item["classification"] == "position_or_cooldown_shift":
            root = item.get("named_exit")
            root_cause = (item.get("details") or {}).get("root_cause")
            if root_cause is None and root is not None:
                root_cause = {
                    "side": other,
                    "decision_time_ms": int(okey[0]),
                    "direction": str(okey[1]),
                    "classification": item["classification"],
                    "matched_entry_decision_ms": root.get("matched_entry_decision_ms"),
                }
            if root_cause is None:
                root_cause = {
                    "side": other,
                    "decision_time_ms": int(okey[0]),
                    "direction": str(okey[1]),
                    "classification": item["classification"],
                }
            return root_cause, root
        return {
            "side": other,
            "decision_time_ms": int(okey[0]),
            "direction": str(okey[1]),
            "classification": item["classification"],
        }, None

    def _classify_single(which: str, t: int, direction: str, status: str) -> dict[str, Any]:
        if str(status) in ("killed", "refused"):
            return {"classification": "refused_or_killed_entry", "named_exit": None, "details": {"status": str(status)}}
        other = "replay" if which == "paper" else "paper"
        other_session = replay if other == "replay" else paper
        other_spans = r_spans if other == "replay" else p_spans
        # killed on missing side
        for d in other_session.decisions:
            if str(d.status) in ("killed", "refused") and str(d.side) in (direction, "LONG", "SHORT") \
                    and abs(int(d.timestamp_ms) - int(t)) <= max(int(decision_tolerance_ms), 1):
                return {"classification": "refused_or_killed_entry", "named_exit": None,
                        "details": {"killed_decision_time_ms": int(d.timestamp_ms), "killed_side": other}}
        open_candidates = [
            (span["start"], okey) for okey, span in other_spans.items()
            if span["start"] <= t and (span["end"] is None or t < span["end"])
        ]
        if open_candidates:
            open_candidates.sort()
            _, okey = open_candidates[-1]
            if other == "paper":
                root = roots.get(okey if okey in p_to_r_keys else None)
            else:
                root = roots.get(r_to_p_keys.get(okey))
            if root is not None:
                return {"classification": "position_or_cooldown_shift", "named_exit": root,
                        "details": {"blocked_by_entry_decision_ms": int(okey[0]), "blocked_by_side": other}}
            other_matched = okey in (p_to_r_keys if other == "paper" else r_to_p_keys)
            if not other_matched:
                root_cause, item_root = _decision_cause(other, okey)
                return {"classification": "position_or_cooldown_shift", "named_exit": item_root,
                        "details": {"blocked_by_entry_decision_ms": int(okey[0]),
                                    "blocked_by_side": other, "cause": "position_open",
                                    "root_cause": root_cause}}
        cd_ms = cooldown_map.get(other, 0)
        if cd_ms > 0:
            closed = [(s["end"], k) for k, s in other_spans.items()
                      if s["end"] is not None and s["end"] <= t < s["end"] + cd_ms]
            if closed:
                closed.sort()
                _, okey = closed[-1]
                root = roots.get(okey if other == "paper" else r_to_p_keys.get(okey))
                if root is not None:
                    return {"classification": "position_or_cooldown_shift", "named_exit": root,
                            "details": {"blocked_by_entry_decision_ms": int(okey[0]),
                                        "blocked_by_side": other, "cause": "cooldown_after_exit"}}
                other_matched = okey in (p_to_r_keys if other == "paper" else r_to_p_keys)
                if not other_matched:
                    root_cause, item_root = _decision_cause(other, okey)
                    return {"classification": "position_or_cooldown_shift", "named_exit": item_root,
                            "details": {"blocked_by_entry_decision_ms": int(okey[0]),
                                        "blocked_by_side": other, "cause": "cooldown_after_exit",
                                        "root_cause": root_cause}}
        p_state = _state_at(sorted(paper.conditions, key=lambda s: int(s.timestamp_ms)), t)[0] if paper.conditions else None
        r_state = _state_at(sorted(replay.conditions, key=lambda s: int(s.timestamp_ms)), t)[0] if replay.conditions else None
        if p_state is not None and r_state is not None and bool(p_state.full_condition) != bool(r_state.full_condition):
            return {"classification": "signal_difference", "named_exit": None,
                    "details": {"paper_full_condition": bool(p_state.full_condition),
                                "replay_full_condition": bool(r_state.full_condition)}}
        return {"classification": "unexplained", "named_exit": None,
                "details": {"reason": "no_kill_position_cooldown_or_condition_cause"}}

    for i in d_p_only:
        d = p_dec[i]
        res = _classify_single("paper", int(d.timestamp_ms), str(d.side), str(d.status))
        decision_items.append({
            "unmatched_side": "paper_only", "decision_time_ms": int(d.timestamp_ms),
            "direction": str(d.side), "status": str(d.status),
            **res, "defect_candidate": res["classification"] == "unexplained",
        })
    for j in d_r_only:
        d = r_dec[j]
        res = _classify_single("replay", int(d.timestamp_ms), str(d.side), str(d.status))
        decision_items.append({
            "unmatched_side": "replay_only", "decision_time_ms": int(d.timestamp_ms),
            "direction": str(d.side), "status": str(d.status),
            **res, "defect_candidate": res["classification"] == "unexplained",
        })
    decision_items.sort(key=lambda x: (x["decision_time_ms"], x["unmatched_side"]))
    decision_counts: dict[str, int] = {}
    for item in decision_items:
        decision_counts[item["classification"]] = decision_counts.get(item["classification"], 0) + 1
    decision_consequences = [
        x for x in decision_items if x["classification"] == "position_or_cooldown_shift"
    ]
    decision_first_causes = [
        x for x in decision_items if x["classification"] != "position_or_cooldown_shift"
    ]
    decision_classification = {
        "items": decision_items,
        "counts": decision_counts,
        "defect_candidates": [x for x in decision_items if x["defect_candidate"]],
        "first_cause_count": len(decision_first_causes),
        "consequence_count": len(decision_consequences),
        "first_causes": [
            {
                "unmatched_side": x["unmatched_side"],
                "decision_time_ms": x["decision_time_ms"],
                "direction": x["direction"],
                "classification": x["classification"],
                "defect_candidate": x["defect_candidate"],
            }
            for x in decision_first_causes
        ],
        "consequences": [
            {
                "unmatched_side": x["unmatched_side"],
                "decision_time_ms": x["decision_time_ms"],
                "direction": x["direction"],
                "root_cause": (x.get("details") or {}).get("root_cause"),
            }
            for x in decision_consequences
        ],
    }

    # -- Position-independent exit check ------------------------------------
    if forced_replay is not None:
        position_independent = compare_position_independent_exits(paper, forced_replay)
    else:
        position_independent = {
            "available": False,
            "mode": "paper_entries_as_given",
            "reason": "no forced replay supplied (--forced-replay-output-dir)",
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

    views = _views_section(paper, replay)
    return {
        "schema_version": "1.0",
        "config": {
            "decision_tolerance_ms": int(decision_tolerance_ms),
            "trade_tolerance_ms": int(trade_tolerance_ms),
            "condition_edge_tolerance_ms": int(condition_edge_tolerance_ms),
            "warmup_ms": int(warmup_ms),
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
        "views": views,
        "excluded_before_paper_ready": excluded_before_paper_ready,
        "signals": signals_section,
        "trades": trades_section,
        "unmatched_trade_classification": trade_classification,
        "unmatched_decision_classification": decision_classification,
        "position_independent_exits": position_independent,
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
    ]
    views = result.get("views") or {}
    if views.get("warnings"):
        lines.append("## Warnings")
        lines.append("")
        for warning in views["warnings"]:
            lines.append(f"- {warning}")
        lines.append("")
    excluded = result.get("excluded_before_paper_ready") or sig.get("excluded_before_paper_ready") or {}
    if excluded.get("paper_ready_ms") is not None:
        lines.extend([
            "## Excluded before paper could evaluate",
            "",
            f"- paper ready ms: {excluded.get('paper_ready_ms')}",
            f"- replay decisions excluded: {excluded.get('replay_decisions')}",
            f"- replay entries excluded: {excluded.get('replay_entries')}",
            "",
        ])
    lines.extend([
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
        f"| condition state-time agreement % | {sig.get('condition_state_time_agreement_pct')} |",
        f"| condition interval agreement warmup % | {sig.get('condition_interval_agreement_warmup_pct')} |",
        f"| condition interval agreement post-warmup % | {sig.get('condition_interval_agreement_post_warmup_pct')} |",
        f"| paper warmup period ms | {sig.get('paper_warmup_period_ms')} |",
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
    ])
    for name, stats in (tr.get("distribution") or {}).items():
        lines.append(
            f"| {name} | {stats.get('count')} | {stats.get('min')} | {stats.get('p50')} | "
            f"{stats.get('p95')} | {stats.get('max')} |"
        )
    edges = sig.get("condition_edge_differences")
    if edges:
        lines.extend([
            "",
            "### Condition edge time differences (paper - replay, ms)",
            "",
            "| edge | n | paper-only | replay-only | min | p50 | p95 | max |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for label in ("starts", "ends"):
            e = edges.get(label, {})
            lines.append(
                f"| {label} | {e.get('count')} | {e.get('paper_only')} | {e.get('replay_only')} | "
                f"{e.get('min')} | {e.get('p50')} | {e.get('p95')} | {e.get('max')} |"
            )
    cls = result.get("unmatched_trade_classification") or {}
    lines.extend([
        "",
        f"## Unmatched trade classification ({len(cls.get('items') or [])})",
        "",
    ])
    if not cls.get("items"):
        lines.append("None.")
    else:
        lines.append("| time ms | side | dir | classification | named exit | defect candidate |")
        lines.append("|---:|---|---|---|---|---|")
        for item in cls["items"]:
            named = item.get("named_exit") or {}
            named_txt = (
                f"{named.get('matched_entry_decision_ms')} {named.get('exit_reason')} "
                f"delta={named.get('exit_time_delta_ms')}ms"
                if named else "-"
            )
            lines.append(
                f"| {item.get('decision_time_ms')} | {item.get('unmatched_side')} | "
                f"{item.get('direction')} | {item.get('classification')} | {named_txt} | "
                f"{item.get('defect_candidate')} |"
            )
    pos_ind = result.get("position_independent_exits") or {}
    lines.extend([
        "",
        "## Position-independent exits",
        "",
    ])
    if not pos_ind.get("available"):
        lines.append(f"Not available: {pos_ind.get('reason')}")
    else:
        lines.append(
            f"- matched: {pos_ind.get('matched')} / {pos_ind.get('paper_entries')} "
            f"(open excluded={pos_ind.get('paper_open_excluded')}, "
            f"unmatched={pos_ind.get('unmatched_paper_entries')})"
        )
        lines.append(f"- exit reason match %: {pos_ind.get('exit_reason_match_pct')}")
        lines.append(f"- distribution: {pos_ind.get('distribution')}")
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
    dec_cls = result.get("unmatched_decision_classification") or {}
    lines.extend([
        "",
        "## Unmatched first causes and consequences",
        "",
        f"- trades: first causes={cls.get('first_cause_count')} "
        f"consequences={cls.get('consequence_count')}",
        f"- decisions: first causes={dec_cls.get('first_cause_count')} "
        f"consequences={dec_cls.get('consequence_count')}",
    ])
    lines.append("")
    return "\n".join(lines)
