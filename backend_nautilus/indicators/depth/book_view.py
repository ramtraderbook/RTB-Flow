"""Shared bounded book view for raw-L2 actors in Replay and live intrabar runs.

Both lanes project the full/stored per-price book through the SAME function
before any raw-L2 actor sees the snapshot.  The view keeps the ``N`` levels
nearest the touch on each side (highest bids, lowest asks), preserving all
snapshot metadata (flags, instrument, timestamps).

bar_close runs do not use this projection: Replay keeps the full loader book
and live Layering keeps the legacy book bound.
"""
from __future__ import annotations

from typing import Any

# Same numeric default/range the historical Replay `--l2-depth-levels` option
# already used (`backend/recorder/depth_l2_providers.py`).
# Measured on the 2026-12-20 recording against the live top-1,000 seed:
# 500 nearest levels/side matched the full-book view on 99.5% of 100 ms samples
# (residue only during rapid price moves); see docs/NAUTILUS_RAW_DEPTH_REPLAY.md.
DEFAULT_BOOK_VIEW_LEVELS = 500
MAX_BOOK_VIEW_LEVELS = 100_000
MIN_BOOK_VIEW_LEVELS = 1
SELECTION = "nearest_touch"

# Intrabar live storage with raw-L2 actors only must be deeper than the view
# so levels that were outside the view but inside the stored book remain
# available when price moves toward them.  Bucketed actors need a wider
# bound: a price band covering the recorder's top-20 $100 buckets per side plus
# a margin for normal-day moves.  Recorded 2026-12-20 checkpoints span
# $47,369.5 -> $45,701.4 (a $1,668 move, including the $47,354 -> $45,935
# move used by the verifier); the old $500 margin lost levels on most days.
# The $2,000 margin covers that recorded excursion plus gaps/rounding, and
# `LiveL2BookReconstructor` anchors each side to the extreme touch seen since
# the seed so pruning never tightens on the side the price is leaving (levels
# needed when it returns stay in memory).  At a $0.1 tick this is about
# 40,000 levels/side worst case, bounded by price range rather than a level
# count; a separate high safety cap only trims pathological growth.
LIVE_STORED_BOOK_MULTIPLIER = 4
DEPTH_BUCKET_SIZE_USD = 100.0
DEPTH_BUCKET_COUNT_PER_SIDE = 20
BUCKETED_STORAGE_MARGIN_USD = 2000.0
BUCKETED_STORAGE_BAND_USD = (
    DEPTH_BUCKET_SIZE_USD * DEPTH_BUCKET_COUNT_PER_SIDE
    + BUCKETED_STORAGE_MARGIN_USD
)
# Safety cap for pathological growth only (e.g. a multi-day price trend while
# the same session stays alive).  Normal recorded days peak around ~25k
# levels/side unbounded, well below this cap.
BUCKETED_STORAGE_SAFETY_LEVELS_PER_SIDE = 100_000
# Bucketed keys depend on the book having filled the recorder's top-20 $100
# buckets per side, not just the top-of-book.  Recorded diffs after a 1,000-
# level REST seed reached ~52% of the full-book top-20 quantity at 1 min,
# ~92% at 5 min and ~95% at 15 min; use the 5 min knee (+ both sides showing
# 20 non-empty buckets) as the release criterion.  See docs/NAUTILUS_RAW_DEPTH_REPLAY.md.
BUCKETED_WARMUP_MIN_SECONDS = 300.0
BUCKETED_WARMUP_REQUIRED_BUCKETS = DEPTH_BUCKET_COUNT_PER_SIDE
# Bucketed keys that do not depend on depth coverage (exempt from the
# bucketed warm-up gate).  dom_mid_price is the recorded mark price; the
# unrecoverable touch keys are always None from BucketedDepthSnapshot.
BUCKETED_DEPTH_INDEPENDENT_KEYS = frozenset({"dom_mid_price"})


def validate_book_view_levels(levels: Any) -> int:
    """Validate the shared option/function bound (1..100000 integer)."""
    value = levels
    if isinstance(value, str):
        try:
            value = int(value, 10)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"book view levels must be an integer between "
                f"{MIN_BOOK_VIEW_LEVELS} and {MAX_BOOK_VIEW_LEVELS}"
            ) from exc
    if (type(value) is not int or value < MIN_BOOK_VIEW_LEVELS
            or value > MAX_BOOK_VIEW_LEVELS):
        raise ValueError(
            f"book view levels must be an integer between "
            f"{MIN_BOOK_VIEW_LEVELS} and {MAX_BOOK_VIEW_LEVELS}"
        )
    return int(value)


