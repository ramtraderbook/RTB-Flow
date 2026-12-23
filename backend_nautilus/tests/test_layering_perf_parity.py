"""Performance-parity gate for `LayeringActor` (S23).

Frozen reference copies of the pre-optimization computation live in this
module.  Every published registry value and every internal state transition
(`_last_publish_s`, `_block_history`) is compared bit-for-bit (floats via
`float.hex()`) against that reference over edge books, threshold boundaries,
large books, throttle boundaries, gap/no_data/reseed snapshots, and randomized
streams.

The optimization must not change published values, state, or the
`record_depth_publication` call points.  This test deliberately asserts
correctness only — never wall time.
"""
from __future__ import annotations

import math
import statistics
from collections import deque
from dataclasses import dataclass
from typing import Any

import pytest

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import (
    RawL2Snapshot,
    depth_actor_publication_sequences,
    depth_publication_checkpoint,
)
from backend_nautilus.indicators.depth import layering_actor as layering_module
from backend_nautilus.indicators.depth.layering_actor import (
    LayeringActor,
    _build_book,
    _detect_static_layering,
)

# ---------------------------------------------------------------------------
# Frozen reference implementation (verbatim copy of the pre-S23 computation)
# ---------------------------------------------------------------------------

_REF_DEPTH_INDICATOR_THROTTLE_S: float = 0.5
_REF_LAYERING_MIN_LEVELS: int = 3
_REF_LAYERING_QTY_MULTIPLIER: float = 2.0
_REF_DYNAMIC_WINDOW: float = 120.0
_REF_DYNAMIC_MIN_MOVES: int = 3
_REF_QTY_TOLERANCE: float = 0.30
_REF_PRICE_MOVE_THRESHOLD: float = 50.0
_REF_BLOCK_HISTORY_MAXLEN: int = 200

_INSTRUMENT = make_instrument()
_INSTRUMENT_ID = _INSTRUMENT.id


@dataclass(frozen=True)
class _RefLayeringBlock:
    side: str
    levels: list[float]
    qty: float
    timestamp: float

    @property
    def center_price(self) -> float:
        return sum(self.levels) / len(self.levels) if self.levels else 0.0


def _ref_build_book(prices, qtys) -> dict[float, float]:
    book: dict[float, float] = {}
    for price, qty in zip(prices, qtys):
        if price is None or qty is None or price <= 0 or qty <= 0:
            continue
        book[price] = book.get(price, 0.0) + qty
    return book


def _ref_detect_static_layering(
    book: dict[float, float], side: str
) -> tuple[bool, list[float], float]:
    if len(book) < _REF_LAYERING_MIN_LEVELS:
        return False, [], 0.0

    qtys = list(book.values())
    avg_qty = statistics.mean(qtys) if qtys else 0.0
    threshold = avg_qty * _REF_LAYERING_QTY_MULTIPLIER

    sorted_prices = sorted(book.keys(), reverse=(side == "bid"))

    best_run: list[float] = []
    current_run: list[float] = []
    for price in sorted_prices:
        if book[price] >= threshold:
            current_run.append(price)
            if len(current_run) > len(best_run):
                best_run = list(current_run)
        else:
            current_run = []

    if len(best_run) >= _REF_LAYERING_MIN_LEVELS:
        total_qty = sum(book.get(p, 0.0) for p in best_run)
        return True, best_run, total_qty
    return False, [], 0.0


def _ref_count_block_moves(blocks: list[_RefLayeringBlock]) -> int:
    if not blocks:
        return 0
    moves = 0
    prev = blocks[0]
    for curr in blocks[1:]:
        price_moved = abs(curr.center_price - prev.center_price) > _REF_PRICE_MOVE_THRESHOLD
        qty_similar = abs(curr.qty - prev.qty) / max(prev.qty, 0.001) <= _REF_QTY_TOLERANCE
        if price_moved and qty_similar:
            moves += 1
        prev = curr
    return moves


