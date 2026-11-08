"""Additional public Study H acceptance and wire-validation checks."""
import copy
from datetime import date, timedelta

import pandas as pd
import pytest

from backend.probability import runner
from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.features import klines_spine
from backend.probability.types import ProbabilityBook

LEVELS = {'val_1D': 90., 'vpoc_1D': 100., 'vah_1D': 110.}
DAY = '2024-01-01'


def make_frame(day, price=105.):
    start = date_str_to_day_start_ms(day)
    return pd.DataFrame([{'open_time': start + i * 60000, 'open': price, 'high': price,
                          'low': price, 'close': price} for i in range(1440)])


def set_bar(df, index, price, *, low=None, high=None):
    first = index * 5
    df.loc[first:first + 4, ['open', 'high', 'low', 'close']] = price
    if low is not None:
        df.loc[first, 'low'] = low
    if high is not None:
        df.loc[first, 'high'] = high


def mine(monkeypatch, frames, min_n=1):
    def prior(day, **kwargs):
        boundary = date.fromisoformat(day) + timedelta(days=1)
        return [(date_str_to_day_start_ms(boundary.isoformat()), dict(LEVELS))]
    monkeypatch.setattr(runner, '_resolve_d_minus_1_snapshots', prior)
    monkeypatch.setattr(klines_spine, 'load_klines_1m_fn', lambda day, *a, **k: frames[day].copy())
    days = sorted(frames)
    return runner.build_book(study_id='H', date_from=days[0], date_to=days[-1],
                             seed=1, min_n=min_n).to_dict()


@pytest.mark.parametrize('outcome,sample,later', [
    ('reach_above', 111., 105.), ('reach_inside', 105., 111.),
    ('reach_below', 89., 105.), ('reach_vpoc', 105., 105.),
    ('close_above', 111., 105.), ('close_inside', 105., 111.),
    ('close_below', 89., 105.),
])
def test_sample_excluded_and_later_bar_satisfies_each_outcome(monkeypatch, outcome, sample, later):
    negative = make_frame(DAY, later)
    set_bar(negative, 0, sample, low=100. if outcome == 'reach_vpoc' else None)
    positive = negative.copy()
    if outcome == 'reach_vpoc':
        set_bar(positive, 1, later, low=100.)
    else:
        set_bar(positive, 287 if outcome.startswith('close_') else 1, sample)
    # Both cases start with the same opening and first sampled state.
    before = mine(monkeypatch, {DAY: negative})['session_states']['cells']
    after = mine(monkeypatch, {DAY: positive})['session_states']['cells']
    opening = 'above' if sample > 110 else 'below' if sample < 90 else 'inside'
    key = f'{opening}|{opening}|{opening}'
    assert before[key]['0']['outcomes'][outcome]['n_success'] == 0
    assert after[key]['0']['outcomes'][outcome]['n_success'] == 1


def test_multiyear_counts_and_wilson_fields(monkeypatch):
    days = ['2023-12-31', '2024-01-01']
    frames = {day: make_frame(day) for day in days}
    set_bar(frames[days[1]], 1, 111.)
    row = mine(monkeypatch, frames)['session_states']['cells']['inside|inside|inside']['0']
    assert row['n'] == 2
    assert row['years'] == {'2023': 1, '2024': 1}
    cell = row['outcomes']['reach_above']
    assert cell['n'] == 2
    assert cell['n_success'] == 1
    assert cell['p_hat'] == 0.5
    assert cell['ci_low'] == pytest.approx(0.09453120573423074, abs=1e-9)
    assert cell['ci_high'] == pytest.approx(0.9054687942657693, abs=1e-9)
    assert cell['status'] == 'OK'
    cell = mine(monkeypatch, frames, min_n=3)['session_states']['cells']['inside|inside|inside']['0']['outcomes']['reach_above']
    assert cell == {'n': 2, 'n_success': None, 'p_hat': None, 'ci_low': None,
                    'ci_high': None, 'status': 'INSUFFICIENT_DATA'}


@pytest.mark.parametrize('defect', ['missing_outcome', 'excess_success', 'bad_key', 'bad_block', 'ok_below_min', 'insufficient_above_min'])
def test_reject_malformed_states(monkeypatch, defect):
    wire = mine(monkeypatch, {DAY: make_frame(DAY)})
    cells = wire['session_states']['cells']
    key = 'inside|inside|inside'
    row = cells[key]['0']
    if defect == 'missing_outcome':
        row['outcomes'].pop('reach_inside')
    elif defect == 'excess_success':
        row['outcomes']['reach_inside']['n_success'] = 2
    elif defect == 'bad_key':
        cells['inside|inside|inside+above'] = cells.pop(key)
    elif defect == 'bad_block':
        cells[key]['4'] = cells[key].pop('0')
    elif defect == 'ok_below_min':
        wire['min_n'] = 2
    else:
        cell = row['outcomes']['reach_inside']
        cell.update(n_success=None, p_hat=None, ci_low=None, ci_high=None, status='INSUFFICIENT_DATA')
    with pytest.raises(ValueError):
        ProbabilityBook.from_dict(copy.deepcopy(wire))


def test_live_prior_day_vp_provenance(monkeypatch):
    wire = mine(monkeypatch, {DAY: make_frame(DAY)})
    assert wire['live_prior_day_vp'] == {'vah': 110., 'val': 90., 'vpoc': 100., 'source_date': DAY}
    assert wire['session_states']['provenance'] == {'source': 'klines',
        'method': 'close_5m_locations_v1', 'profile_inputs': 'klines_typical_price_approximation', 'block_hours': 6}