def live_stored_book_limit(levels: int) -> int:
    """Raw-only intrabar live stored-book level count bound."""
    validated = validate_book_view_levels(levels)
    return validated * LIVE_STORED_BOOK_MULTIPLIER


def live_stored_book_policy(
    levels: Any,
    *,
    bar_close: bool = False,
    has_raw_actors: bool = False,
    has_bucketed_actors: bool = False,
) -> dict[str, Any]:
    """Pure storage policy for the four live session kinds.

    * bar_close: unbounded (matches e25f022c) regardless of actors.
    * any bucketed actor: price band ``20 * $100 + $500`` per side, bounded by
      price range not level count; independent of the raw view size N.
    * raw actors only: the existing ``4 * N`` level-count bound.
    * no depth actors: unbounded.
    """
    validated = validate_book_view_levels(levels)
    if bar_close:
        return {
            "mode": "unbounded",
            "levels_per_side": validated,
            "max_levels_per_side": None,
            "price_band_per_side_usd": None,
            "bucket_size_usd": None,
            "bucket_count_per_side": None,
            "margin_usd": None,
            "band_usd": None,
        }
    if has_bucketed_actors:
        return {
            "mode": "bucketed_price_band",
            "levels_per_side": validated,
            "max_levels_per_side": None,
            "price_band_per_side_usd": BUCKETED_STORAGE_BAND_USD,
            "bucket_size_usd": DEPTH_BUCKET_SIZE_USD,
            "bucket_count_per_side": DEPTH_BUCKET_COUNT_PER_SIDE,
            "margin_usd": BUCKETED_STORAGE_MARGIN_USD,
            "band_usd": BUCKETED_STORAGE_BAND_USD,
            "safety_max_levels_per_side": BUCKETED_STORAGE_SAFETY_LEVELS_PER_SIDE,
        }
    if has_raw_actors:
        return {
            "mode": "raw_level_limit",
            "levels_per_side": validated,
            "max_levels_per_side": validated * LIVE_STORED_BOOK_MULTIPLIER,
            "price_band_per_side_usd": None,
            "bucket_size_usd": None,
            "bucket_count_per_side": None,
            "margin_usd": None,
            "band_usd": None,
        }
    return {
        "mode": "unbounded",
        "levels_per_side": validated,
        "max_levels_per_side": None,
        "price_band_per_side_usd": None,
        "bucket_size_usd": None,
        "bucket_count_per_side": None,
        "margin_usd": None,
        "band_usd": None,
    }


def book_view_declaration(levels: int) -> dict[str, int | str]:
    """Small, shared declaration for metrics and strategy metadata."""
    validated = validate_book_view_levels(levels)
    return {
        "levels_per_side": validated,
        "default_levels": DEFAULT_BOOK_VIEW_LEVELS,
        "selection": SELECTION,
    }


def _project_side(
    prices: Any, qtys: Any, levels: int, *, bids: bool,
    assume_ordered: bool = False,
) -> tuple[list[float], list[float]]:
    if len(prices) != len(qtys):
        raise ValueError("book view requires parallel price and quantity arrays")
    n = len(prices)
    if n <= levels:
        return list(prices), list(qtys)
    if assume_ordered:
        return list(prices[:levels]), list(qtys[:levels])
    head_p = prices[:levels]
    head_q = qtys[:levels]
    if type(head_p) is not list:
        head_p = list(head_p)
        head_q = list(head_q)
    tail = prices[levels:]
    separated = (
        min(head_p) >= max(tail) if bids else max(head_p) <= min(tail)
    )
    if separated:
        ordered = all(
            (head_p[i] >= head_p[i + 1]) if bids else (head_p[i] <= head_p[i + 1])
            for i in range(len(head_p) - 1)
        )
        if ordered:
            return head_p, head_q
        pairs = sorted(zip(head_p, head_q), key=lambda item: item[0], reverse=bids)
        return [float(p) for p, _ in pairs], [float(q) for _, q in pairs]
    pairs = sorted(zip(prices, qtys), key=lambda item: item[0], reverse=bids)
    return [float(p) for p, _ in pairs[:levels]], [float(q) for _, q in pairs[:levels]]


