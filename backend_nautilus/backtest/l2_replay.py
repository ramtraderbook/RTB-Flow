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


class FuturesL2Continuity:
    """Shared fail-closed USD-M sequence state for all raw replay lanes.

    Binance USD-M futures local-book procedure: drop events folded into the
    seeding snapshot (``u <= lastUpdateId``); the first later event must bridge
    it (``pu == lastUpdateId`` or ``U <= lastUpdateId``); afterwards each event
    needs ``pu == previous u`` and ``u > previous u``.  ``U == previous u + 1``
    is the Spot rule and is deliberately not required (futures ``U`` jumps).
    Healthy periodic checkpoints are ignored; after a gap only a later,
    strictly newer checkpoint reseeds.
    """

    def __init__(self) -> None:
        self.last_u: int | None = None
        self.checkpoint_timestamp: int | None = None
        self.seed_u: int | None = None
        self.suppressed = True

    def on_checkpoint(self, timestamp: int, last_u: int) -> str:
        if self.last_u is None:
            result = "seed"
        elif self.suppressed and timestamp > self.checkpoint_timestamp and last_u > self.last_u:
            result = "reseed"
        else:
            return "ignore"
        self.last_u = self.seed_u = last_u
        self.checkpoint_timestamp = timestamp
        self.suppressed = False
        return result

    def on_diff(self, U: int, u: int, pu: int) -> str:
        if self.suppressed:
            return "suppressed"
        if u < U:
            self.suppressed = True
            return "gap"
        if self.seed_u is not None:
            if u <= self.seed_u:
                return "drop"
            valid = pu == self.seed_u or U <= self.seed_u
        else:
            valid = pu == self.last_u and u > self.last_u
        if not valid:
            self.suppressed = True
            return "gap"
        self.last_u = u
        self.seed_u = None
        return "apply"

def translate_l2_rows(rows: Iterable[dict]) -> Iterator[L2Delta]:
    """Translate an already manifest-ordered stream without materializing it.

    The shared futures state machine drops folded diffs, accepts a snapshot
    bridge, and requires advancing chained diffs thereafter. A discontinuity
    emits CLEAR and suppresses diffs until a genuinely newer checkpoint.
    """
    book = {"bid": {}, "ask": {}}
    continuity = FuturesL2Continuity()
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
            if continuity.on_checkpoint(timestamp, int(row["last_u"])) == "ignore":
                continue
            book = {"bid": {}, "ask": {}}
            yield emit("CLEAR")
            for side in ("bid", "ask"):
                for price, quantity in _levels(row, side):
                    if quantity > 0:
                        book[side][price] = quantity; yield emit("ADD", side, price, quantity)
            continue
        if row.get("kind") != "diff":
            continue
        decision = continuity.on_diff(int(row["U"]), int(row["u"]), int(row["pu"]))
        if decision == "gap":
            book = {"bid": {}, "ask": {}}
            yield emit("CLEAR")
        if decision != "apply":
            continue
        for side in ("bid", "ask"):
            for price, quantity in _levels(row, side):
                action = "DELETE" if quantity == 0 else ("UPDATE" if price in book[side] else "ADD")
                if quantity == 0: book[side].pop(price, None)
                else: book[side][price] = quantity
                yield emit(action, side, price, quantity)


def index_segments(rows: Iterable[dict], warmup_ms: int, safety_margin_ms: int) -> Iterator[L2Segment]:
    """First bounded pass: describe continuous ranges; rerun the input for replay."""
    start = end = None
    continuity = FuturesL2Continuity()
    def close():
        if start is not None and end is not None:
            yield L2Segment(start, end, end - start >= warmup_ms + safety_margin_ms)
    for row in rows:
        timestamp = int(row["timestamp"])
        if row.get("kind") == "checkpoint":
            if continuity.on_checkpoint(timestamp, int(row["last_u"])) != "ignore":
                yield from close()
                start = end = timestamp
        elif row.get("kind") == "diff":
            decision = continuity.on_diff(int(row["U"]), int(row["u"]), int(row["pu"]))
            if decision == "gap":
                yield from close()
                start = end = None
            elif decision == "apply":
                end = timestamp
    yield from close()
