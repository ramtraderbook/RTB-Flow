"""Forensic audit follow-up — OHLCV edge cases (General 3.0, OHLCVCalculator).

The audit found `backend_nautilus/indicators/general/ohlcv.py` TRUSTWORTHY
(no CRITICAL/HIGH/MEDIUM findings; the `ohlcv_close`-from-`bar.close` fix is
intact, byte-identical across engines, sim-time clean). These tests close
three SMALL coverage gaps identified during the audit — they do NOT change
any calculator logic, only pin existing behavior:

1. test_doji_zero_range_bar_stays_finite_and_consistent (T1)
       All trades in a period at the SAME price (doji / zero-range bar).
       Confirms open==high==low==close==P, volume==sum(qty), and nothing
       produces inf/nan. There is no division anywhere in OHLCVCalculator.update
       (see ohlcv.py:24-31), so this is a LOCK confirming that invariant stays
       true for the degenerate all-equal-price case, not a bug hunt.

2. test_empty_period_produces_no_bar_in_calculator_or_bars_from_df (T2)
       A gap where trades skip a full period (period N -> N+2, period N+1 has
       zero trades). Pins the documented "no synthetic empty bar" contract:
       neither OHLCVCalculator (tick-driven, never creates a bar it never saw
       a tick for) nor bars_from_df (pandas groupby("period_start") — no
       tick means no group means no row means no Bar) ever emits a bar for
       the empty period. Both code paths are asserted to agree.

3. test_per_tick_boundary_key_reflects_in_progress_bar_not_just_closed_bar (T3 / LOW-1)
       Landmine: the per-tick `ohlcv_{tf}_high/low/close` keys reflect the
       IN-PROGRESS bar. A tick whose timestamp lands EXACTLY on a period
       boundary rolls the bar forward *inside the same `update()` call* that
       processes it (ohlcv.py:69-72, `ps > bar.period_start_ms`) — so the
       per-tick keys momentarily hold the NEW bar N+1's single-tick value,
       NOT bar N's just-closed high/low/close. No production consumer reads
       these keys for the just-closed bar (the strategy reads `bar.high/low/
       close` from the Nautilus `Bar` event in `on_bar`, and `ohlcv_close` is
       published separately from `bar.close` — see ohlcv_actor.py:124-153 and
       test_ohlcv_close_source_fix.py). This test pins the landmine
       explicitly with concrete numbers so a future refactor that changes
       this timing is caught, not silently shipped.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_ohlcv_calculator_edge_cases.py -v
"""
from __future__ import annotations

import math

import pandas as pd
import pytest
from nautilus_trader.model.enums import BarAggregation

from backend_nautilus.data.catalog_helpers import BAR_SPECS, bars_from_df, make_instrument
from backend_nautilus.indicators.general.ohlcv import OHLCVCalculator

_5M_DURATION_S = 300
_5M_DURATION_MS = _5M_DURATION_S * 1000  # 300_000


# ---------------------------------------------------------------------------
# T1 — doji / zero-range bar
# ---------------------------------------------------------------------------


class TestDojiZeroRangeBar:
    def test_doji_zero_range_bar_stays_finite_and_consistent(self) -> None:
        """All trades in one 5m period at the SAME price P (a doji).

        Setup: period 0 = [0, 300_000)ms. Feed 3 ticks at price=68_000.0,
        quantities 0.1 / 0.2 / 0.05 (sum = 0.35). Then a tick in period 1
        (ts=300_000) to close period 0's bar and push it into history.

        Expected (hand-computed): open==high==low==close==68_000.0 (no
        division anywhere in OHLCVCalculator.update — see ohlcv.py:24-31 —
        so a doji cannot introduce inf/nan; this test locks that invariant),
        volume == round(0.1 + 0.2 + 0.05, 4) == 0.35.
        """
        calc = OHLCVCalculator()
        price = 68_000.0
        qtys = [0.1, 0.2, 0.05]

        for i, qty in enumerate(qtys):
            trade = {"timestamp": 1_000 * (i + 1), "price": price, "quantity": qty}
            calc.update(trade)

        # Boundary tick in period 1 closes period 0's bar into history.
        calc.update({"timestamp": _5M_DURATION_MS, "price": 70_000.0, "quantity": 1.0})

        history = calc.get_history("5m")
        assert len(history) == 1, f"Expected 1 closed bar, got {len(history)}"
        closed = history[0]

        expected_volume = round(sum(qtys), 4)

        assert closed["open"] == price
        assert closed["high"] == price
        assert closed["low"] == price
        assert closed["close"] == price
        assert closed["open"] == closed["high"] == closed["low"] == closed["close"], (
            "Doji bar must have open==high==low==close for a zero-range period"
        )
        assert closed["volume"] == pytest.approx(expected_volume), (
            f"Expected volume={expected_volume}, got {closed['volume']}"
        )
        assert closed["trade_count"] == len(qtys)

        # Explicit finite check — confirms the "no division anywhere" claim
        # empirically, not just by code reading.
        for key in ("open", "high", "low", "close", "volume"):
            value = closed[key]
            assert math.isfinite(value), f"closed[{key!r}]={value!r} is not finite"


