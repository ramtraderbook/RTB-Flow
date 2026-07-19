"""`_detect_static_layering` boundary coverage (JD round1 fix, WARNING 9 —
`sdd/nautilus-l2-depth-feed-layering-pilot/jd-fix-round1-loader`).

The port in `backend_nautilus/indicators/depth/layering_actor.py` is
VERBATIM from legacy `LayeringDetector._detect_static_layering`
(`backend/indicators/depth/layering.py`) — no logic change. But before this
fix round, no test exercised the function's own DECISION BOUNDARIES:

  (a) an all-equal-qty book — `avg_qty == q` for every level, so
      `threshold = avg_qty * 2 == 2q` and no single level can ever reach the
      threshold (`q < 2q`) — the function must report "nothing qualifies",
      not raise/misbehave on a book with zero variance.
  (b) a book with fewer than `LAYERING_MIN_LEVELS` (3) levels — the function
      must short-circuit BEFORE computing `avg_qty`/threshold at all (a
      1-level or 2-level book has no well-defined "average" the legacy
      threshold logic was designed around).
  (c) a crossed/locked book — bid and ask sides sharing (or crossing) the
      SAME price levels. `_detect_static_layering` operates on a single
      side's `dict[float, float]` in isolation (sort direction flips per
      side; no bid/ask cross-referencing anywhere in the function), so a
      crossed L2 book (a real possibility mid-reconstruction, distinct from
      the `gap`/`no_data` flags which the caller — `LayeringActor.on_data`
      — already guards) must not corrupt or cross-contaminate either side's
      independent detection.

These tests run the current VERBATIM logic as-is: per the fix-round
instructions, they are expected to PASS (the port is correct) — a FAILURE
here would mean a real, previously-undetected bug in the verbatim port,
which would then need to be reported (NOT silently patched by this fix
unit, since layering_actor.py logic edits were explicitly out of scope for
this WARNING).
"""
from __future__ import annotations

from backend_nautilus.indicators.depth.layering_actor import (
    LAYERING_MIN_LEVELS,
    _detect_static_layering,
)

# Low-qty background levels, disjoint from every spike price used below —
# keeps `avg_qty` low enough that a real spike can cross `avg_qty * 2`
# (same idiom as test_layering_determinism.py's `_BG_BID_PRICES`/`_BG_QTY`).
_BACKGROUND = {50.0 + i * 0.5: 0.01 for i in range(10)}


class TestAllEqualQtyBook:
    """(a) avg_qty == q for every level -> threshold == 2q -> nothing can
    ever qualify (q < 2q always, for any positive q)."""

    def test_all_equal_qty_bid_book_never_qualifies(self):
        book = {100.0 + i: 1.0 for i in range(5)}
        result = _detect_static_layering(book, "bid")
        assert result == (False, [], 0.0)

    def test_all_equal_qty_ask_book_never_qualifies(self):
        book = {100.0 + i: 1.0 for i in range(5)}
        result = _detect_static_layering(book, "ask")
        assert result == (False, [], 0.0)

    def test_all_equal_qty_book_at_exactly_min_levels_never_qualifies(self):
        """Same zero-variance property at the smallest book size that still
        clears LAYERING_MIN_LEVELS (3) — the size boundary and the
        equal-qty boundary are independent conditions; this proves the
        equal-qty short-circuit holds even when (b)'s size gate would
        otherwise pass."""
        book = {100.0: 2.0, 99.0: 2.0, 98.0: 2.0}
        assert len(book) == LAYERING_MIN_LEVELS
        result = _detect_static_layering(book, "bid")
        assert result == (False, [], 0.0)


class TestBelowMinLevelsBook:
    """(b) len(book) < LAYERING_MIN_LEVELS (3) -> short-circuit BEFORE
    computing avg_qty/threshold at all — even a book whose one/two levels
    have huge, wildly-different quantities (which WOULD trivially "qualify"
    under the >=3-consecutive-run logic if the size gate were skipped)."""

    def test_single_level_book_never_qualifies(self):
        book = {100.0: 999.0}
        assert len(book) == 1 < LAYERING_MIN_LEVELS
        result = _detect_static_layering(book, "bid")
        assert result == (False, [], 0.0)

    def test_two_level_book_never_qualifies(self):
        book = {100.0: 999.0, 99.0: 999.0}
        assert len(book) == 2 < LAYERING_MIN_LEVELS
        result = _detect_static_layering(book, "ask")
        assert result == (False, [], 0.0)

    def test_empty_book_never_qualifies(self):
        result = _detect_static_layering({}, "bid")
        assert result == (False, [], 0.0)


class TestCrossedOrLockedBook:
    """(c) bid/ask sides sharing or crossing the SAME price levels —
    `_detect_static_layering` runs on one side's dict in total isolation
    (no bid/ask cross-reference anywhere in the function), so a crossed or
    fully-locked book must not corrupt either side's independent result."""

    def test_fully_locked_book_both_sides_detect_independently(self):
        """Worst case: bid and ask spikes sit at the EXACT SAME price
        levels (fully locked, e.g. a torn/mid-reconstruction book) — each
        side must still detect its own qualifying run, correctly sorted
        for its own direction, unaffected by the other side's dict."""
        bid_book = {**_BACKGROUND, 100.0: 1.0, 99.0: 1.0, 98.0: 1.0}
        ask_book = {**_BACKGROUND, 98.0: 1.0, 99.0: 1.0, 100.0: 1.0}

        bid_result = _detect_static_layering(bid_book, "bid")
        ask_result = _detect_static_layering(ask_book, "ask")

        assert bid_result == (True, [100.0, 99.0, 98.0], 3.0)
        assert ask_result == (True, [98.0, 99.0, 100.0], 3.0)

    def test_crossed_book_bid_above_ask_still_detects_correctly(self):
        """A crossed book (best bid > best ask, e.g. a genuinely crossed L2
        snapshot) — bid spike prices are numerically HIGHER than the ask
        spike prices they "cross". Still must not corrupt either side's
        independent, correctly-sorted result."""
        bid_book = {**_BACKGROUND, 200.0: 1.0, 199.0: 1.0, 198.0: 1.0}
        ask_book = {**_BACKGROUND, 60.0: 1.0, 61.0: 1.0, 62.0: 1.0}

        bid_result = _detect_static_layering(bid_book, "bid")
        ask_result = _detect_static_layering(ask_book, "ask")

        assert bid_result == (True, [200.0, 199.0, 198.0], 3.0)
        assert ask_result == (True, [60.0, 61.0, 62.0], 3.0)

    def test_mutating_one_side_result_never_affects_the_other_sides_book(self):
        """Defensive isolation check: `_detect_static_layering` must not
        share/alias any mutable state between two independent calls on
        different dicts (e.g. no shared module-level cache) — mutating the
        returned `best_run` list of one call must not change the other."""
        bid_book = {**_BACKGROUND, 100.0: 1.0, 99.0: 1.0, 98.0: 1.0}
        ask_book = {**_BACKGROUND, 98.0: 1.0, 99.0: 1.0, 100.0: 1.0}

        _, bid_levels, _ = _detect_static_layering(bid_book, "bid")
        _, ask_levels, _ = _detect_static_layering(ask_book, "ask")

        bid_levels.append(999.0)
        assert ask_levels == [98.0, 99.0, 100.0], (
            "mutating the bid-side result levels leaked into the ask-side "
            "result — implies shared/aliased state between independent calls"
        )
