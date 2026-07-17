"""G5 — OHLCVActor.on_bar publishes ohlcv_{tf}_high/low/open from the SAME
just-closed Bar event, symmetric to the existing ohlcv_close fix.

Root cause (same as ohlcv_close, see test_ohlcv_close_source_fix.py): the
per-tick `ohlcv_{tf}_high/low/open` keys published in on_trade_tick reflect
the IN-PROGRESS bar as of that exact tick. On a boundary-aligned tick
(~2-3% of bars in production, tick lands exactly on the period boundary),
OHLCVCalculator.update() rolls to bar N+1 from that SAME tick before this
key set is republished, so those keys briefly collapse to bar N+1's
single-tick value (open==high==low==close) instead of bar N's true wick
range. BarSnapshotActor already defends against this for the 5m cache path
by overriding ohlcv_5m_high/low from bar.high/low at capture time — this
fix closes the gap at the SOURCE (the live registry) so any consumer
reading these keys directly (not just the cache snapshot) also sees
bar-true values, for every timeframe OHLCVActor tracks.

Uses the identical BacktestEngine harness as test_ohlcv_close_source_fix.py
(same registration order, same bars_from_df-mirroring bar builder).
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
from nautilus_trader.model.objects import Money, Price, Quantity

from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
from backend_nautilus.registry.adapter import RegistryAdapter

_FIVE_MIN_MS = 300_000


class _OnBarHighLowProbe(Actor):
    """Registered AFTER OHLCVActor (mirrors strategy position); reads
    ohlcv_5m_high/low/open from the registry inside its own on_bar."""

    def __init__(self, registry: RegistryAdapter) -> None:
        super().__init__()
        self._registry = registry
        spec = BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST)
        self._bar_type_5m = BarType(INSTRUMENT_ID, spec)
        self.observed_high: list[float | None] = []
        self.observed_low: list[float | None] = []
        self.observed_open: list[float | None] = []
        self.observed_close: list[float | None] = []
        self.bar_high: list[float] = []
        self.bar_low: list[float] = []
        self.bar_open: list[float] = []
        self.bar_close: list[float] = []

    def on_start(self) -> None:
        self.subscribe_bars(self._bar_type_5m)

    def on_bar(self, bar: Bar) -> None:
        if bar.bar_type != self._bar_type_5m:
            return
        self.observed_high.append(self._registry.get("ohlcv_5m_high"))
        self.observed_low.append(self._registry.get("ohlcv_5m_low"))
        self.observed_open.append(self._registry.get("ohlcv_5m_open"))
        self.observed_close.append(self._registry.get("ohlcv_5m_close"))
        self.bar_high.append(float(bar.high))
        self.bar_low.append(float(bar.low))
        self.bar_open.append(float(bar.open))
        self.bar_close.append(float(bar.close))


def _build_5m_bars(ticks: list[TradeTick], instrument, bar_type: BarType) -> list[Bar]:
    """Mirror backend_nautilus/data/catalog_helpers.py::bars_from_df exactly
    (verbatim copy from test_ohlcv_close_source_fix.py's helper)."""
    buckets: dict[int, list[TradeTick]] = {}
    for tick in ticks:
        ts_ms = tick.ts_event // 1_000_000
        period_start = (ts_ms // _FIVE_MIN_MS) * _FIVE_MIN_MS
        buckets.setdefault(period_start, []).append(tick)

    last_ts_ms = ticks[-1].ts_event // 1_000_000 if ticks else 0
    full_period_starts = [
        ps for ps in buckets if ps + _FIVE_MIN_MS <= last_ts_ms + 1
    ]

    bars = []
    for period_start in sorted(full_period_starts):
        bucket = buckets[period_start]
        ts_ns = (period_start + _FIVE_MIN_MS) * 1_000_000
        opens = float(bucket[0].price)
        closes = float(bucket[-1].price)
        highs = max(float(t.price) for t in bucket)
        lows = min(float(t.price) for t in bucket)
        volume = sum(float(t.size) for t in bucket)
        bars.append(
            Bar(
                bar_type=bar_type,
                open=instrument.make_price(opens),
                high=instrument.make_price(highs),
                low=instrument.make_price(lows),
                close=instrument.make_price(closes),
                volume=instrument.make_qty(volume),
                ts_event=ts_ns,
                ts_init=ts_ns,
            )
        )
    return bars


def _build_engine(n_ticks: int, tick_interval_ms: int = 1_000):
    """Same shape as test_ohlcv_close_source_fix.py's harness, but the price
    path is a SAWTOOTH within each bucket (up then down) so high != close
    and low != open — otherwise a monotonic ramp would make a stale-key
    regression indistinguishable from the fix (open/high/low/close would
    coincidentally still look plausible)."""
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("OHLCV-HL-FIX-001"),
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

    registry = RegistryAdapter()
    ohlcv_actor = OHLCVActor(registry=registry, data_dir=Path(str(Path(__file__).resolve().parents[2] / "data")))
    probe = _OnBarHighLowProbe(registry=registry)

    engine.add_actor(ohlcv_actor)
    engine.add_actor(probe)

    ts_base_ms = 1_735_689_600_000  # 2025-01-01 00:00 UTC (exact 5m boundary)
    ts_base_ns = ts_base_ms * 1_000_000

    ticks = []
    for i in range(n_ticks):
        # Sawtooth within each 300-tick (5m @ 1s) bucket: up for the first
        # half, down for the second half — so bucket high != last tick,
        # bucket low != first tick, distinguishing a bar-true wick range
        # from a boundary-tick-collapsed single value.
        pos_in_bucket = i % 300
        if pos_in_bucket < 150:
            price = 68_000.0 + float(pos_in_bucket)
        else:
            price = 68_000.0 + float(300 - pos_in_bucket)
        ts_ns = ts_base_ns + i * tick_interval_ms * 1_000_000
        ticks.append(
            TradeTick(
                instrument_id=INSTRUMENT_ID,
                price=Price.from_str(f"{price:.1f}"),
                size=Quantity.from_str("0.100"),
                aggressor_side=AggressorSide.BUYER,
                trade_id=TradeId(f"T-{i:06d}"),
                ts_event=ts_ns,
                ts_init=ts_ns,
            )
        )
    bars = _build_5m_bars(ticks, instrument, probe._bar_type_5m)
    engine.add_data(ticks, sort=False)
    engine.add_data(bars, sort=False)
    engine.sort_data()
    return engine, ohlcv_actor, probe


class TestOHLCVHighLowOpenSourceFix:
    def test_ohlcv_5m_high_low_open_match_just_closed_bar_on_boundary_aligned_ticks(self):
        """Boundary-aligned ticks (1s spacing, 300 ticks/5m) — the exact case
        where the per-tick key set collapses at the boundary tick.
        ohlcv_5m_high/low/open read inside on_bar must equal the just-closed
        bar's own bar.high/low/open, not the new bar's single-tick collapse.
        """
        ticks_per_bar = 300
        n_ticks = ticks_per_bar * 3 + 1
        engine, ohlcv_actor, probe = _build_engine(n_ticks=n_ticks, tick_interval_ms=1_000)

        engine.run()
        engine.dispose()

        assert len(probe.observed_high) >= 2

        for i, (obs_h, obs_l, obs_o, obs_c, bar_h, bar_l, bar_o, bar_c) in enumerate(
            zip(
                probe.observed_high, probe.observed_low, probe.observed_open,
                probe.observed_close,
                probe.bar_high, probe.bar_low, probe.bar_open, probe.bar_close,
            )
        ):
            assert obs_h is not None and obs_l is not None and obs_o is not None, (
                f"bar close #{i}: ohlcv_5m_high/low/open was None inside "
                "on_bar — OHLCVActor.on_bar did not publish before the "
                "downstream actor's on_bar fired"
            )
            assert abs(float(obs_h) - bar_h) < 1e-9, (
                f"bar close #{i}: ohlcv_5m_high={obs_h!r} != bar.high={bar_h!r}"
            )
            assert abs(float(obs_l) - bar_l) < 1e-9, (
                f"bar close #{i}: ohlcv_5m_low={obs_l!r} != bar.low={bar_l!r}"
            )
            assert abs(float(obs_o) - bar_o) < 1e-9, (
                f"bar close #{i}: ohlcv_5m_open={obs_o!r} != bar.open={bar_o!r}"
            )
            # JD-A-003: symmetric assertion for ohlcv_5m_close — the tf-suffixed
            # close key must also carry the just-closed bar's true close, not
            # the per-tick contaminated value from on_trade_tick.
            assert obs_c is not None, (
                f"bar close #{i}: ohlcv_5m_close was None inside on_bar — "
                "OHLCVActor.on_bar did not publish the tf-suffixed close"
            )
            assert abs(float(obs_c) - bar_c) < 1e-9, (
                f"bar close #{i}: ohlcv_5m_close={obs_c!r} != bar.close={bar_c!r}"
            )
            # The regression signature: a collapsed single-tick bar would have
            # high == low == open == close, but our sawtooth guarantees the
            # true wick range spans more than one price point.
            assert bar_h > bar_l, (
                "test fixture invariant broken: bar.high must exceed bar.low "
                "for this assertion to be meaningful"
            )
