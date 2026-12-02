"""Compare gap bars against Nautilus' own historical time aggregator."""
import pandas as pd
import pytest
from nautilus_trader.common.component import TestClock
from nautilus_trader.data.aggregation import TimeBarAggregator
from nautilus_trader.model.data import BarType, BarSpecification
from nautilus_trader.model.enums import AggregationSource, PriceType
from backend_nautilus.data.catalog_helpers import BAR_SPECS, bars_from_df, make_instrument, trade_ticks_from_df


@pytest.mark.parametrize('tf', list(BAR_SPECS))
def test_empty_period_matches_nautilus(tf):
    instrument = make_instrument()
    duration, step, aggregation = BAR_SPECS[tf]
    start = 1_800_057_600_000  # aligned to all tested timeframes
    start = start // duration * duration
    frame = pd.DataFrame({'timestamp': [start+1000, start+3*duration+1000, start+4*duration+1000],
                          'price': [100000., 100100., 100200.], 'quantity': [1., 2., 1.],
                          'is_buyer_maker': [False, False, False]})
    tick = trade_ticks_from_df(frame, instrument)
    observed = []
    bar_type = BarType(instrument.id, BarSpecification(step, aggregation, PriceType.LAST), AggregationSource.INTERNAL)
    aggregator = TimeBarAggregator(instrument, bar_type, observed.append, TestClock())
    aggregator.set_historical_mode(True, observed.append)
    for item in tick:
        aggregator.handle_trade_tick(item)
    actual = [b for b in bars_from_df(frame.iloc[:2], instrument) if b.bar_type.spec == bar_type.spec]
    def shape(b):
        return (b.ts_event, str(b.open), str(b.high), str(b.low), str(b.close), str(b.volume))
    assert [shape(b) for b in actual] == [shape(b) for b in observed]


def test_compat_gap_bars_match_catalog():
    from backend_nautilus.backtest.engine_runner import PeriodBoundaryTracker
    instrument = make_instrument()
    start = 1_800_057_600_000
    frame = pd.DataFrame({'timestamp': [start+1000, start+900001], 'price': [100000., 100100.],
                          'quantity': [1., 2.], 'is_buyer_maker': [False, False]})
    class Collector:
        def __init__(self): self.bars = []
        def on_bar(self, bar): self.bars.append(bar)
    collector = Collector()
    tracker = PeriodBoundaryTracker([collector], instrument.id, {})
    tracker.initialize(int(frame.timestamp.iloc[0]))
    for row in frame.itertuples():
        closed = tracker.feed(int(row.timestamp), row.price, row.quantity)
        tracker.emit_bars(closed, int(row.timestamp))
    tracker.flush_open_bars()
    def shape(b):
        return (str(b.bar_type.spec), b.ts_event, float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume))
    assert sorted(map(shape, collector.bars)) == sorted(map(shape, bars_from_df(frame, instrument)))


def test_compat_window_ends_match_catalog_and_continue():
    from backend_nautilus.backtest.engine_runner import PeriodBoundaryTracker
    from backend_nautilus.data.catalog_helpers import BarCarry
    instrument = make_instrument()
    start = 1_800_057_600_000
    frame = pd.DataFrame({'timestamp': [start+1000, start+900001], 'price': [100000., 100100.],
                          'quantity': [1., 2.]})
    class Collector:
        def __init__(self): self.bars = []
        def on_bar(self, bar): self.bars.append(bar)
    collector = Collector()
    tracker = PeriodBoundaryTracker([collector], instrument.id, {})
    tracker.initialize(int(frame.timestamp.iloc[0]))
    for i, row in enumerate(frame.itertuples()):
        closed = tracker.feed(int(row.timestamp), row.price, row.quantity)
        tracker.emit_bars(closed, int(row.timestamp))
        tracker.advance_window(start + (600000 if i == 0 else 1800000))
    carry = BarCarry()
    expected = bars_from_df(frame.iloc[:1], instrument, carry=carry, window_end_ms=start+600000)
    expected += bars_from_df(frame.iloc[1:], instrument, carry=carry, window_end_ms=start+1800000)
    def shape(b): return (str(b.bar_type.spec), b.ts_event, float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume))
    assert list(map(shape, collector.bars)) == list(map(shape, sorted(expected, key=lambda b: b.ts_event)))


