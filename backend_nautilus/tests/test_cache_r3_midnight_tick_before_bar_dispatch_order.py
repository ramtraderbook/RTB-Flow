"""JD-R3-005 (part 2) — empirical dispatch order at an exact tick/bar timestamp tie.

The Round-2 JD FIX 2 rationale in ``nautilus_cache_evaluator.py`` (the
``ts_ms - 1`` probe for ``_maybe_daily_reset``) is built on the assumption
that ``on_trade_tick`` never advances the strategy's day index BEFORE the
midnight-closing 5m bar's own ``on_bar`` dispatch — i.e. that every tick
strictly AFTER 00:00:00 is what pushes ``day_index`` to the new day, and the
midnight-closing bar ALWAYS evaluates under the OLD day's counter.

This test empirically PROVES that assumption is only a "usual case", not a
hard NautilusTrader dispatch guarantee: when a trade tick's ``ts_event``
lands EXACTLY on the same nanosecond as a bar's ``ts_event`` (a tick at
precisely the UTC-midnight boundary, ``ts_event ≡ 0 (mod 86_400_000 ms)``),
the real ``BacktestEngine`` dispatches the TICK before the BAR for that same
instant — confirmed here by direct observation of dispatch order via probe
actor callbacks, not inferred from documentation.

CONSEQUENCE (documented, not fully closed — MEDIUM residual risk): on a day
where an aggTrade genuinely lands at exactly ms=0 of a UTC day boundary, the
fresh replay's day-index reset (``_maybe_daily_reset`` inside
``on_trade_tick``) fires for that boundary tick BEFORE the midnight-closing
5m bar's own ``_evaluate()`` — i.e. the midnight-closing bar is evaluated
under the ALREADY-RESET (new day) counter in that specific case, contrary to
the cache lane's blanket ``ts_ms - 1`` deferral (which always assumes the
midnight-closing bar sees the OLD day's counter). The Cribado cache format
(5m aggregated snapshots only, no raw tick stream) cannot detect, from a
persisted snapshot alone, whether that day's midnight period had such an
exact-tie tick — closing this fully would require plumbing NEW tick-level
metadata into the cache (out of scope for this fix; flagged as an accepted,
documented residual risk). Given real aggTrade timestamps are integer
milliseconds and continuous trading rarely (but not with zero probability)
produces a tick at exactly millisecond 0 of a day boundary, this is a
narrow, low-frequency divergence vector, not a silent design assumption.

JD-A-007 (WARNING, confirmed): the tick-before-bar observation below is NOT
evidence of an unconditional NautilusTrader dispatch-priority rule for
"tick beats bar at a tie" in the abstract. It is an artifact of INSERTION
ORDER: ``_build_engine_with_boundary_tie`` below calls ``engine.add_data``
for ticks FIRST, then for bars (both with ``sort=False``, followed by one
``engine.sort_data()``) — the exact same call order
``cache_build_core.replay_one_day`` uses in production (see its
``engine.add_data(trade_ticks_from_df(...), sort=False)`` immediately
followed by ``engine.add_data(bars_from_df(...), sort=False)``). Nautilus's
``sort_data()`` is a STABLE sort keyed on ``ts_event`` — at an exact tie, it
preserves the ORIGINAL insertion order, not some fixed tick/bar priority. If
a caller added bars before ticks instead, the tie-break would flip. This
test is therefore pinned against production's own add-order, not a
kernel-level guarantee independent of it — reordering
``replay_one_day``'s two ``add_data`` calls would silently invalidate both
this empirical finding AND the ``ts_ms - 1`` probe rationale in
``nautilus_cache_evaluator.py`` that depends on it.
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.actor import Actor
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar, BarSpecification, BarType, TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, BarAggregation, OmsType, PriceType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument

_5M_MS = 300_000
_BOUNDARY_MS = 86_400_000  # an arbitrary UTC-midnight-periodic epoch boundary


class _DispatchOrderProbe(Actor):
    """Records the dispatch order of trade-tick vs bar events at (or near)
    the boundary — the ONLY thing this test needs to observe."""

    def __init__(self) -> None:
        super().__init__()
        spec = BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST)
        self._bar_type = BarType(INSTRUMENT_ID, spec)
        self.order_log: list[tuple[str, int]] = []

    def on_start(self) -> None:
        self.subscribe_trade_ticks(INSTRUMENT_ID)
        self.subscribe_bars(self._bar_type)

    def on_trade_tick(self, tick: TradeTick) -> None:
        self.order_log.append(("tick", tick.ts_event))

    def on_bar(self, bar: Bar) -> None:
        if bar.bar_type == self._bar_type:
            self.order_log.append(("bar", bar.ts_event))


def _build_engine_with_boundary_tie():
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("R3-MIDNIGHT-PROBE-001"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(10_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)

    probe = _DispatchOrderProbe()
    engine.add_actor(probe)

    ts_before_ns = (_BOUNDARY_MS - 1_000) * 1_000_000  # 1s before boundary (old period)
    ts_at_ns = _BOUNDARY_MS * 1_000_000                # EXACTLY at the boundary (new period's first tick)
    ts_after_ns = (_BOUNDARY_MS + 1_000) * 1_000_000   # 1s after boundary (new period)

    ticks = [
        TradeTick(
            instrument_id=INSTRUMENT_ID,
            price=instrument.make_price(68_000.0 + i),
            size=instrument.make_qty(0.1),
            aggressor_side=AggressorSide.BUYER,
            trade_id=TradeId(f"T-{i}"),
            ts_event=ts_ns,
            ts_init=ts_ns,
        )
        for i, ts_ns in enumerate((ts_before_ns, ts_at_ns, ts_after_ns))
    ]

    bar_type = BarType(INSTRUMENT_ID, BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST))
    # The OLD period's closing bar: covers [boundary-5m, boundary), and its
    # ts_event (bar close timestamp) is EXACTLY the boundary — matching the
    # tie with the "at boundary" tick above (mirrors bars_from_df's own
    # ts_event = period_start + duration convention).
    bars = [
        Bar(
            bar_type=bar_type,
            open=instrument.make_price(68_000.0),
            high=instrument.make_price(68_000.0),
            low=instrument.make_price(68_000.0),
            close=instrument.make_price(68_000.0),
            volume=instrument.make_qty(0.1),
            ts_event=ts_at_ns,
            ts_init=ts_at_ns,
        ),
    ]

    # JD-A-007: this add_data ORDER (ticks, then bars) is deliberately pinned
    # to match cache_build_core.replay_one_day's own call order exactly — see
    # the module docstring. sort_data()'s stable sort resolves an exact-ts
    # tie by insertion order, not by data type; swapping these two calls
    # would flip the tie-break this test (and the FIX 2 rationale it
    # documents) depends on.
    engine.add_data(ticks, sort=False)
    engine.add_data(bars, sort=False)
    engine.sort_data()
    return engine, probe


class TestMidnightBoundaryTieDispatchOrder:
    def test_tick_at_exact_boundary_dispatches_before_the_coincident_bar(self) -> None:
        """THE EMPIRICAL FINDING: a trade tick whose ts_event exactly equals
        a bar's ts_event dispatches BEFORE that bar — confirming the
        BacktestEngine does NOT guarantee bar-before-tick at a timestamp tie.
        This falsifies the Round-2 JD FIX 2 comment's absolute claim that the
        midnight-closing bar always evaluates under the OLD day's counter —
        it only holds when NO tick lands at the exact boundary millisecond.
        """
        engine, probe = _build_engine_with_boundary_tie()
        engine.run()
        engine.dispose()

        boundary_events = [
            (kind, ts) for kind, ts in probe.order_log if ts == _BOUNDARY_MS * 1_000_000
        ]
        assert len(boundary_events) == 2, (
            f"expected exactly 2 events (1 tick + 1 bar) at the boundary tie, "
            f"got {boundary_events}"
        )
        kinds_in_order = [kind for kind, _ts in boundary_events]
        assert kinds_in_order == ["tick", "bar"], (
            f"expected tick-before-bar at the exact boundary tie, got {kinds_in_order} — "
            "if this assertion now fails, NautilusTrader's dispatch tie-break order has "
            "changed and the residual risk documented in nautilus_cache_evaluator.py's "
            "FIX 2 comment (and this test's module docstring) should be re-evaluated"
        )
