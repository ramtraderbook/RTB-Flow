"""Deterministic inputs at the alignment boundary (no transport or disk)."""
from backend.engine.depth_alignment import DepthAlignment
from backend.engine.dom import DOMProcessor


def frame(first, last, prev, bids=(), *, ts=None):
    return {"source_generation": 1, "first_update_id": first, "final_update_id": last,
            "prev_final_update_id": prev, "timestamp": last if ts is None else ts,
            "bids": bids, "asks": ()}


def test_rest_before_bridge_and_duplicate_cannot_change_active_chain():
    dom = DOMProcessor()
    seen = []
    owner = DepthAlignment(dom, lambda d, seed: seen.append((d["final_update_id"], seed)))
    owner.on_depth(frame(8, 9, 7))
    ticket = owner.request_ticket
    owner.complete(ticket, (11, {100: 1}, {101: 2}))
    assert not dom.is_book_valid() and seen == []
    owner.on_depth(frame(10, 11, 9))  # equality is a valid Futures bridge
    owner.on_depth(frame(12, 12, 11, [(90, 8)]))
    owner.on_depth(frame(12, 12, 11, [(90, 99)]))
    owner.complete(ticket, (1000, {120: 99}, {121: 99}))
    assert owner.request_ticket is None
    assert seen == [(11, True), (12, False)]
    assert dom.copy_book_raw()["bids"] == {100: 1, 90: 8}


def test_snapshot_that_misses_the_first_buffered_range_cannot_seed():
    dom = DOMProcessor()
    seen = []
    owner = DepthAlignment(dom, lambda d, seed: seen.append((d["final_update_id"], seed)))
    owner.on_depth(frame(10, 11, 9))
    owner.complete(owner.request_ticket, (9, {100: 9}, {101: 9}))
    assert not dom.is_book_valid() and seen == []
    owner.complete(owner.request_ticket, (10, {100: 1}, {101: 2}))
    assert seen == [(11, True)]
    assert dom.copy_book_raw()["bids"] == {100: 1}


def test_level_limit_cuts_capture_instead_of_silently_trimming_levels():
    dom = DOMProcessor()
    seen = []
    owner = DepthAlignment(dom, lambda d, seed: seen.append((d["final_update_id"], seed)), level_limit=3)
    owner.on_depth(frame(10, 11, 9, [(90, 7)]))
    owner.complete(owner.request_ticket, (10, {100: 1}, {101: 2}))
    assert dom.copy_book_raw()["bids"] == {100: 1, 90: 7}
    owner.on_depth(frame(12, 12, 11, [(80, 5)]))
    assert not dom.is_book_valid()
    assert seen == [(11, True)]
    owner.on_depth(frame(13, 14, 12))
    owner.complete(owner.request_ticket, (13, {100: 4}, {101: 5}))
    assert seen == [(11, True), (14, True)]
    assert dom.copy_book_raw()["bids"] == {100: 4}
