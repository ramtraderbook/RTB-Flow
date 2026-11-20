"""T06: continuous raw-L2 replay == replay to cut -> checkpoint -> resume (no gap).

Uses the production gap-aware translator (`translate_l2_rows`) on a seeded
synthetic stream. The resumed run starts from a checkpoint built from the book
state at the cut, exactly as the recorder's periodic checkpoints seed the
reconstructor. Fixture evidence only, not production certification.
"""
from __future__ import annotations

import hashlib
import json
import random

import pytest

from backend_nautilus.backtest.l2_replay import translate_l2_rows


def _stream(seed: int = 7, n_diffs: int = 400):
    rng = random.Random(seed)
    prices = [100.0 + i for i in range(20)]
    checkpoint = {
        "kind": "checkpoint", "timestamp": 1_000, "last_u": 100,
        "bids": [[p, 1.0] for p in prices[:10]], "asks": [[p, 1.0] for p in prices[10:]],
    }
    diffs, u = [], 100
    for i in range(n_diffs):
        updates = {"bid": [], "ask": []}
        for _ in range(rng.randint(1, 4)):
            side = rng.choice(("bid", "ask"))
            band = prices[:10] if side == "bid" else prices[10:]
            qty = 0.0 if rng.random() < 0.25 else round(rng.uniform(0.1, 5.0), 3)
            updates[side].append([rng.choice(band), qty])
        diffs.append({"kind": "diff", "timestamp": 1_001 + i, "U": u + 1, "u": u + 1, "pu": u,
                      "bids": updates["bid"], "asks": updates["ask"]})
        u += 1
    return checkpoint, diffs


def _apply(rows):
    """Replay translator deltas into a book; snapshot the book after each diff timestamp."""
    book = {"bid": {}, "ask": {}}
    states: dict[int, str] = {}
    for delta in translate_l2_rows(rows):
        if delta.action == "CLEAR":
            book = {"bid": {}, "ask": {}}
        elif delta.action == "DELETE":
            book[delta.side].pop(delta.price, None)
        else:
            book[delta.side][delta.price] = delta.quantity
        states[delta.ts_ns // 1_000_000] = _digest(book)
    return book, states


def _digest(book) -> str:
    canonical = json.dumps({side: sorted(levels.items()) for side, levels in book.items()},
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _resume_checkpoint(book, last_diff):
    return {"kind": "checkpoint", "timestamp": last_diff["timestamp"], "last_u": last_diff["u"],
            "bids": [[p, q] for p, q in sorted(book["bid"].items())],
            "asks": [[p, q] for p, q in sorted(book["ask"].items())]}


@pytest.mark.parametrize("cut", [1, 137, 399])
def test_continuous_replay_equals_checkpoint_resume(cut):
    checkpoint, diffs = _stream()
    full_book, full_states = _apply([checkpoint, *diffs])

    head_book, _ = _apply([checkpoint, *diffs[:cut]])
    resumed_book, resumed_states = _apply([_resume_checkpoint(head_book, diffs[cut - 1]), *diffs[cut:]])

    assert _digest(resumed_book) == _digest(full_book)
    assert full_book["bid"] and full_book["ask"]  # non-trivial final state
    # Every post-cut diff timestamp yields the same book (event-level equivalence).
    for diff in diffs[cut:]:
        ts = diff["timestamp"]
        assert resumed_states[ts] == full_states[ts], ts


def test_resume_with_wrong_sequence_is_not_silently_equivalent():
    """Negative control: a checkpoint whose last_u breaks pu continuity must CLEAR, not match."""
    checkpoint, diffs = _stream()
    full_book, _ = _apply([checkpoint, *diffs])
    head_book, _ = _apply([checkpoint, *diffs[:137]])
    bad = dict(_resume_checkpoint(head_book, diffs[136]), last_u=diffs[136]["u"] - 1)
    resumed_book, _ = _apply([bad, *diffs[137:]])
    assert resumed_book == {"bid": {}, "ask": {}}
    assert _digest(resumed_book) != _digest(full_book)


def test_replay_is_deterministic():
    checkpoint, diffs = _stream()
    assert _apply([checkpoint, *diffs]) == _apply([checkpoint, *diffs])
