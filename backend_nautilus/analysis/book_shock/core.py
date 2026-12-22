"""Pure count-only book-shock pilot primitives (research only)."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
import math

INTERVAL_MS = 1000
DECISION_WAIT_MS = 30_000
BAND_BPS = 5.0
DROP_THRESHOLD = 0.30
MATCH_THRESHOLD = 0.50
RECOVERED_RATIO = 0.80
DEPLETED_RATIO = 0.50
MAX_WINDOW_MS = 2 * 60 * 60 * 1000
DEFAULT_STALE_MS = 600_000

SIDES = ("ask", "bid")
REASONS = ("overlap", "unknown_span", "incomplete_end_of_window")
CLASSES = ("recovered", "depleted", "intermediate")
KNOWN_FLAGS = (
    "absent", "cold", "gap", "incomplete_end_of_window", "invalid_book",
    "invalid_trade", "missing_trades", "reseed", "seam", "stale", "truncated",
)


@dataclass(frozen=True, slots=True)
class SecondFrame:
    """One as-of second on the fixed UTC grid plus its (T-1000, T] trades."""
    ts_ms: int
    snapshot: dict | None
    trades: dict[str, dict[float, float]] = field(default_factory=dict)
    flags: frozenset[str] = frozenset()
    rejected_trades: int = 0


def _num(value) -> bool:
    if type(value) in (int, float):
        return math.isfinite(value)
    return isinstance(value, Decimal) and value.is_finite()


def _dec(value) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _price_qty(levels, label: str) -> dict[float, object]:
    if not isinstance(levels, dict):
        raise ValueError(f"{label} levels must be a mapping")
    out: dict[float, object] = {}
    for price, qty in levels.items():
        if not (_num(price) and price > 0 and _num(qty) and qty > 0):
            raise ValueError(f"{label} requires positive finite price and qty")
        out[float(price)] = qty
    return out


def _strict_book(book, side: str) -> dict[float, float]:
    key = {"ask": "asks", "bid": "bids"}.get(side)
    if key is None or not isinstance(book, dict) or key not in book:
        raise ValueError("invalid book snapshot or side")
    return _price_qty(book[key], side)


def _strict_side_trades(trades) -> dict[float, float]:
    return _price_qty(trades, "trades")


def _strict_trades_mapping(trades) -> dict[str, dict[float, float]]:
    if not isinstance(trades, dict):
        raise ValueError("trades must be a mapping")
    unknown = set(trades) - set(SIDES)
    if unknown:
        raise ValueError(f"unknown trade side: {sorted(unknown)}")
    return {side: _price_qty(trades.get(side, {}), f"trades.{side}") for side in SIDES}


def _inspect_snapshot(snapshot, ts_ms: int, stale_ms: int):
    """Validate an as-of book snapshot; return flags, rejected, bids, asks."""
    if snapshot is None:
        return {"absent"}, False, None, None
    if not isinstance(snapshot, dict) or not {"bids", "asks", "gap", "checkpoint_ts"} <= set(snapshot):
        return {"invalid_book"}, True, None, None
    gap, cp = snapshot["gap"], snapshot["checkpoint_ts"]
    flags: set[str] = set()
    if type(gap) is not bool or not (cp is None or type(cp) is int):
        return {"invalid_book"}, True, None, None
    if gap:
        flags.add("gap")
    if cp is None or cp == -1:
        flags.add("absent")
    elif cp > ts_ms:
        return {"invalid_book"}, True, None, None
    elif ts_ms - cp > stale_ms:
        flags.add("stale")
    try:
        bids = _price_qty(snapshot["bids"], "bids")
        asks = _price_qty(snapshot["asks"], "asks")
    except ValueError:
        return {"invalid_book"}, True, None, None
    if not bids or not asks:
        flags.add("absent")
    elif max(bids) >= min(asks):
        return {"invalid_book"}, True, None, None
    return flags, False, bids, asks


def aggregate_trades(rows, start_exclusive_ms: int, end_inclusive_ms: int):
    """Validate and aggregate raw trades in (start, end] by impacted side/price."""
    if end_inclusive_ms < start_exclusive_ms:
        raise ValueError("trade interval must be ordered")
    out = {"ask": {}, "bid": {}}
    rejected = 0
    invalid = False
    last_ts: int | None = None
    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) != 4:
            rejected += 1
            invalid = True
            continue
        ts, price, qty, buyer_maker = row
        if type(ts) is not int:
            rejected += 1
            invalid = True
            continue
        if not (start_exclusive_ms < ts <= end_inclusive_ms):
            continue
        if (not _num(price) or price <= 0 or not _num(qty) or qty <= 0
                or type(buyer_maker) is not bool):
            rejected += 1
            invalid = True
            continue
        if last_ts is not None and ts < last_ts:
            rejected += 1
            invalid = True
            continue
        last_ts = ts
        side = "ask" if not buyer_maker else "bid"
        price = float(price)
        out[side][price] = out[side].get(price, Decimal(0)) + _dec(qty)
    return out, rejected, invalid


def _band_bounds(side: str, anchor, band_bps) -> tuple[Decimal, Decimal]:
    anchor_dec = _dec(anchor)
    fraction = _dec(band_bps) / Decimal(10_000)
    if side == "bid":
        return anchor_dec * (Decimal(1) - fraction), anchor_dec
    return anchor_dec, anchor_dec * (Decimal(1) + fraction)


def _levels_in_band(levels, low_dec: Decimal, high_dec: Decimal):
    """Float prefilter for bounded runtime, exact Decimal inclusion decision."""
    low_f, high_f = float(low_dec), float(high_dec)
    margin = max(abs(low_f), abs(high_f), 1.0) * 1e-9
    out = {}
    for price, qty in levels.items():
        if price < low_f - margin or price > high_f + margin:
            continue
        if low_dec <= _dec(price) <= high_dec:
            out[price] = _dec(qty)
    return out


def _nominate_levels(side, pre_bids, pre_asks, post_bids, post_asks, aggressor,
                     band_bps, drop_threshold, match_threshold):
    pre = pre_bids if side == "bid" else pre_asks
    post = post_bids if side == "bid" else post_asks
    if not pre or not post:
        return None
    anchor = max(pre) if side == "bid" else min(pre)
    low_dec, high_dec = _band_bounds(side, anchor, band_bps)
    band_pre = _levels_in_band(pre, low_dec, high_dec)
    base = sum(band_pre.values(), Decimal(0))
    if base <= 0:
        return None
    drops = {}
    for price, pre_qty in band_pre.items():
        drop = pre_qty - _dec(post.get(price, 0))
        if drop > 0:
            drops[price] = drop
    total_drop = sum(drops.values(), Decimal(0))
    drop_threshold_dec = _dec(drop_threshold)
    if total_drop <= 0 or total_drop < base * drop_threshold_dec:
        return None
    if not aggressor:
        return None
    matched = Decimal(0)
    for price, drop in drops.items():
        if price in aggressor:
            agg_dec = _dec(aggressor[price])
            matched += drop if drop < agg_dec else agg_dec
    match_threshold_dec = _dec(match_threshold)
    if matched <= 0 or matched < total_drop * match_threshold_dec:
        return None
    band_post = _levels_in_band(post, low_dec, high_dec)
    post_qty = sum(band_post.values(), Decimal(0))
    aggressor_total = sum((_dec(v) for v in aggressor.values()), Decimal(0))
    return {
        "side": side,
        "anchor_price": float(_dec(anchor)),
        "band_low": float(low_dec),
        "band_high": float(high_dec),
        "band_low_decimal": low_dec,
        "band_high_decimal": high_dec,
        "base_qty": float(base),
        "base_qty_decimal": base,
        "post_qty": float(post_qty),
        "drop_qty": float(total_drop),
        "drop_ratio": float(total_drop / base),
        "matched_qty": float(matched),
        "match_ratio": float(matched / total_drop),
        "aggressor_qty": float(aggressor_total),
    }


def nominate_side(side, pre_book, post_book, trades_for_side, *,
                  band_bps=BAND_BPS, drop_threshold=DROP_THRESHOLD,
                  match_threshold=MATCH_THRESHOLD):
    """Threshold nomination on one impacted side; raises on malformed inputs."""
    if side not in SIDES:
        raise ValueError("side must be ask or bid")
    if not (_num(band_bps) and band_bps > 0):
        raise ValueError("band_bps must be positive finite")
    if not (_num(drop_threshold) and 0 < drop_threshold <= 1):
        raise ValueError("drop_threshold must be in (0, 1]")
    if not (_num(match_threshold) and 0 < match_threshold <= 1):
        raise ValueError("match_threshold must be in (0, 1]")
    pre_bids = _strict_book(pre_book, "bid")
    pre_asks = _strict_book(pre_book, "ask")
    post_bids = _strict_book(post_book, "bid")
    post_asks = _strict_book(post_book, "ask")
    aggressor = _strict_side_trades(trades_for_side)
    return _nominate_levels(side, pre_bids, pre_asks, post_bids, post_asks, aggressor,
                            band_bps, drop_threshold, match_threshold)


def classify_ratio(initial_qty, decision_qty, *,
                   recovered_ratio=RECOVERED_RATIO, depleted_ratio=DEPLETED_RATIO):
    if not (_num(initial_qty) and initial_qty > 0 and _num(decision_qty) and decision_qty >= 0):
        raise ValueError("depth quantities must be finite and non-negative with positive base")
    if not (_num(recovered_ratio) and _num(depleted_ratio)):
        raise ValueError("classification thresholds must be finite")
    initial_dec = _dec(initial_qty)
    decision_dec = _dec(decision_qty)
    recovered_dec = _dec(recovered_ratio)
    depleted_dec = _dec(depleted_ratio)
    if not (Decimal(0) <= depleted_dec < recovered_dec):
        raise ValueError("require 0 <= depleted < recovered")
    if decision_dec >= initial_dec * recovered_dec:
        return "recovered"
    if decision_dec <= initial_dec * depleted_dec:
        return "depleted"
    return "intermediate"


def _new_bucket():
    return {
        "tentative_shocks": 0,
        "discarded": {reason: 0 for reason in REASONS},
        "censor_flags": {flag: 0 for flag in KNOWN_FLAGS},
        "classified": {name: 0 for name in CLASSES},
    }


def _bump_flag(bucket, flag):
    bucket["censor_flags"][flag] = bucket["censor_flags"].get(flag, 0) + 1


def _utc_day(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).date().isoformat()


def run_pilot(frames, window_start_ms: int, window_end_ms: int, *,
              band_bps=BAND_BPS, drop_threshold=DROP_THRESHOLD,
              match_threshold=MATCH_THRESHOLD, recovered_ratio=RECOVERED_RATIO,
              depleted_ratio=DEPLETED_RATIO, max_checkpoint_age_ms=DEFAULT_STALE_MS,
              safety_check=None):
    """Consume a validated 1s frame grid and return deterministic counts only."""
    if (type(window_start_ms) is not int or type(window_end_ms) is not int
            or window_start_ms % INTERVAL_MS or window_end_ms % INTERVAL_MS):
        raise ValueError("window must be integer UTC-aligned milliseconds")
    if not (window_start_ms < window_end_ms <= window_start_ms + MAX_WINDOW_MS):
        raise ValueError("window must be positive and at most 2h")
    if not (_num(band_bps) and band_bps > 0):
        raise ValueError("band_bps must be positive finite")
    if not (_num(drop_threshold) and 0 < drop_threshold <= 1):
        raise ValueError("drop_threshold must be in (0, 1]")
    if not (_num(match_threshold) and 0 < match_threshold <= 1):
        raise ValueError("match_threshold must be in (0, 1]")
    if not (0 <= depleted_ratio < recovered_ratio):
        raise ValueError("require 0 <= depleted < recovered")
    if not (_num(max_checkpoint_age_ms) and max_checkpoint_age_ms >= 0):
        raise ValueError("max_checkpoint_age_ms must be non-negative finite")

    total = _new_bucket()
    by_side = {side: _new_bucket() for side in SIDES}
    by_day: dict[str, dict] = {}
    unknown = Counter()
    rejected_trades = 0
    rejected_books = 0
    frames_seen = 0
    expected_ts = window_start_ms
    prev = None
    pending = None
    last_reserved_end = -1

    def day_bucket(day):
        if day not in by_day:
            by_day[day] = _new_bucket()
        return by_day[day]

    for current in frames:
        if safety_check is not None:
            safety_check()
        if not isinstance(current, SecondFrame):
            raise ValueError("frames must be SecondFrame instances")
        if type(current.ts_ms) is not int or current.ts_ms != expected_ts:
            raise ValueError(f"grid mismatch: expected ts {expected_ts}, got {current.ts_ms}")
        if current.ts_ms > window_end_ms:
            raise ValueError("grid extends past window end")
        ts = current.ts_ms
        expected_ts += INTERVAL_MS
        frames_seen += 1
        if not isinstance(current.flags, (set, frozenset, tuple, list)) or not all(
                isinstance(flag, str) and flag for flag in current.flags):
            raise ValueError("frame flags must be non-empty strings")
        if type(current.rejected_trades) is not int or current.rejected_trades < 0:
            raise ValueError("rejected_trades must be a non-negative integer")
        trades = _strict_trades_mapping(current.trades)
        snap_flags, bad_book, bids, asks = _inspect_snapshot(
            current.snapshot, ts, max_checkpoint_age_ms)
        if bad_book:
            rejected_books += 1
        flags = set(current.flags) | set(snap_flags)
        if current.rejected_trades:
            rejected_trades += current.rejected_trades
            flags.add("invalid_trade")
        for flag in flags:
            unknown[flag] += 1

        if pending is not None and ts <= pending["decision_ts"]:
            pending["flags"].update(flags)
            if ts == pending["decision_ts"]:
                side, day = pending["side"], pending["day"]
                side_bucket, day_stat = by_side[side], day_bucket(day)
                if pending["flags"]:
                    for bucket in (total, side_bucket, day_stat):
                        bucket["discarded"]["unknown_span"] += 1
                        for flag in sorted(pending["flags"]):
                            _bump_flag(bucket, flag)
                elif bids is None or asks is None:
                    for bucket in (total, side_bucket, day_stat):
                        bucket["discarded"]["unknown_span"] += 1
                        _bump_flag(bucket, "invalid_book")
                else:
                    levels = bids if side == "bid" else asks
                    decision_qty = sum(
                        _levels_in_band(levels, pending["band_low_decimal"],
                                        pending["band_high_decimal"]).values(),
                        Decimal(0),
                    )
                    label = classify_ratio(
                        pending["initial_qty"], decision_qty,
                        recovered_ratio=recovered_ratio, depleted_ratio=depleted_ratio)
                    for bucket in (total, side_bucket, day_stat):
                        bucket["classified"][label] += 1
                pending = None

        if prev is not None and bids is not None and asks is not None:
            p_ts, p_bids, p_asks, p_flags = prev
            if p_bids is not None and p_asks is not None:
                day = _utc_day(ts)
                for side in SIDES:
                    nomination = _nominate_levels(
                        side, p_bids, p_asks, bids, asks, trades[side],
                        band_bps, drop_threshold, match_threshold)
                    if nomination is None:
                        continue
                    side_bucket = by_side[side]
                    day_stat = day_bucket(day)
                    for bucket in (total, side_bucket, day_stat):
                        bucket["tentative_shocks"] += 1
                    span_start = ts - INTERVAL_MS
                    if span_start < last_reserved_end:
                        for bucket in (total, side_bucket, day_stat):
                            bucket["discarded"]["overlap"] += 1
                        continue
                    last_reserved_end = ts + DECISION_WAIT_MS
                    if ts + DECISION_WAIT_MS > window_end_ms:
                        for bucket in (total, side_bucket, day_stat):
                            bucket["discarded"]["incomplete_end_of_window"] += 1
                            _bump_flag(bucket, "incomplete_end_of_window")
                        continue
                    pending = {
                        "ts": ts,
                        "side": side,
                        "day": day,
                        "decision_ts": ts + DECISION_WAIT_MS,
                        "initial_qty": nomination["base_qty_decimal"],
                        "band_low_decimal": nomination["band_low_decimal"],
                        "band_high_decimal": nomination["band_high_decimal"],
                        "flags": set(p_flags) | set(flags),
                    }
        prev = (ts, bids, asks, flags)

    last_ts = expected_ts - INTERVAL_MS
    if frames_seen == 0 or last_ts != window_end_ms:
        raise ValueError(f"grid must end at window end {window_end_ms}; got {last_ts}")
    if pending is not None:
        side, day = pending["side"], pending["day"]
        for bucket in (total, by_side[side], day_bucket(day)):
            bucket["discarded"]["incomplete_end_of_window"] += 1
            _bump_flag(bucket, "incomplete_end_of_window")
    return {
        "config": {
            "interval_ms": INTERVAL_MS,
            "decision_wait_ms": DECISION_WAIT_MS,
            "band_bps": band_bps,
            "drop_threshold": drop_threshold,
            "match_threshold": match_threshold,
            "recovered_ratio": recovered_ratio,
            "depleted_ratio": depleted_ratio,
            "max_checkpoint_age_ms": max_checkpoint_age_ms,
            "tie_order": list(SIDES),
        },
        "frames": frames_seen,
        "tentative_shocks": total["tentative_shocks"],
        "discarded": total["discarded"],
        "censor_flags": dict(sorted(total["censor_flags"].items())),
        "classified": total["classified"],
        "rejected_trades": rejected_trades,
        "rejected_book_snapshots": rejected_books,
        "unknown_seconds": dict(sorted(unknown.items())),
        "by_side": {
            side: {
                "tentative_shocks": by_side[side]["tentative_shocks"],
                "discarded": by_side[side]["discarded"],
                "censor_flags": dict(sorted(by_side[side]["censor_flags"].items())),
                "classified": by_side[side]["classified"],
            } for side in SIDES
        },
        "by_active_day": {
            day: {
                "tentative_shocks": stat["tentative_shocks"],
                "discarded": stat["discarded"],
                "censor_flags": dict(sorted(stat["censor_flags"].items())),
                "classified": stat["classified"],
            } for day, stat in sorted(by_day.items())
        },
    }
