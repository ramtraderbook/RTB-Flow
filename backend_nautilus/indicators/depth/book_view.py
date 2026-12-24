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

# Intrabar live storage must be deeper than the view so levels that were
# outside the view but inside the stored book remain available when price
# moves toward them (they only return on a diff if they were discarded).
LIVE_STORED_BOOK_MULTIPLIER = 4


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
    """Bounded stored-book depth for an intrabar live view."""
    validated = validate_book_view_levels(levels)
    return validated * LIVE_STORED_BOOK_MULTIPLIER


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
    out["stored_book_limit_per_side"] = int(stored_limit)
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
    if int(stored_limit) < validated:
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