def _ref_detect_dynamic_layering(
    now_s: float, block_history: "deque[_RefLayeringBlock]"
) -> tuple[bool, str, str, int]:
    cutoff = now_s - _REF_DYNAMIC_WINDOW
    recent_blocks = [b for b in block_history if b.timestamp >= cutoff]

    if len(recent_blocks) < _REF_DYNAMIC_MIN_MOVES:
        return False, "NONE", "NONE", 0

    for side in ("bid", "ask"):
        side_blocks = [b for b in recent_blocks if b.side == side]
        if len(side_blocks) < _REF_DYNAMIC_MIN_MOVES:
            continue
        moves = _ref_count_block_moves(side_blocks)
        if moves >= _REF_DYNAMIC_MIN_MOVES:
            prices = [b.center_price for b in side_blocks]
            direction = "DRIVING_UP" if prices[-1] > prices[0] else "DRIVING_DOWN"
            return True, side, direction, moves

    return False, "NONE", "NONE", 0


class _RefLayeringActor:
    def __init__(self, registry, record_fn=None) -> None:
        self._registry = registry
        self._record_fn = record_fn or (lambda _registry: None)
        self._last_publish_s: float = float("-inf")
        self._block_history: deque[_RefLayeringBlock] = deque(
            maxlen=_REF_BLOCK_HISTORY_MAXLEN
        )

    def on_data(self, data: Any) -> None:
        if not isinstance(data, RawL2Snapshot):
            return
        now_s = data.ts_event / 1e9
        if data.reseed is not False:
            self._block_history.clear()
            self._last_publish_s = float("-inf")
            self._calculate_and_publish(now_s, {}, {})
            return
        if now_s - self._last_publish_s < _REF_DEPTH_INDICATOR_THROTTLE_S:
            return
        self._last_publish_s = now_s
        flagged = bool(data.gap or data.no_data)
        if flagged:
            bids: dict[float, float] = {}
            asks: dict[float, float] = {}
        else:
            bids = _ref_build_book(list(data.bid_prices), list(data.bid_qtys))
            asks = _ref_build_book(list(data.ask_prices), list(data.ask_qtys))
        self._calculate_and_publish(now_s, bids, asks)
        if not flagged:
            self._record_fn(self._registry)

    def _calculate_and_publish(self, now_s, bids, asks) -> None:
        static_bid, bid_levels, bid_qty = _ref_detect_static_layering(bids, "bid")
        static_ask, ask_levels, ask_qty = _ref_detect_static_layering(asks, "ask")
        if static_bid and bid_levels:
            self._block_history.append(
                _RefLayeringBlock("bid", bid_levels, bid_qty, now_s)
            )
        if static_ask and ask_levels:
            self._block_history.append(
                _RefLayeringBlock("ask", ask_levels, ask_qty, now_s)
            )
        dyn_active, dyn_side, dyn_direction, dyn_moves = _ref_detect_dynamic_layering(
            now_s, self._block_history
        )
        if dyn_active:
            if dyn_direction == "DRIVING_UP":
                signal = "BULLISH"
            elif dyn_direction == "DRIVING_DOWN":
                signal = "BEARISH"
            else:
                signal = "NONE"
        elif static_bid and not static_ask:
            signal = "BULLISH"
        elif static_ask and not static_bid:
            signal = "BEARISH"
        else:
            signal = "NONE"
        self._publish(
            static_bid, static_ask, bid_levels, ask_levels, bid_qty, ask_qty,
            dyn_active, dyn_side, dyn_direction, dyn_moves, signal,
        )

    def _publish(
        self, static_bid, static_ask, bid_levels, ask_levels, bid_qty, ask_qty,
        dyn_active, dyn_side, dyn_direction, dyn_moves, signal,
    ) -> None:
        aggregate: dict[str, Any] = {
            "layering_static_bid": static_bid,
            "layering_static_ask": static_ask,
            "layering_static_bid_levels": bid_levels,
            "layering_static_ask_levels": ask_levels,
            "layering_static_bid_qty": bid_qty,
            "layering_static_ask_qty": ask_qty,
            "layering_dynamic_active": dyn_active,
            "layering_dynamic_side": dyn_side,
            "layering_dynamic_direction": dyn_direction,
            "layering_dynamic_moves": dyn_moves,
            "layering_signal": signal,
        }
        for key, value in aggregate.items():
            self._registry.set(key, value)


# ---------------------------------------------------------------------------
# Encoding / parity helpers
# ---------------------------------------------------------------------------


def _encode(value: Any) -> Any:
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int):
        return ("int", value)
    if isinstance(value, float):
        return ("float", value.hex())
    if isinstance(value, str):
        return ("str", value)
    if value is None:
        return ("none",)
    if isinstance(value, (list, tuple)):
        return ("seq", type(value).__name__, [_encode(item) for item in value])
    if isinstance(value, dict):
        return ("dict", [[_encode(k), _encode(v)] for k, v in value.items()])
    return ("repr", repr(value))


