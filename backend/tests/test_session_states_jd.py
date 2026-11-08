"""Regression coverage for study H Judgment Day findings."""
import copy
import re

import pandas as pd
import pytest

from backend.probability.events.session_states import samples_for_day
from backend.probability.stats.proportion import wilson_interval
from backend.probability.types import ProbabilityBook
from backend.tests.test_session_states_contract import DAY, START, LEVELS, frame, build


def test_identity_includes_min_n_even_when_cells_unchanged(monkeypatch):
    a = build(monkeypatch, frame().iloc[:-1], min_n=2)
    b = build(monkeypatch, frame().iloc[:-1], min_n=3)
    assert a.book_id != b.book_id
    assert re.fullmatch(r'H__2024-01-02_2024-01-02__[0-9a-f]{8}__[0-9a-f]{8}', a.book_id)


def test_numeric_strings_match_numeric_samples():
    df = frame()
    df.loc[7, 'low'] = 99
    df.loc[8, 'low'] = 101
    strings = df.copy()
    strings[['open', 'high', 'low', 'close']] = strings[['open', 'high', 'low', 'close']].astype(str)
    assert samples_for_day(DAY, strings, LEVELS) == samples_for_day(DAY, df, LEVELS)


@pytest.mark.parametrize('extra', ['duplicate', 'outside'])
def test_extra_rows_do_not_hide_complete_day(extra):
    df = frame()
    row = df.iloc[[0]].copy()
    if extra == 'outside':
        row['open_time'] = START - 60000
    else:
        row['close'] = 500
    assert samples_for_day(DAY, pd.concat([df, row], ignore_index=True), LEVELS) == samples_for_day(DAY, df, LEVELS)


@pytest.mark.parametrize('field', ['p_hat', 'ci_low', 'ci_high'])
def test_reject_corrupted_statistics(monkeypatch, field):
    wire = build(monkeypatch, frame()).to_dict()
    cell = wire['session_states']['cells']['inside|inside|inside']['0']['outcomes']['reach_above']
    cell[field] = {'p_hat': 0.1, 'ci_low': 0.01, 'ci_high': 0.9}[field]
    with pytest.raises(ValueError):
        ProbabilityBook.from_dict(copy.deepcopy(wire))


def test_reject_inconsistent_close_partition(monkeypatch):
    wire = build(monkeypatch, frame()).to_dict()
    cell = wire['session_states']['cells']['inside|inside|inside']['0']['outcomes']['close_above']
    w = wilson_interval(1, 1)
    cell.update(n_success=1, p_hat=w.p_hat, ci_low=w.ci_low, ci_high=w.ci_high)
    with pytest.raises(ValueError):
        ProbabilityBook.from_dict(copy.deepcopy(wire))


def test_p_hat_requires_exact_division(monkeypatch):
    # The Wilson tolerance applies to interval endpoints only; p_hat must be exactly n_success / n.
    wire = build(monkeypatch, frame()).to_dict()
    cells = [c for blocks in wire['session_states']['cells'].values() for row in blocks.values() for c in row['outcomes'].values()]
    cell = next((c for c in cells if c['status'] == 'OK' and c['n_success'] == 0), None)
    assert cell is not None, 'fixture needs an OK cell with zero successes'
    cell['p_hat'] = 5e-13
    with pytest.raises(ValueError):
        ProbabilityBook.from_dict(wire)
