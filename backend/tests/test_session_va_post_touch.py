from datetime import datetime, timezone

import pytest

from backend.probability.events.session_va import daily_evidence, post_touch_evidence
from backend.probability.studies.session_va import build_post_touch_study

START = int(datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp() * 1000)
STEP = 300_000
PRIOR = [(START, {'val_1D': 90, 'vpoc_1D': 100, 'vah_1D': 120})]


def day(opening=95):
    return [(START + i * STEP, {'ohlcv_5m_open': opening if i == 1 else 95,
            'ohlcv_5m_high': 99, 'ohlcv_5m_low': 94, 'ohlcv_5m_close': 95})
            for i in range(1, 289)]


def observe(bars):
    return post_touch_evidence(daily_evidence(date='2025-01-02', prior_snapshots=PRIOR,
                                              snapshots=bars))


def test_reach_and_first_later_extreme_and_no_touch():
    bars = day()
    bars[1][1].update(ohlcv_5m_high=101)
    bars[2][1].update(ohlcv_5m_high=120)
    result = observe(bars)
    assert (result.reach, result.follow_up) == ('reached', 'vah')
    assert (observe(day()).reach, observe(day()).follow_up) == ('none', 'not_reached')


def test_same_bar_order_and_opening_at_vpoc():
    bars = day()
    bars[1][1].update(ohlcv_5m_high=120)
    assert observe(bars).follow_up == 'ambiguous'
    bars = day(100)
    bars[0][1].update(ohlcv_5m_high=120, ohlcv_5m_low=95, ohlcv_5m_close=100)
    assert observe(bars).follow_up == 'vah'
    bars[0][1]['ohlcv_5m_low'] = 90
    assert observe(bars).follow_up == 'ambiguous'


def test_gaps_and_complete_no_follow_up():
    bars = day()
    bars[1][1]['ohlcv_5m_high'] = 101
    assert observe(bars).follow_up == 'none'
    del bars[3]
    assert observe(bars).follow_up == 'missing'
    bars = day()
    del bars[1]
    bars[2][1]['ohlcv_5m_high'] = 101
    assert observe(bars).reach == 'reached'
    assert observe(bars).follow_up == 'missing'
    assert observe(day()[:-1]).reach == 'missing'


@pytest.mark.parametrize(('close', 'outcome'), [(121, 'beyond'), (120, 'inside'),
                                                (90, 'inside'), (89, 'opposite')])
def test_reached_extreme_utc_close_outcome(close, outcome):
    bars = day()
    bars[1][1]['ohlcv_5m_high'] = 120
    bars[-1][1].update(ohlcv_5m_high=max(99, close), ohlcv_5m_low=min(94, close),
                        ohlcv_5m_close=close)
    assert observe(bars).closes['vah'] == outcome


def test_both_extremes_and_missing_final_close():
    bars = day()
    bars[1][1]['ohlcv_5m_high'] = 120
    bars[2][1]['ohlcv_5m_low'] = 90
    bars[-1][1].update(ohlcv_5m_high=121, ohlcv_5m_close=121)
    assert observe(bars).closes == {'vah': 'beyond', 'val': 'opposite'}
    del bars[-1][1]['ohlcv_5m_close']
    assert observe(bars).closes == {'vah': 'missing', 'val': 'missing'}


def test_outside_opening_cohorts_are_not_dropped():
    bars = day(125)
    bars[0][1].update(ohlcv_5m_high=125, ohlcv_5m_low=110, ohlcv_5m_close=110)
    bars[1][1]['ohlcv_5m_high'] = 101
    bars[2][1]['ohlcv_5m_low'] = 90
    result = observe(bars)
    assert result.zone == 'above'
    assert result.reach == 'reached'
    assert result.follow_up == 'val'
    assert result.closes['vah'] == 'inside'
    bars = day(125)
    bars[0][1].update(ohlcv_5m_high=126, ohlcv_5m_low=124, ohlcv_5m_close=125)
    assert 'vah' not in observe(bars).closes


def test_duplicates_and_inconsistent_ohlc_are_missing_evidence():
    bars = day()
    bars[1][1]['ohlcv_5m_high'] = 101
    bars.insert(1, (bars[1][0], {**bars[1][1], 'ohlcv_5m_high': 102}))
    assert observe(bars).reach == 'missing'
    bars = day()
    bars[1][1].update(ohlcv_5m_high=101, ohlcv_5m_close=102)
    assert observe(bars).reach == 'missing'
    bars = day()
    bars[1][1]['ohlcv_5m_high'] = 120
    bars[-1][1]['ohlcv_5m_close'] = 121
    assert observe(bars).closes['vah'] == 'missing'


def test_conditional_cells_counts_and_years():
    bars = day()
    bars[1][1]['ohlcv_5m_high'] = 101
    bars[2][1]['ohlcv_5m_high'] = 120
    reached = observe(bars)
    no_touch = observe(day())
    result = build_post_touch_study([reached, no_touch, None], min_n=1)
    group = result['zones']['vpoc']
    assert result['counts']['missing_context'] == 1
    assert group['reach']['counts']['eligible'] == 2
    assert group['reach']['cells']['reached']['n'] == 2
    assert group['reach']['cells']['reached']['outcomes']['p_hat'] == .5
    assert group['follow_up']['cells']['vah']['n'] == 1
    assert group['close']['vah']['cells']['inside']['n'] == 1
    assert group['years']['2025']['reach']['cells']['reached']['outcomes']['method'] == 'wilson'
    assert build_post_touch_study([reached], min_n=2)['zones']['vpoc']['reach']['cells']['reached']['status'] == 'INSUFFICIENT_DATA'