# ---------------------------------------------------------------------------
# T2 — empty period (gap) produces no bar
# ---------------------------------------------------------------------------


class TestEmptyPeriodProducesNoBar:
    def test_empty_period_produces_no_bar_in_calculator_or_bars_from_df(self) -> None:
        """Trades skip a full 5m period: period 0 has a trade, period 1 has
        ZERO trades, period 2 has a trade.

        period_start_ms(ts, 300s) = (ts // 1000 // 300) * 300 * 1000:
          tick A: ts=1_000        -> period_start = 0        (period 0)
          tick B: ts=601_000      -> period_start = 600_000  (period 2)
        Period 1 = [300_000, 600_000)ms never receives a tick.

        Expected (documented contract, pinned here): NEITHER code path
        synthesizes a bar for period 1.
          - OHLCVCalculator: tick-driven, only rolls a NEW bar into
            existence when a tick arrives for it (ohlcv.py:67-72) — there is
            no timer/scheduler creating bars for periods with no ticks.
            History after both ticks == [bar for period 0] (period 1 never
            existed, period 2's bar is still open/in-progress).
          - bars_from_df: groups by `period_start` via pandas groupby
            (catalog_helpers.py:140-141) — a period with 0 rows produces 0
            groups, hence 0 Bar rows. Output bars jump from period_start=0
            directly to period_start=600_000, with no period_start=300_000
            entry.
        """
        # --- OHLCVCalculator side ---
        calc = OHLCVCalculator()
        calc.update({"timestamp": 1_000, "price": 100.0, "quantity": 1.0})
        calc.update({"timestamp": 601_000, "price": 105.0, "quantity": 1.0})

        history = calc.get_history("5m")
        period_starts_calc = [bar["period_start_ms"] for bar in history]
        assert period_starts_calc == [0], (
            f"Expected only period_start=0 in history (period 1 never "
            f"synthesized), got {period_starts_calc}"
        )
        # The in-progress bar (period 2, ps=600_000) is NOT yet in history —
        # confirm it exists as the open bar and its ps confirms the jump.
        current_bar = calc._bars["5m"]
        assert current_bar is not None
        assert current_bar.period_start_ms == 600_000, (
            "Current open bar should be period_start=600_000 (period 2) — "
            "period 1 (300_000) was skipped entirely, not synthesized as a "
            "zero-trade bar first."
        )

        # --- bars_from_df side ---
        df = pd.DataFrame(
            {
                "timestamp": [1_000, 601_000],
                "price": [100.0, 105.0],
                "quantity": [1.0, 1.0],
            }
        )
        instrument = make_instrument()
        bars = bars_from_df(df, instrument)

        dur_ms_5m = BAR_SPECS["5m"][0]
        assert dur_ms_5m == _5M_DURATION_MS

        # Filter to the 5-MINUTE bar_type ONLY (bars_from_df emits one Bar
        # per BAR_SPECS entry — 5m/15m/1h/4h/1D all from this same 2-row df —
        # so we must not conflate tfs). bar_type equality checks are brittle
        # across Nautilus versions, so filter by (step, aggregation) on the
        # spec instead.
        bars_5m = [
            b for b in bars
            if b.bar_type.spec.step == 5 and b.bar_type.spec.aggregation == BarAggregation.MINUTE
        ]
        assert bars_5m, "No 5m bars found in bars_from_df output — test setup broken"

        # Reconstruct EVERY 5m bar's period_start from ts_event (stamped at
        # period-END: period_start = ts_event/1e6 - dur_ms). Do NOT pre-filter
        # to {0, 600_000} before building this set — that would silently
        # exclude a synthesized period_start=300_000 bar by construction,
        # making the assertion below vacuous against exactly the mutant this
        # test exists to catch (a `bars_from_df` that forward-fills empty
        # periods with a synthetic bar).
        period_starts_bfd = sorted({
            int(b.ts_event // 1_000_000) - dur_ms_5m
            for b in bars_5m
        })
        assert 300_000 not in period_starts_bfd, (
            "bars_from_df synthesized a bar for the EMPTY period 1 "
            "(period_start=300_000) — periods with zero trades must produce "
            "zero groups/rows, never a forward-filled empty bar."
        )
        assert period_starts_bfd == [0, 600_000], (
            f"Expected bars_from_df to emit exactly period_start in "
            f"{{0, 600_000}} for 5m (period 1 = 300_000 skipped, no "
            f"synthetic empty bar), got {period_starts_bfd}"
        )

        # Cross-check: calculator's closed history and bars_from_df AGREE on
        # which periods produced a bar (both skip period 1).
        assert period_starts_calc == [
            ps for ps in period_starts_bfd if ps == 0
        ], "Calculator history and bars_from_df disagree on which periods closed"


# ---------------------------------------------------------------------------
# T3 (LOW-1) — per-tick key at boundary reflects in-progress bar, not just-closed
# ---------------------------------------------------------------------------


class TestPerTickBoundaryKeySemantics:
    def test_per_tick_boundary_key_reflects_in_progress_bar_not_just_closed_bar(
        self,
    ) -> None:
        """LANDMINE PIN: the per-tick `ohlcv_5m_high` key at a boundary-aligned
        tick reflects the NEW in-progress bar N+1, NOT the just-closed bar N.

        Setup (period 0 = [0, 300_000)ms):
          tick 1: ts=1_000,   price=100.0  -> bar0 open=high=low=close=100.0
          tick 2: ts=2_000,   price=105.0  -> bar0 high=105.0, close=105.0
          tick 3: ts=3_000,   price=98.0   -> bar0 high=105.0 (unchanged),
                                               low=98.0, close=98.0
          => bar0 (period 0, about to close): open=100.0 high=105.0 low=98.0
             close=98.0

          tick 4 (BOUNDARY tick): ts=300_000 (exactly period 1's start),
          price=50_000.0 (deliberately an extreme outlier so any confusion
          between bar0 and bar1 is unmissable).

        period_start_ms(300_000, 300) = (300_000//1000//300)*300*1000
                                       = (300//300)*300_000 = 1*300_000
                                       = 300_000 > bar0.period_start_ms (0)
          => ohlcv.py:69 `ps > bar.period_start_ms` fires: bar0 is pushed to
             history (closed) and a BRAND NEW bar1 is created FROM this same
             tick (ohlcv.py:72: `_Bar(price, qty, ps)`), all inside this one
             `update()` call — so the per-tick result dict returned by THIS
             call already reflects bar1, a single-tick bar with
             open=high=low=close=50_000.0.

        Pinned assertion: after processing the boundary tick, the per-tick
        key `ohlcv_5m_high` == 50_000.0 (bar1's single-tick value), NOT
        105.0 (bar0's true high) and NOT any value in between. This proves
        the per-tick keys are IN-PROGRESS-bar keys, never "last closed bar"
        keys, even at the exact instant of the roll.
        """
        calc = OHLCVCalculator()

        calc.update({"timestamp": 1_000, "price": 100.0, "quantity": 1.0})
        calc.update({"timestamp": 2_000, "price": 105.0, "quantity": 1.0})
        result_tick3 = calc.update({"timestamp": 3_000, "price": 98.0, "quantity": 1.0})

        # Sanity: bar0 in-progress right before the boundary tick.
        assert result_tick3["5m"]["ohlcv_5m_open"] == 100.0
        assert result_tick3["5m"]["ohlcv_5m_high"] == 105.0
        assert result_tick3["5m"]["ohlcv_5m_low"] == 98.0
        assert result_tick3["5m"]["ohlcv_5m_close"] == 98.0

        # Boundary-aligned tick: ts_ms == period 1's exact start (300_000).
        result_boundary = calc.update(
            {"timestamp": _5M_DURATION_MS, "price": 50_000.0, "quantity": 2.0}
        )

        # bar0 is now closed and in history with its TRUE values.
        history = calc.get_history("5m")
        assert len(history) == 1
        bar0_closed = history[0]
        assert bar0_closed["open"] == 100.0
        assert bar0_closed["high"] == 105.0
        assert bar0_closed["low"] == 98.0
        assert bar0_closed["close"] == 98.0

        # PINNED LANDMINE: the per-tick key from THIS SAME update() call
        # already reflects bar1 (in-progress), not bar0 (just-closed).
        per_tick_high = result_boundary["5m"]["ohlcv_5m_high"]
        per_tick_low = result_boundary["5m"]["ohlcv_5m_low"]
        per_tick_close = result_boundary["5m"]["ohlcv_5m_close"]
        per_tick_open = result_boundary["5m"]["ohlcv_5m_open"]

        assert per_tick_open == 50_000.0, (
            f"ohlcv_5m_open at boundary tick = {per_tick_open!r}, expected "
            "50_000.0 (bar1's single-tick open) — the per-tick keys must "
            "reflect the NEW in-progress bar the instant it rolls."
        )
        assert per_tick_high == 50_000.0, (
            f"ohlcv_5m_high at boundary tick = {per_tick_high!r}, expected "
            "50_000.0 (bar1's in-progress high). If this is 105.0, the "
            "per-tick key semantics changed and consumers reading this key "
            "for the just-closed bar's high would now (still, or newly) get "
            "the WRONG value at a boundary tick."
        )
        assert per_tick_low == 50_000.0
        assert per_tick_close == 50_000.0

        # Explicitly confirm it is NOT bar0's true high (98.0-105.0 range) —
        # guards against a future change that averages/merges the two bars.
        assert per_tick_high != bar0_closed["high"], (
            "per-tick ohlcv_5m_high at the boundary tick must NOT equal the "
            "just-closed bar's high — this is the documented landmine "
            "(see ohlcv_actor.py on_trade_tick comment)."
        )
