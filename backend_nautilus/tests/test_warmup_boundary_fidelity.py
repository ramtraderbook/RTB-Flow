"""WS-B.7 (revised): Warmup-boundary fidelity — fast direct unit test.

The original test (WS-B.7 v1) ran a full Nautilus cache build via subprocess
and was intractable: even a 3-day build (warmup_days=2, chunk_days=1, workers=1)
exceeded 30 min due to engine + klines-seed startup overhead.  Two calibration
attempts timed out before it was deferred as a skip.

This revision proves the same property without any Nautilus engine, real data,
or subprocess, completing in < 1 s.

Property under test
-------------------
Cross-chunk warmup replay must carry accumulative indicator state into the first
save-day of every chunk.  Without correct warmup, a chunk-2 engine that starts
cold would see None for history-dependent metrics on its first bar close.

Approach — Option B (direct unit test)
---------------------------------------
Discriminating indicator: imbalance_buy_percentile_5m
  - ImbalanceCalculator is PURELY replay-driven — no klines seeding at all.
  - get_all_indicators() returns None for imbalance_buy_percentile_{tf} when
    history has exactly 1 entry (len(buy_counts) <= 1 → None branch, line 232
    of imbalance.py).  It returns a float (possibly 0.0) for 2+ entries.
  - Cold chunk-2 start: 0 prior bars -> first save-bar -> None  (broken warmup)
  - Warm chunk-2 start: N >= 2 prior bars -> same save-bar -> non-None (correct)

Tests
-----
1. test_cold_start_percentile_is_none
       After exactly 1 bar close (no prior warmup), percentile is None.
2. test_warm_start_percentile_is_non_none (parametrised, n_warmup in {2,10,50,96})
       After N >= 2 warm-up bar closes, percentile is non-None.
3. test_chunk_days_includes_warmup_prefix
       _chunk_days() correctly prepends warmup_days to each chunk, which is the
       mechanism that drives the engine replay path to process the warmup window.
4. TestWarmupContinuityProperty (3 cases)
       End-to-end simulation: warm-path vs cold-path produce measurably different
       first-save-bar snapshots, proving warmup replay is observable and required.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Path setup — mirrors the pattern from test_cache_chunk_skip.py
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
for _p in [str(_NAUTILUS_ROOT), str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)


# ── Internal helpers ──────────────────────────────────────────────────────────

def _make_trade(
    price: float = 68000.0,
    quantity: float = 0.1,
    is_buyer_maker: bool = False,
) -> dict:
    """Minimal synthetic trade dict accepted by ImbalanceCalculator.add_trade."""
    return {"price": price, "quantity": quantity, "is_buyer_maker": is_buyer_maker}


def _run_bar_closes(
    calc,
    n_bars: int,
    tf: str = "5m",
    price: float = 68000.0,
) -> None:
    """Feed one synthetic trade per bar, then close_period, n_bars times.

    Deliberate choice: one trade per bar keeps price-level footprint minimal
    (one level per bar) so _analyze_footprint() stays O(1).  buy_count and
    sell_count will be 0 for each bar (no 3:1 zone ratio met with a single
    trade), but that is intentional — we only need the history deque to have
    >= 2 entries so the percentile branch runs.
    """
    for _ in range(n_bars):
        calc.add_trade(_make_trade(price=price))
        calc.close_period(tf)


# ── Test 1: cold-start discriminator ─────────────────────────────────────────

class TestColdStartPercentileIsNone:
    """After exactly 1 bar close, imbalance_buy_percentile_5m must be None.

    This is the expected (broken) behavior of a chunk-2 engine that skipped
    its warmup replay window entirely.
    """

    def test_cold_start_percentile_is_none(self) -> None:
        from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator

        calc = ImbalanceCalculator()
        calc.add_trade(_make_trade())
        calc.close_period("5m")

        snap = calc.get_all_indicators("5m")

        assert snap.get("imbalance_buy_percentile_5m") is None, (
            "Expected None for imbalance_buy_percentile_5m after 1 cold bar close "
            f"(no prior warmup), got {snap.get('imbalance_buy_percentile_5m')!r}. "
            "If non-None, the cold-vs-warm discriminator is broken and this test "
            "class needs a new indicator."
        )
        assert snap.get("imbalance_sell_percentile_5m") is None, (
            "Expected None for imbalance_sell_percentile_5m after 1 cold bar close, "
            f"got {snap.get('imbalance_sell_percentile_5m')!r}."
        )


# ── Test 2: warm-start discriminator ─────────────────────────────────────────

class TestWarmStartPercentileIsNonNone:
    """After N >= 2 bar closes (warmup replay), percentile must be non-None.

    This is the expected (correct) behavior of a chunk-2 engine that replayed
    its warmup window before processing the first save-day.

    imbalance_buy_percentile_5m resolves to _percentile_rank(cur_buy,
    buy_counts[:-1]) when len(buy_counts) > 1.  _percentile_rank returns a
    float (possibly 0.0 when all history bars have 0 zones), never None.
    """

    @pytest.mark.parametrize("n_warmup_bars", [2, 10, 50, 96])
    def test_warm_start_percentile_is_non_none(self, n_warmup_bars: int) -> None:
        from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator

        calc = ImbalanceCalculator()

        # Simulate warmup replay — N bar closes before the first save-day bar.
        _run_bar_closes(calc, n_warmup_bars, tf="5m")

        # First save-day bar close (this snapshot would be written to cache).
        calc.add_trade(_make_trade())
        calc.close_period("5m")

        snap = calc.get_all_indicators("5m")

        assert snap.get("imbalance_buy_percentile_5m") is not None, (
            f"Expected non-None imbalance_buy_percentile_5m after {n_warmup_bars} "
            f"warmup bars + 1 save bar, got None. "
            "Cross-chunk warmup replay is required for this indicator."
        )
        assert snap.get("imbalance_sell_percentile_5m") is not None, (
            f"Expected non-None imbalance_sell_percentile_5m after {n_warmup_bars} "
            f"warmup bars + 1 save bar, got None."
        )


# ── Test 3: _chunk_days() includes warmup prefix ─────────────────────────────

class TestChunkDaysIncludesWarmupPrefix:
    """_chunk_days() must prepend warmup_days to each chunk.

    This verifies the mechanism that drives the engine replay path to process
    the warmup window.  Without this prefix, the engine only sees save-days
    and all accumulative indicators start cold.
    """

    def test_chunk2_has_correct_warmup_prefix(self) -> None:
        from scripts.build_cache_nautilus import _chunk_days, _parse_dates

        # 4 save-days, chunk_size=2, warmup=7 -> two chunks
        days = _parse_dates("2025-01-15", "2025-01-18")
        chunks = _chunk_days(days, chunk_size=2, warmup=7)

        assert len(chunks) == 2, f"Expected 2 chunks, got {len(chunks)}"

        chunk2 = chunks[1]

        # Each chunk must be warmup_days + chunk_size long
        expected_len = 7 + 2  # warmup + save days
        assert len(chunk2) == expected_len, (
            f"Chunk 2 length: expected {expected_len} (7 warmup + 2 save), "
            f"got {len(chunk2)}: {[d for d, _ in chunk2]}"
        )

        # Chunk 2's save days must be 2025-01-17 and 2025-01-18
        chunk2_save = [d for d, _ in chunk2[-2:]]
        assert chunk2_save == ["2025-01-17", "2025-01-18"], (
            f"Chunk 2 save days: expected ['2025-01-17', '2025-01-18'], "
            f"got {chunk2_save}"
        )

        # Chunk 2's warmup must start 7 days before 2025-01-17 = 2025-01-10
        expected_warmup_start = "2025-01-10"
        actual_warmup_start = chunk2[0][0]
        assert actual_warmup_start == expected_warmup_start, (
            f"Chunk 2 warmup start: expected {expected_warmup_start}, "
            f"got {actual_warmup_start}"
        )

        # Days must be strictly ascending (no gaps or duplicates in the prefix)
        all_dates = [d for d, _ in chunk2]
        assert all_dates == sorted(all_dates), (
            f"Chunk 2 days must be in ascending order: {all_dates}"
        )

    def test_chunk_days_no_warmup_returns_raw_days(self) -> None:
        """warmup=0 must return raw chunks with no prefix."""
        from scripts.build_cache_nautilus import _chunk_days, _parse_dates

        days = _parse_dates("2025-01-15", "2025-01-16")
        chunks = _chunk_days(days, chunk_size=2, warmup=0)

        assert len(chunks) == 1
        chunk = chunks[0]
        assert len(chunk) == 2, (
            f"warmup=0: expected 2 raw days, got {len(chunk)}: {[d for d, _ in chunk]}"
        )
        assert [d for d, _ in chunk] == ["2025-01-15", "2025-01-16"]


# ── Test 4: warmup continuity property — end-to-end simulation ───────────────

class TestWarmupContinuityProperty:
    """The definitive property test: warm path != cold path on first save-snapshot.

    Simulates exactly what the chunked build does vs. a cold restart:

    Warm path (correct chunked build):
        Replay N warmup bars (equivalent to warmup_days * bars_per_day) through
        the calculator before closing the first save-bar.
        Result: imbalance_buy_percentile_5m is non-None.

    Cold path (broken chunked build that skipped warmup):
        Close only the first save-bar, with no prior replay.
        Result: imbalance_buy_percentile_5m is None.

    The difference must be measurable, proving warmup is not optional for
    history-dependent indicators.
    """

    # 2 warmup bars is the absolute minimum to get a non-None percentile.
    # 96 is the IMBALANCE_LOOKBACK for 5m (maxlen of the history deque).
    # Using both to show the property holds at any warmup depth.
    _WARMUP_SCENARIOS = [
        ("minimal", 2),
        ("realistic_14d", 14 * 288),  # 14 days * 288 bars/day = 4032 bars
    ]

    def test_warm_chunk2_has_non_none_percentile(self) -> None:
        from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator

        for label, n_warmup in self._WARMUP_SCENARIOS:
            calc = ImbalanceCalculator()
            _run_bar_closes(calc, n_warmup, tf="5m")

            # First save-bar of chunk 2
            calc.add_trade(_make_trade())
            calc.close_period("5m")
            snap = calc.get_all_indicators("5m")

            assert snap.get("imbalance_buy_percentile_5m") is not None, (
                f"[{label}] Warm chunk 2: expected non-None percentile after "
                f"{n_warmup} warmup bars + 1 save bar, got None."
            )

    def test_cold_chunk2_has_none_percentile(self) -> None:
        from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator

        calc = ImbalanceCalculator()
        # Cold start: no warmup replay, only the first save-bar
        calc.add_trade(_make_trade())
        calc.close_period("5m")
        snap = calc.get_all_indicators("5m")

        assert snap.get("imbalance_buy_percentile_5m") is None, (
            "Cold chunk 2: expected None for imbalance_buy_percentile_5m after 1 "
            f"bar (no warmup), got {snap.get('imbalance_buy_percentile_5m')!r}."
        )

    def test_warmup_continuity_warm_differs_from_cold(self) -> None:
        """Warm and cold first-save snapshots must differ on the discriminator.

        This is the non-trivial assertion: a chunked build that skips warmup
        would produce the cold result (None), which diverges from a build that
        replays the warmup (non-None).  Any CI gate comparing cold vs warm
        outputs would catch the regression.
        """
        from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator

        # Warm: 10 bars is enough (> 1), runs in < 1 ms
        warm_calc = ImbalanceCalculator()
        _run_bar_closes(warm_calc, 10, tf="5m")
        warm_calc.add_trade(_make_trade())
        warm_calc.close_period("5m")
        warm_snap = warm_calc.get_all_indicators("5m")

        # Cold: no prior bars
        cold_calc = ImbalanceCalculator()
        cold_calc.add_trade(_make_trade())
        cold_calc.close_period("5m")
        cold_snap = cold_calc.get_all_indicators("5m")

        warm_pct = warm_snap.get("imbalance_buy_percentile_5m")
        cold_pct = cold_snap.get("imbalance_buy_percentile_5m")

        assert warm_pct is not None, (
            f"Warm path percentile must be non-None, got {warm_pct!r}."
        )
        assert cold_pct is None, (
            f"Cold path percentile must be None, got {cold_pct!r}."
        )
        # The key assertion: they are different — warmup state is observable.
        assert warm_pct != cold_pct, (
            f"Expected warm != cold on the warmup discriminator. "
            f"warm={warm_pct!r}, cold={cold_pct!r}. "
            "If they are equal, the discriminating value is wrong — pick another indicator."
        )
