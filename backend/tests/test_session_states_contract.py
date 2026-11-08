"""Public book contracts for complete 1m sessions."""
import copy

import pandas as pd
import pytest

from backend.probability import runner
from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.features import klines_spine
from backend.probability.types import ProbabilityBook

DAY = '2024-01-02'
START = date_str_to_day_start_ms(DAY)
LEVELS = {'val_1D': 90, 'vpoc_1D': 100, 'vah_1D': 110}


def frame():
    return pd.DataFrame([{'open_time': START + i * 60000, 'open': 105., 'high': 106.,
                          'low': 104., 'close': 105.} for i in range(1440)])


def build(monkeypatch, df, levels=LEVELS, min_n=1):
    monkeypatch.setattr(klines_spine, 'load_klines_1m_fn', lambda *a, **k: df.copy())
    monkeypatch.setattr(runner, '_resolve_d_minus_1_snapshots',
                        lambda *a, **k: [(START, levels)])
    return runner.build_book(study_id='H', date_from=DAY, date_to=DAY, seed=1, min_n=min_n)


def test_boundaries_and_open_gap_and_close_only_break(monkeypatch):
    df = frame()
    df.loc[0, 'open'] = 111
    df.loc[1, 'close'] = 112  # transient minute close, not a 5m break
    df.loc[4, 'close'] = 110  # exactly VAH is inside
    df.loc[9, 'close'] = 90   # exactly VAL is inside
    book = build(monkeypatch, df)
    cells = book.to_dict()['session_states']['cells']
    assert 'above|inside|above+inside' in cells
    assert 'above|above|above' not in cells
    assert 'above|below|above+inside+below' not in cells


def test_visited_and_first_sample_and_seven_strictly_later_outcomes(monkeypatch):
    df = frame()
    df.loc[4, 'close'] = 111
    df.loc[9, 'close'] = 105
    df.loc[14, 'close'] = 111
    df.loc[19, 'close'] = 89
    df.loc[1439, 'close'] = 89
    df.loc[5, 'low'] = 99
    cells = build(monkeypatch, df).to_dict()['session_states']['cells']
    row = cells['inside|above|above+inside']['0']
    assert row['n'] == 1 and row['years'] == {'2024': 1}
    assert {k: v['n_success'] for k, v in row['outcomes'].items()} == {
        'reach_above': 1, 'reach_inside': 1, 'reach_below': 1, 'reach_vpoc': 1,
        'close_above': 0, 'close_inside': 0, 'close_below': 1}
    assert 'inside|below|above+inside+below' in cells


def test_first_sample_is_excluded_from_all_reach_outcomes(monkeypatch):
    df = frame()
    df.loc[4, 'close'] = 111
    df.loc[:4, 'low'] = 99
    df.loc[5:, 'close'] = 105
    row = build(monkeypatch, df).to_dict()['session_states']['cells']['inside|above|above+inside']['0']
    assert row['outcomes']['reach_above']['n_success'] == 0
    assert row['outcomes']['reach_vpoc']['n_success'] == 0
    assert row['outcomes']['close_inside']['n_success'] == 1


def test_0550_closes_0555_block_zero_and_0555_closes_0600_block_one(monkeypatch):
    df = frame()
    df.loc[354, 'close'] = 111
    df.loc[359, 'close'] = 89
    cells = build(monkeypatch, df).to_dict()['session_states']['cells']
    assert '0' in cells['inside|above|above+inside']
    assert '1' in cells['inside|below|above+inside+below']


def test_missing_data_and_invalid_levels(monkeypatch):
    assert build(monkeypatch, frame().iloc[:-1]).to_dict()['session_states']['counts']['missing_data'] == 1
    assert build(monkeypatch, frame(), {'val_1D': 100, 'vpoc_1D': 100, 'vah_1D': 110}).to_dict()['session_states']['counts']['missing_context'] == 1


def test_wilson_threshold_and_roundtrip(monkeypatch):
    book = build(monkeypatch, frame(), min_n=2)
    wire = book.to_dict()
    row = wire['session_states']['cells']['inside|inside|inside']['0']
    assert row['outcomes']['reach_inside']['status'] == 'INSUFFICIENT_DATA'
    assert row['outcomes']['reach_inside']['p_hat'] is None
    assert ProbabilityBook.from_dict(copy.deepcopy(wire)).to_dict() == wire
    assert wire == build(monkeypatch, frame(), min_n=2).to_dict()
    row = build(monkeypatch, frame()).to_dict()['session_states']['cells']['inside|inside|inside']['0']
    assert row['outcomes']['reach_inside']['status'] == 'OK'
    assert row['outcomes']['reach_inside']['ci_low'] < 1
    wire['study_id'] = 'B'
    with pytest.raises(ValueError):
        ProbabilityBook.from_dict(wire)


def test_all_boundary_closes_enter_next_block_and_final_bar_never_samples(monkeypatch):
    df = frame()
    for minute in (359, 719, 1079):
        df.loc[minute, 'close'] = 111
    df.loc[1439, 'close'] = 89
    cells = build(monkeypatch, df).to_dict()['session_states']['cells']
    assert set(cells['inside|above|above+inside']) == {'1', '2', '3'}
    assert 'inside|below|above+inside+below' not in cells
    assert cells['inside|inside|inside']['0']['outcomes']['close_below']['n_success'] == 1


def test_five_minute_range_includes_middle_minute_for_vpoc(monkeypatch):
    df = frame()
    df.loc[7, 'low'] = 99
    row = build(monkeypatch, df).to_dict()['session_states']['cells']['inside|inside|inside']['0']
    assert row['outcomes']['reach_vpoc']['n_success'] == 1


def test_outcome_after_final_sample_bar_excludes_its_location(monkeypatch):
    df = frame()
    df.loc[1434, 'close'] = 111
    df.loc[1439, 'close'] = 89
    row = build(monkeypatch, df).to_dict()['session_states']['cells']['inside|above|above+inside']['3']
    assert {k: v['n_success'] for k, v in row['outcomes'].items()} == {
        'reach_above': 0, 'reach_inside': 0, 'reach_below': 1, 'reach_vpoc': 0,
        'close_above': 0, 'close_inside': 0, 'close_below': 1}
