"""Deterministic, gap-aware translation of manifest-bound raw L2 rows."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Iterator

MAX_ORDINAL = 999_999


@dataclass(frozen=True)
class L2Delta:
    action: str
    side: str | None
    price: float | None
    quantity: float | None
    ts_ns: int


@dataclass(frozen=True)
class L2Segment:
    start_ms: int
    end_ms: int
    eligible: bool


def _levels(row: dict, side: str) -> Iterable[tuple[float, float]]:
    plural = f"{side}s"
    if plural in row:
        return ((float(price), float(quantity)) for price, quantity in row[plural])
    return zip((float(value) for value in row.get(f"{side}_prices", [])), (float(value) for value in row.get(f"{side}_qtys", [])))


def _key(row: dict) -> tuple[int, int, int, int, int]:
    checkpoint = row.get("kind") == "checkpoint"
    return (int(row["timestamp"]), 0 if checkpoint else 1,
            int(row.get("last_u", row.get("U", 0))), int(row.get("u", row.get("last_u", 0))), int(row.get("source_order", 0)))


def is_folded_into_seed(diff: dict, seed_u: int | None) -> bool:
    """True for a diff already contained in the seeding snapshot.

    Binance USD-M futures local-book procedure: after taking a snapshot with
    ``lastUpdateId``, drop every event with ``u <= lastUpdateId``; continuity
    (``pu == previous u``) starts with the first later event.  ``seed_u`` is the
    snapshot ``last_u`` until the first post-snapshot diff applies, else None.
    ``U == previous u + 1`` is the Spot rule and is deliberately not required.
    """
    return seed_u is not None and int(diff["u"]) <= seed_u


def translate_l2_rows(rows: Iterable[dict]) -> Iterator[L2Delta]:
    """Translate an already manifest-ordered stream without materializing it.

    Continuity follows the Binance USD-M futures local-book procedure (see
    :func:`is_folded_into_seed`): diffs already folded into the seeding
    checkpoint are dropped, then each diff needs ``pu == previous u``.
    A discontinuity emits CLEAR and drops every later diff until a checkpoint
    reseeds the local book.  This intentionally does not use the legacy
    gap-tolerant reconstructor.
    """
    book = {"bid": {}, "ask": {}}
    seeded = False; last_u: int | None = None; seed_u: int | None = None
    previous = None; ordinal = 0; ordinal_timestamp = None
    for row in rows:
        key = _key(row)
        if previous is not None and key < previous:
            raise ValueError("raw L2 input is not in deterministic manifest order")
        previous = key; timestamp = int(row["timestamp"])
        def emit(action, side=None, price=None, quantity=None):
            nonlocal ordinal, ordinal_timestamp
            if ordinal_timestamp != timestamp:
                ordinal, ordinal_timestamp = 0, timestamp
            if ordinal > MAX_ORDINAL:
                raise ValueError("too many L2 events in one exchange millisecond")
            value = L2Delta(action, side, None if price is None else float(price), None if quantity is None else float(quantity), timestamp * 1_000_000 + ordinal)
            ordinal += 1
            return value
        if row.get("kind") == "checkpoint":
            book = {"bid": {}, "ask": {}}; seeded = True; last_u = seed_u = int(row["last_u"])
            yield emit("CLEAR")
            for side in ("bid", "ask"):
                for price, quantity in _levels(row, side):
                    if quantity > 0:
                        book[side][price] = quantity; yield emit("ADD", side, price, quantity)
            continue
        if not seeded or row.get("kind") != "diff":
            continue
        if is_folded_into_seed(row, seed_u):
            continue
        if int(row["pu"]) != last_u:
            book = {"bid": {}, "ask": {}}; seeded = False; last_u = seed_u = None
            yield emit("CLEAR")
            continue
        seed_u = None
        for side in ("bid", "ask"):
            for price, quantity in _levels(row, side):
                action = "DELETE" if quantity == 0 else ("UPDATE" if price in book[side] else "ADD")
                if quantity == 0: book[side].pop(price, None)
                else: book[side][price] = quantity
                yield emit(action, side, price, quantity)
        last_u = int(row["u"])


def index_segments(rows: Iterable[dict], warmup_ms: int, safety_margin_ms: int) -> Iterator[L2Segment]:
    """First bounded pass: describe continuous ranges; rerun the input for replay."""
    start = end = None; last_u = seed_u = None
    def close():
        if start is not None and end is not None:
            yield L2Segment(start, end, end - start >= warmup_ms + safety_margin_ms)
    for row in rows:
        timestamp = int(row["timestamp"])
        if row.get("kind") == "checkpoint":
            if start is not None and last_u is not None:
                # Periodic checkpoint inside a healthy stream: continuity is
                # carried by the diffs (as iter_continuous_bound_cycles does).
                end = timestamp
                continue
            yield from close(); start = end = timestamp; last_u = seed_u = int(row["last_u"])
        elif start is not None and row.get("kind") == "diff":
            if is_folded_into_seed(row, seed_u):
                continue
            if int(row["pu"]) != last_u:
                yield from close(); start = end = last_u = seed_u = None
            else:
                end = timestamp; last_u = int(row["u"]); seed_u = None
    yield from close()