def test_compat_replay_dispatches_through_window_end():
    from types import SimpleNamespace
    from backend_nautilus.backtest.engine_runner import run_replay_loop
    instrument = make_instrument()
    start = 1_800_057_600_000
    frame = pd.DataFrame({'timestamp': [start+1000], 'price': [100000.],
                          'quantity': [1.], 'is_buyer_maker': [False]})
    class Collector:
        def __init__(self): self.bars = []
        def on_bar(self, bar): self.bars.append(bar)
    collector = Collector()
    strategy = SimpleNamespace(on_stop=lambda: None, signals=[], _sim=None,
                               _config=SimpleNamespace(backtest_config=SimpleNamespace(initial_capital=1000)))
    run_replay_loop(frame, [collector], [], instrument.id, strategy, window_end_ms=start+900000)
    expected = bars_from_df(frame, instrument, window_end_ms=start+900000)
    assert [(str(b.bar_type.spec), b.ts_event) for b in collector.bars] == [
        (str(b.bar_type.spec), b.ts_event) for b in sorted(expected, key=lambda b: b.ts_event)]


def test_catalog_daily_chunks_preserve_cross_chunk_empty_bars():
    instrument = make_instrument()
    midnight = 1_800_057_600_000 // 86_400_000 * 86_400_000
    frame = pd.DataFrame({'timestamp': [midnight-599_000, midnight+600_001], 'price': [100000., 100100.],
                          'quantity': [1., 2.]})
    from backend_nautilus.data.catalog_helpers import BarCarry
    end = midnight + 86_400_000
    whole = bars_from_df(frame, instrument, window_end_ms=end)
    carry = BarCarry()
    chunked = bars_from_df(frame.iloc[:1], instrument, carry=carry, window_end_ms=midnight) + bars_from_df(frame.iloc[1:], instrument, carry=carry, window_end_ms=end)
    def shape(b):
        return (str(b.bar_type), b.ts_event, str(b.open), str(b.high), str(b.low), str(b.close), str(b.volume))
    assert sorted(map(shape, chunked)) == sorted(map(shape, whole))
    first_day = bars_from_df(frame.iloc[:1], instrument, window_end_ms=midnight)
    carry2 = BarCarry()
    bars_from_df(frame.iloc[:1], instrument, carry=carry2, window_end_ms=midnight)
    second_day = bars_from_df(frame.iloc[1:], instrument, carry=carry2, window_end_ms=end)
    assert min(b.ts_init for b in second_day) >= max(b.ts_init for b in first_day), (
        'next day gap bars arrive before the first day replay has finished')
    streamed = sorted(first_day, key=lambda b: b.ts_init) + sorted(second_day, key=lambda b: b.ts_init)
    continuous = sorted(whole, key=lambda b: b.ts_init)
    assert [shape(b) for b in streamed] == [shape(b) for b in continuous]


def test_continuation_across_partial_window():
    from backend_nautilus.data.catalog_helpers import BarCarry
    instrument = make_instrument()
    start = 1_800_057_600_000
    frame = pd.DataFrame({'timestamp': [start+1000, start+150_000],
                          'price': [100000., 100100.], 'quantity': [1., 2.]})
    carry = BarCarry()
    first = bars_from_df(frame.iloc[:1], instrument, carry=carry, window_end_ms=start+100_000)
    second = bars_from_df(frame.iloc[1:], instrument, carry=carry, window_end_ms=start+300_000)
    whole = bars_from_df(frame, instrument, window_end_ms=start+300_000)
    def shape(b): return (str(b.bar_type), b.ts_event, str(b.open), str(b.high), str(b.low), str(b.close), str(b.volume))
    assert sorted(map(shape, first+second)) == sorted(map(shape, whole))
