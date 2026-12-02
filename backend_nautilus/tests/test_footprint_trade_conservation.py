"""Independent raw-tape conservation oracle for closed Footprint periods.

At an exact timeframe boundary, event order decides the period: a trade before
that timeframe's closing bar belongs to the ending period; otherwise it belongs
to the next period. See test_footprint_boundary_independent.ties.
"""
from collections import defaultdict
import math

import pandas as pd
import pytest

from backend_nautilus.indicators.orderflow import footprint_actor as fa
from backend_nautilus.tests import test_footprint_boundary_independent as boundary
from backend_nautilus.tests import test_footprint_judge_boundary as judge
from backend_nautilus.data.catalog_helpers import bars_from_df, trade_ticks_from_df

# UTC floor alignment: footprint_actor.py:_period_start_ms; $10 levels:
# footprint.py:TICK_SIZE and FootprintCalculator._price_level.
DURATIONS = {'5m': 300_000, '15m': 900_000, '1h': 3_600_000,
             '4h': 14_400_000, '1D': 86_400_000}


def tapes():
    s, p = boundary.S, boundary.P
    def frame(ts, prices, quantities, sides):
        return pd.DataFrame(dict(timestamp=ts, price=prices, quantity=quantities,
                                 is_buyer_maker=sides))
    yield 'sparse', frame([s+1,s+2*p+1], [95000.,95500.], [.25]*2, [False]*2)
    yield 'boundary', frame([s+1,s+2*p+1,s+3*p], [95000.,95100.,95200.], [.25]*3, [False]*3)
    yield 'sparse2', frame([s+1,s+7*p+1], [95000.,95500.], [.25]*2, [False]*2)
    yield 'dense', boundary.dense_gap_data()
    base = 'backend_nautilus/tests/fixtures/data/btcusdt/aggTrades/2026-03-{}.parquet'
    yield 'multiday', pd.concat([pd.read_parquet(base.format(day)) for day in ('04','10')], ignore_index=True)
    yield 'judge', judge.FRAME


def oracle(data, events=None):
    buckets = defaultdict(lambda: defaultdict(lambda: [0, 0., 0.]))
    for row in data.itertuples(index=False):
        for tf, duration in DURATIONS.items():
            ts = int(row.timestamp)
            start = ts // duration * duration
            if events is not None and ts % duration == 0:
                trade_pos = next((i for i, event in enumerate(events) if event == ('trade', ts)), None)
                bar_pos = next((i for i, event in enumerate(events) if event == (tf, ts)), None)
                if trade_pos is not None and bar_pos is not None and trade_pos < bar_pos:
                    start -= duration
            level = math.floor(float(row.price) / 10.) * 10.
            slot = buckets[tf, start][level]
            slot[0] += 1
            slot[2 if row.is_buyer_maker else 1] += float(row.quantity)
    return buckets


def run(data, calc):
    class Recording(calc):
        def __init__(self):
            super().__init__()
            self.closed = []

        def close_period(self, tf, start):
            result = super().close_period(tf, start)
            self.closed.append((tf, int(start), result))
            return result
    actor = boundary.Actor(Recording, int(data.timestamp.iloc[0]))
    events = sorted(trade_ticks_from_df(data, boundary.I) + bars_from_df(data, boundary.I),
                    key=lambda event: event.ts_init)
    for event in events:
        (actor.on_bar if hasattr(event, 'bar_type') else actor.on_trade_tick)(event)
    return actor._calc.closed


def assert_profiles(name, data, closed, events=None):
    expected = oracle(data, events)
    observed = [(tf, start) for tf, start, _ in closed]
    assert len(observed) == len(set(observed)), f'{name}: duplicate closed periods'
    for tf, duration in DURATIONS.items():
        starts = [start for closed_tf, start in observed if closed_tf == tf]
        first = int(data.timestamp.iloc[0]) // duration * duration
        last = int(data.timestamp.iloc[-1]) // duration * duration
        expected_starts = set(range(first, last, duration))
        assert expected_starts <= set(starts), (
            name, tf, 'missing closed period', sorted(expected_starts - set(starts)))
    for tf, start, profile in closed:
        want = expected.get((tf, start), {})
        got = {row['price']: (row['trade_count'], row['buy_vol'], row['sell_vol'])
               for row in profile.get('profile', [])}
        assert set(got) == set(want), f'{name} {tf} {start}: levels got={got} want={dict(want)}'
        for level, values in want.items():
            assert got[level][0] == values[0], f'{name} {tf} {start} level={level} count got={got[level]} want={values}'
            assert got[level][1:] == pytest.approx(values[1:]), f'{name} {tf} {start} level={level} volumes got={got[level]} want={values}'
        if profile:
            assert profile['total_buy'] == pytest.approx(sum(v[1] for v in want.values())), (name, tf, start, 'total_buy')
            assert profile['total_sell'] == pytest.approx(sum(v[2] for v in want.values())), (name, tf, start, 'total_sell')
            assert profile['total_vol'] == pytest.approx(sum(v[1]+v[2] for v in want.values())), (name, tf, start, 'total_vol')


@pytest.mark.parametrize('name', ['sparse', 'boundary', 'sparse2', 'dense', 'multiday', 'judge'])
@pytest.mark.parametrize('calc', boundary.CALCS, ids=lambda c: c.__name__)
def test_closed_profiles_conserve_tape(name, calc):
    data = dict(tapes())[name]
    assert_profiles(name, data, run(data, calc))


@pytest.mark.parametrize('producer', [judge.catalog, judge.compat,
    pytest.param(judge.bound, marks=pytest.mark.xfail(strict=True, reason='L8: experimental L2 empty bars deferred'))], ids=lambda p: p.__name__)
@pytest.mark.parametrize('calc', boundary.CALCS, ids=lambda c: c.__name__)
def test_judge_producer_closed_profiles_conserve_tape(producer, calc):
    class Recording(calc):
        def __init__(self):
            super().__init__()
            self.closed = []
        def close_period(self, tf, start):
            profile = super().close_period(tf, start)
            self.closed.append((tf, int(start), profile))
            return profile
    actor = judge.JudgeActor(Recording)
    producer(actor)
    assert_profiles(producer.__name__, judge.FRAME, actor._calc.closed, actor.events)