def apply_book_view(
    snapshot: Any,
    levels: int = DEFAULT_BOOK_VIEW_LEVELS,
    *,
    inplace: bool = False,
    assume_ordered: bool = False,
) -> Any:
    """Turn a full per-price snapshot into the top-N nearest-touch view.

    The returned snapshot keeps the same flags/timestamps/instrument.  When
    both sides already fit inside ``levels`` the original snapshot is returned
    unchanged (byte-identical).  ``inplace=True`` mutates the snapshot's
    parallel arrays (used by the Replay batch path to avoid a second
    ``CustomData``/``RawL2Snapshot`` wrapper).
    """
    validated = validate_book_view_levels(levels)
    bid_prices = snapshot.bid_prices
    bid_qtys = snapshot.bid_qtys
    ask_prices = snapshot.ask_prices
    ask_qtys = snapshot.ask_qtys
    if (len(bid_prices) <= validated and len(ask_prices) <= validated):
        return snapshot

    new_bids_p, new_bids_q = _project_side(
        bid_prices, bid_qtys, validated, bids=True, assume_ordered=assume_ordered,
    ) if len(bid_prices) > validated else (bid_prices, bid_qtys)
    new_asks_p, new_asks_q = _project_side(
        ask_prices, ask_qtys, validated, bids=False, assume_ordered=assume_ordered,
    ) if len(ask_prices) > validated else (ask_prices, ask_qtys)

    if inplace:
        if len(bid_prices) > validated:
            snapshot.bid_prices = new_bids_p
            snapshot.bid_qtys = new_bids_q
        if len(ask_prices) > validated:
            snapshot.ask_prices = new_asks_p
            snapshot.ask_qtys = new_asks_q
        return snapshot

    from backend_nautilus.data.depth_data import RawL2Snapshot

    return RawL2Snapshot(
        instrument_id=snapshot.instrument_id,
        bid_prices=list(new_bids_p),
        bid_qtys=list(new_bids_q),
        ask_prices=list(new_asks_p),
        ask_qtys=list(new_asks_q),
        gap=snapshot.gap,
        no_data=snapshot.no_data,
        reseed=getattr(snapshot, "reseed", False),
        ts_event=snapshot.ts_event,
        ts_init=snapshot.ts_init,
    )


def _stat(stats: dict[str, Any] | None, *names: str, default: Any = None) -> Any:
    if not isinstance(stats, dict):
        return default
    for name in names:
        if name in stats:
            return stats[name]
    return default


def live_book_view_status(
    levels: int, stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Declare the live view and, when feed stats exist, seed/storage limits."""
    validated = validate_book_view_levels(levels)
    out: dict[str, Any] = dict(book_view_declaration(validated))
    stored_limit = _stat(
        stats, "max_levels_per_side", default=live_stored_book_limit(validated),
    )
    out["stored_book_limit_per_side"] = (
        None if stored_limit is None else int(stored_limit)
    )
    price_band = _stat(stats, "price_band_per_side_usd", default=None)
    out["price_band_per_side_usd"] = (
        None if price_band is None else float(price_band)
    )
    storage_mode = _stat(stats, "storage_mode", default=None)
    if storage_mode is None:
        if price_band is not None:
            storage_mode = "bucketed_price_band"
        elif stored_limit is None:
            storage_mode = "unbounded"
        else:
            storage_mode = "raw_level_limit"
    out["storage_mode"] = storage_mode
    if not isinstance(stats, dict):
        out["may_differ_from_replay"] = None
        out["difference_sources"] = []
        return out

    seed_bid = _stat(stats, "seed_bid_levels", "seed_levels_bid", default=0)
    seed_ask = _stat(stats, "seed_ask_levels", "seed_levels_ask", default=0)
    seed_limit = int(_stat(stats, "seed_limit_per_side", default=1_000))
    seed_truncated = bool(_stat(stats, "seed_may_be_truncated", default=False))
    stored_bid = _stat(stats, "stored_bid_levels", "stored_levels_bid", default=0)
    stored_ask = _stat(stats, "stored_ask_levels", "stored_levels_ask", default=0)
    pruned = bool(_stat(stats, "pruned_ever", default=False))
    sources: list[str] = []
    if (seed_truncated or int(seed_bid or 0) < validated
            or int(seed_ask or 0) < validated):
        sources.append("seed_bounded_unchanged_levels")
    if pruned:
        sources.append("stored_limit_pruned")
    if stored_limit is not None and int(stored_limit) < validated:
        sources.append("stored_limit_below_view")
    out.update({
        "seed_limit_per_side": seed_limit,
        "seed_levels_bid": int(seed_bid or 0),
        "seed_levels_ask": int(seed_ask or 0),
        "seed_may_be_truncated": seed_truncated,
        "stored_levels_bid": int(stored_bid or 0),
        "stored_levels_ask": int(stored_ask or 0),
        "pruned_ever": pruned,
        "may_differ_from_replay": bool(sources),
        "difference_sources": sources,
    })
    return out
