"""Fixture evidence for the gap-aware L2 translator; not production certification."""
import backend_nautilus.backtest.l2_replay as replay
from backend_nautilus.backtest.l2_replay import L2Segment, index_segments, translate_l2_rows
import pytest


def _events(*rows):
    return list(translate_l2_rows(rows))


def test_checkpoint_seeds_absolute_deltas_and_same_timestamp_order():
    events = _events(
        {"kind": "checkpoint", "timestamp": 1, "last_u": 10, "bids": [[100, 2]], "asks": [[101, 1]]},
        {"kind": "diff", "timestamp": 2, "U": 11, "u": 11, "pu": 10, "bids": [[100, 3], [99, 1]], "asks": [[101, 0]]},
    )
    assert [(e.action, e.side, e.price, e.quantity) for e in events] == [
        ("CLEAR", None, None, None), ("ADD", "bid", 100.0, 2.0), ("ADD", "ask", 101.0, 1.0),
        ("UPDATE", "bid", 100.0, 3.0), ("ADD", "bid", 99.0, 1.0), ("DELETE", "ask", 101.0, 0.0),
    ]
    assert [e.ts_ns for e in events] == sorted(e.ts_ns for e in events)


def test_gap_clears_and_suppresses_until_a_later_checkpoint_reseeds():
    events = _events(
        {"kind": "checkpoint", "timestamp": 1, "last_u": 2, "bids": [[1, 1]], "asks": []},
        {"kind": "diff", "timestamp": 2, "U": 4, "u": 4, "pu": 3, "bids": [[1, 2]], "asks": []},
        {"kind": "diff", "timestamp": 3, "U": 5, "u": 5, "pu": 4, "bids": [[1, 3]], "asks": []},
        {"kind": "checkpoint", "timestamp": 4, "last_u": 9, "bids": [[2, 4]], "asks": []},
    )
    assert [(e.action, e.price) for e in events] == [("CLEAR", None), ("ADD", 1.0), ("CLEAR", None), ("CLEAR", None), ("ADD", 2.0)]


def test_first_pass_marks_short_continuous_segments_ineligible():
    rows = [{"kind": "checkpoint", "timestamp": 0, "last_u": 1}, {"kind": "diff", "timestamp": 5, "U": 2, "pu": 1, "u": 2}]
    assert list(index_segments(rows, warmup_ms=4, safety_margin_ms=2)) == [L2Segment(0, 5, False)]


def test_same_millisecond_uses_checkpoint_then_sequence_order():
    rows = [{"kind": "checkpoint", "timestamp": 7, "last_u": 1, "bids": [], "asks": []},
            {"kind": "diff", "timestamp": 7, "U": 2, "u": 2, "pu": 1, "bids": [[1, 1]], "asks": []}]
    events = _events(*rows)
    assert [(event.action, event.ts_ns) for event in events] == [("CLEAR", 7_000_000), ("ADD", 7_000_001)]


def test_timestamp_ordinal_resets_each_millisecond_and_fails_closed_on_overflow(monkeypatch):
    rows = [{"kind": "checkpoint", "timestamp": 7, "last_u": 1, "bids": [], "asks": []},
            {"kind": "diff", "timestamp": 7, "U": 2, "u": 2, "pu": 1, "bids": [[1, 1]], "asks": []},
            {"kind": "diff", "timestamp": 8, "U": 3, "u": 3, "pu": 2, "bids": [[1, 2]], "asks": []}]
    assert [event.ts_ns for event in _events(*rows)] == [7_000_000, 7_000_001, 8_000_000]
    monkeypatch.setattr(replay, "MAX_ORDINAL", 1)
    overflow = [rows[0], {"kind": "diff", "timestamp": 7, "U": 2, "u": 2, "pu": 1, "bids": [[1, 1], [2, 1]], "asks": []}]
    with pytest.raises(ValueError): _events(*overflow)