def _encode_book(book: dict) -> Any:
    return _encode([[k, v] for k, v in book.items()])


class _RecordingRegistry:
    def __init__(self) -> None:
        self.writes: list[tuple[str, Any]] = []

    def set(self, key: str, value: Any) -> None:
        self.writes.append((key, value))


def _snapshot(
    ts_ms: int,
    bids: dict | tuple | None = None,
    asks: dict | tuple | None = None,
    *,
    gap: bool = False,
    no_data: bool = False,
    reseed: bool = False,
) -> RawL2Snapshot:
    def split(book):
        if book is None:
            return [], []
        if isinstance(book, dict):
            return list(book.keys()), list(book.values())
        prices, qtys = book
        return list(prices), list(qtys)

    bid_prices, bid_qtys = split(bids)
    ask_prices, ask_qtys = split(asks)
    ts_ns = int(ts_ms) * 1_000_000
    return RawL2Snapshot(
        instrument_id=_INSTRUMENT_ID,
        bid_prices=bid_prices,
        bid_qtys=bid_qtys,
        ask_prices=ask_prices,
        ask_qtys=ask_qtys,
        gap=gap,
        no_data=no_data,
        reseed=reseed,
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _shift_ulp(value: float, steps: int) -> float:
    for _ in range(abs(steps)):
        value = math.nextafter(value, math.inf if steps > 0 else -math.inf)
    return value


def _random_book(rnd, n: int, *, allow_duplicates: bool = True) -> dict[float, float]:
    book: dict[float, float] = {}
    for _ in range(n):
        price = round(rnd.uniform(10.0, 500.0), rnd.choice([0, 1, 2, 3]))
        qty = rnd.choice(
            [
                rnd.uniform(0.001, 5.0),
                rnd.uniform(0.001, 5.0),
                rnd.choice([0.5, 1.0, 2.0, 3.0]),
            ]
        )
        if not allow_duplicates:
            while price in book:
                price += 1.0
        book[price] = book.get(price, 0.0) + qty
    return book


# ---------------------------------------------------------------------------
# Direct function parity
# ---------------------------------------------------------------------------


def test_build_book_matches_frozen_reference_on_edge_and_random_inputs():
    rnd_cases = [
        ([], []),
        ([100.0], [1.0]),
        ([100.0, 100.0, 100.0], [1.0, 2.0, 0.1]),
        ([100.0, 99.0, 100.0], [0.1, 0.2, 0.2]),
        ([0.0, -1.0, 1.0], [1.0, 1.0, 0.0]),
        ([1.0, 2.0], [-0.0, 5.0]),
        ([1.0, None, 2.0], [None, 1.0, 1.0]),
        ([float("nan"), 1.0], [2.0, float("nan")]),
        ([float("inf"), 1.0], [2.0, float("inf")]),
        ([1.0, 2.0, 3.0], [10.0, 20.0]),
        ((100.0, 99.0), (1.0, 2.0)),
        # List-shaped inputs: clean fast shape, duplicates, ints, invalids.
        ([100.0, 99.0, 98.0], [1.0, 2.0, 3.0]),
        ([100.0, 100.0, 100.0], [1.0, 2.0, 0.1]),
        ([100.0, 99.0], [1, 2]),
        ([100, 99], [1.0, 2.0]),
        ([100.0, 99.0, 98.0], [1.0, 0.0, 2.0]),
        ([100.0, -1.0, 98.0], [1.0, 2.0, 3.0]),
        ([100.0, 99.0], [1.0, 2.0, 3.0]),
        ([float("nan"), 99.0], [1.0, 2.0]),
        ([100.0, 99.0], [float("nan"), 2.0]),
        ([100.0, 99.0], [float("inf"), 2.0]),
    ]
    for prices, qtys in rnd_cases:
        assert _encode_book(_build_book(prices, qtys)) == _encode_book(
            _ref_build_book(list(prices), list(qtys))
        )

    rnd = __import__("random").Random(20261223)
    for case in range(200):
        n = rnd.randint(0, 60)
        prices: list[Any] = []
        qtys: list[Any] = []
        for _ in range(n):
            kind = rnd.randrange(12)
            if kind == 0:
                prices.append(None)
            elif kind == 1:
                prices.append(rnd.choice([0.0, -0.0, -1.5]))
            elif kind == 2:
                prices.append(float("nan"))
            elif kind == 3:
                prices.append(rnd.choice([100.0, 100.5, -2.0]))
            else:
                prices.append(round(rnd.uniform(50.0, 150.0), rnd.choice([0, 1, 2])))
            qkind = rnd.randrange(10)
            if qkind == 0:
                qtys.append(None)
            elif qkind == 1:
                qtys.append(rnd.choice([0.0, -0.0, -3.0]))
            elif qkind == 2:
                qtys.append(float("nan"))
            elif qkind == 3:
                qtys.append(rnd.choice([0.1, 0.2, 0.3, 1.0]))
            else:
                qtys.append(rnd.uniform(0.001, 20.0))
        if rnd.randrange(5) == 0:
            qtys = qtys[: rnd.randint(0, len(qtys))]
        assert _encode_book(_build_book(prices, qtys)) == _encode_book(
            _ref_build_book(list(prices), list(qtys))
        ), f"book case {case}"

    # Large book: same construction as full real books (unique positive floats).
    big_prices = [60_000.0 - i * 0.1 for i in range(4_000)]
    big_qtys = [rnd.uniform(0.001, 10.0) for _ in big_prices]
    assert _encode_book(_build_book(big_prices, big_qtys)) == _encode_book(
        _ref_build_book(list(big_prices), list(big_qtys))
    )


def test_detect_static_layering_matches_frozen_reference_on_boundaries_and_random_books():
    # Empty / below minimum / constant quantities / zero variance.
    cases: list[dict[float, float]] = [
        {},
        {100.0: 999.0},
        {100.0: 999.0, 99.0: 999.0},
        {100.0: 1.0, 99.0: 1.0, 98.0: 1.0},
        {100.0: 2.0, 99.0: 2.0, 98.0: 2.0},
        {100.0: 1.0, 99.0: 1.0, 98.0: 4.0, 97.0: 4.0, 96.0: 4.0},
        # Ties in longest run: earlier (higher for bid) run must win.
        {100.0: 5.0, 99.0: 5.0, 98.0: 0.1, 97.0: 5.0, 96.0: 5.0},
        # Negative / zero / non-finite directly passed to the function.
        {100.0: -1.0, 99.0: 2.0, 98.0: 3.0},
        {100.0: 0.0, 99.0: 0.0, 98.0: 0.0},
        {100.0: float("nan"), 99.0: 1.0, 98.0: 2.0},
        {100.0: float("inf"), 99.0: 1.0, 98.0: 2.0},
    ]

    # Exact threshold and exactly one ulp either side for quantities
    # [1, 1, 1, x] with x around 3.0 (threshold == 3.0 exactly at x=3.0).
    for steps in (0, 1, -1):
        x = _shift_ulp(3.0, steps)
        cases.append({100.0: 1.0, 99.0: 1.0, 98.0: 1.0, 97.0: x})
        # Same boundary on the ask sort direction.
        cases.append({100.0: x, 99.0: 1.0, 98.0: 1.0, 97.0: 1.0})

    # A fixture where the exact-rational mean threshold differs from the
    # fsum/n estimate by one ulp and three consecutive levels sit exactly at
    # the estimate's threshold (so an approximate decision flips a run).
    probe_bg = [
        float.fromhex("0x1.0b15a9fcc35ecp+6"),
        float.fromhex("0x1.9636711e093ffp+5"),
        float.fromhex("0x1.b65d9f2ffa1eep+2"),
        float.fromhex("0x1.24a10a43f8f19p+6"),
    ]
    probe_x = float.fromhex("0x1.8b1be3616048bp+8")
    probe_book = {
        100.0: probe_x,
        99.0: probe_x,
        98.0: probe_x,
        90.0: probe_bg[0],
        89.0: probe_bg[1],
        88.0: probe_bg[2],
        87.0: probe_bg[3],
    }
    cases.append(probe_book)
    cases.append({-p: q for p, q in probe_book.items()})

    for side in ("bid", "ask"):
        for book in cases:
            expected = _ref_detect_static_layering(dict(book), side)
            observed = _detect_static_layering(dict(book), side)
            assert _encode(observed) == _encode(expected), (
                side,
                _encode_book(book),
            )

    rnd = __import__("random").Random(20261223)
    for case in range(150):
        n = rnd.choice([0, 1, 2, 3, 4, 5, 8, 15, 40])
        book = _random_book(rnd, n, allow_duplicates=False)
        for side in ("bid", "ask"):
            expected = _ref_detect_static_layering(dict(book), side)
            observed = _detect_static_layering(dict(book), side)
            assert _encode(observed) == _encode(expected), (case, side)

    # Large real-shaped book (thousands of levels, a few qualifying runs).
    large = {
        60_000.0 - i * 0.1: (rnd.uniform(0.001, 2.0) if i not in (100, 101, 102) else 50.0)
        for i in range(4_000)
    }
    for side in ("bid", "ask"):
        expected = _ref_detect_static_layering(dict(large), side)
        observed = _detect_static_layering(dict(large), side)
        assert _encode(observed) == _encode(expected)


def test_detect_static_layering_fallback_covers_near_threshold_exactly():
    # The frozen reference itself places the probe exactly on / next to the
    # threshold; the optimized implementation must reproduce those decisions
    # bit-for-bit (this is the case a naive fsum/n average gets wrong).
    import statistics

    background = {90.0: 1.0, 89.0: 1.0, 88.0: 1.0}
    for side in ("bid", "ask"):
        for steps in (0, 1, -1):
            x = _shift_ulp(3.0, steps)
            book = {**background, 100.0: x}
            avg = statistics.mean(list(book.values()))
            threshold = avg * 2.0
            assert (x == threshold) or (
                x == _shift_ulp(threshold, 1) or x == _shift_ulp(threshold, -1)
            )
            expected = _ref_detect_static_layering(dict(book), side)
            observed = _detect_static_layering(dict(book), side)
            assert _encode(observed) == _encode(expected), (side, steps)

    probe_bg = [
        float.fromhex("0x1.0b15a9fcc35ecp+6"),
        float.fromhex("0x1.9636711e093ffp+5"),
        float.fromhex("0x1.b65d9f2ffa1eep+2"),
        float.fromhex("0x1.24a10a43f8f19p+6"),
    ]
    probe_x = float.fromhex("0x1.8b1be3616048bp+8")
    probe_book = {
        100.0: probe_x, 99.0: probe_x, 98.0: probe_x,
        90.0: probe_bg[0], 89.0: probe_bg[1],
        88.0: probe_bg[2], 87.0: probe_bg[3],
    }
    for side in ("bid", "ask"):
        expected = _ref_detect_static_layering(dict(probe_book), side)
        observed = _detect_static_layering(dict(probe_book), side)
        assert _encode(observed) == _encode(expected), side
        # Sanity: the exact threshold is one ulp above the naive estimate.
        avg = statistics.mean(list(probe_book.values()))
        assert probe_x < avg * 2.0


# ---------------------------------------------------------------------------
# Actor pipeline parity (values + state + publication record semantics)
# ---------------------------------------------------------------------------


def _block_state(history) -> list[Any]:
    return [
        _encode(
            {
                "side": block.side,
                "levels": list(block.levels),
                "qty": block.qty,
                "timestamp": block.timestamp,
            }
        )
        for block in history
    ]


def _actor_step_state(actor, writes, records) -> Any:
    return _encode(
        {
            "writes": list(writes),
            "last_publish_s": actor._last_publish_s,
            "history": _block_state(actor._block_history),
            "records": list(records),
        }
    )


def _assert_actor_parity(events, monkeypatch) -> None:
    original_record = layering_module.record_depth_publication

    prod_records: list[str] = []
    ref_records: list[str] = []

    def recording_wrapper(registry, actor_name):
        prod_records.append(actor_name)
        original_record(registry, actor_name)

    monkeypatch.setattr(layering_module, "record_depth_publication", recording_wrapper)

    prod_registry = _RecordingRegistry()
    ref_registry = _RecordingRegistry()
    prod_actor = LayeringActor(prod_registry)
    ref_actor = _RefLayeringActor(
        ref_registry, record_fn=lambda _registry: ref_records.append("LayeringActor")
    )

    for index, event in enumerate(events):
        prod_registry.writes.clear()
        ref_registry.writes.clear()
        prod_records.clear()
        ref_records.clear()

        prod_actor.on_data(event)
        ref_actor.on_data(event)

        prod_state = _actor_step_state(
            prod_actor, prod_registry.writes, prod_records
        )
        ref_state = _actor_step_state(ref_actor, ref_registry.writes, ref_records)
        assert prod_state == ref_state, f"actor parity mismatch at event {index}"


def test_actor_matches_frozen_reference_on_throttle_boundaries_and_flags(monkeypatch):
    block1 = {70_000.0: 1.0, 69_999.0: 1.0, 69_998.0: 1.0, 60_000.0: 0.01}
    block2 = {70_100.0: 1.05, 70_101.0: 1.05, 70_102.0: 1.05, 60_000.0: 0.01}
    empty: dict = {}
    events = [
        _snapshot(0, block1, empty),
        _snapshot(100, block1, empty),       # throttled (0.1s)
        _snapshot(499, block1, empty),       # throttled (0.499s)
        _snapshot(500, block2, empty),       # exact boundary publishes
        _snapshot(999, block2, empty),       # throttled
        _snapshot(1_000, block2, empty),     # publishes
        _snapshot(1_001, block2, empty, gap=True),
        _snapshot(1_100, block2, empty, no_data=True),
        _snapshot(1_200, block2, empty, gap=True, no_data=True),
        _snapshot(1_300, block2, empty, reseed=True),
        _snapshot(1_400, block1, empty),
        _snapshot(1_401, block1, empty, reseed=True),  # reseed bypasses throttle
        _snapshot(1_500, block1, empty),
        _snapshot(1_501, block2, empty, gap=True),
        _snapshot(2_000, block2, empty),
    ]
    _assert_actor_parity(events, monkeypatch)


def test_actor_matches_frozen_reference_on_randomized_stream(monkeypatch):
    import random

    rnd = random.Random(20261223)
    ts_ms = 0
    events: list[Any] = []
    for i in range(180):
        ts_ms += rnd.choice([0, 50, 100, 250, 499, 500, 501, 1_000, 61_000])
        if rnd.randrange(15) == 0:
            flags = {"reseed": True}
        else:
            flags = {
                "gap": rnd.randrange(18) == 0,
                "no_data": rnd.randrange(23) == 0,
            }
        bid_book = _random_book(rnd, rnd.randint(0, 12))
        ask_book = _random_book(rnd, rnd.randint(0, 12))
        events.append(_snapshot(ts_ms, bid_book, ask_book, **flags))
    # Long enough to exercise the 120s dynamic window and history cap.
    for i in range(60):
        ts_ms += rnd.choice([500, 1_000, 5_000, 30_000])
        bid_book = _random_book(rnd, rnd.randint(3, 18))
        ask_book = _random_book(rnd, rnd.randint(3, 18))
        events.append(_snapshot(ts_ms, bid_book, ask_book, gap=(i % 17 == 0)))
    events.append(object())
    _assert_actor_parity(events, monkeypatch)


def test_actor_record_depth_publication_semantics_unchanged():
    registry = _RecordingRegistry()
    actor = LayeringActor(registry)
    book = {100.0: 2.0, 99.0: 2.0, 98.0: 4.0}
    assert depth_publication_checkpoint(registry) == 0
    assert depth_actor_publication_sequences(registry) == {}

    # Valid publish records one publication.
    actor.on_data(_snapshot(1_000, book, {}))
    assert depth_publication_checkpoint(registry) == 1
    assert depth_actor_publication_sequences(registry) == {"LayeringActor": 1}

    # Throttled snapshot: no compute, no record.
    actor.on_data(_snapshot(1_100, book, {}))
    assert depth_publication_checkpoint(registry) == 1

    # Flagged snapshots publish degraded values but never record.
    actor.on_data(_snapshot(2_000, book, {}, gap=True))
    actor.on_data(_snapshot(3_000, book, {}, no_data=True))
    assert depth_publication_checkpoint(registry) == 1

    # Reseed publishes empty values and never records.
    actor.on_data(_snapshot(4_000, book, {}, reseed=True))
    assert depth_publication_checkpoint(registry) == 1

    # Non-snapshot data is ignored.
    actor.on_data(object())
    assert depth_publication_checkpoint(registry) == 1

    # Next valid publish records again with matching actor name.
    actor.on_data(_snapshot(5_000, book, {}))
    assert depth_publication_checkpoint(registry) == 2
    assert depth_actor_publication_sequences(registry) == {"LayeringActor": 2}
