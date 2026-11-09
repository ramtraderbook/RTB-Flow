"""Study I: level-blind null baseline beside the H frequencies."""
import copy
from datetime import date, timedelta
from math import erfc, sqrt

import numpy as np
import pandas as pd
import pytest

from backend.probability import runner
from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.events.session_null import evaluate_paths, log_bars
from backend.probability.events.session_states import OUTCOMES, evaluate_outcomes
from backend.probability.features import klines_spine
from backend.probability.studies.session_null import aggregate_null
from backend.probability.types import ProbabilityBook
from scripts.refresh_probability_books import parse_studies_arg

FIRST = date(2024, 1, 1)


def history(days=75, seed=3, vol=0.0008):
    """Continuous seeded random walk of 1-minute klines, one frame per UTC day."""
    rng = np.random.default_rng(seed)
    price, frames, closes = 100.0, {}, {}
    for d in range(days):
        day = (FIRST + timedelta(days=d)).isoformat()
        start = date_str_to_day_start_ms(day)
        steps = np.exp(np.cumsum(rng.normal(0, vol, 1440)))
        close = price * steps
        open_ = np.concatenate(([price], close[:-1]))
        frames[day] = pd.DataFrame({'open_time': start + np.arange(1440) * 60000, 'open': open_,
                                    'high': np.maximum(open_, close) * 1.0002,
                                    'low': np.minimum(open_, close) * 0.9998, 'close': close})
        closes[day] = float(close[-1])
        price = float(close[-1])
    return frames, closes


def patch(monkeypatch, frames, closes, broken=()):
    def load(day, _to, **_):
        if day in broken or day not in frames:
            raise FileNotFoundError(day)
        return frames[day].copy()

    def prior(prior_day, **_):
        p = closes.get(prior_day)
        if p is None:
            return []
        boundary = date_str_to_day_start_ms(prior_day) + 86400000
        return [(boundary, {'val_1D': p * 0.997, 'vpoc_1D': p, 'vah_1D': p * 1.003})]

    monkeypatch.setattr(klines_spine, 'load_klines_1m_fn', load)
    monkeypatch.setattr(runner, '_resolve_d_minus_1_snapshots', prior)
    monkeypatch.setattr(runner, '_resolve_live_prior_day_vp', lambda *a, **k: None)


def day(n):
    return (FIRST + timedelta(days=n)).isoformat()


def build(monkeypatch, frames, closes, *, date_from=day(62), date_to=day(66), **kw):
    patch(monkeypatch, frames, closes)
    options = dict(null_variant='M1', null_k=50, null_placebo_seed=None)
    options.update(kw)
    return runner.build_book(study_id='I', date_from=date_from, date_to=date_to, seed=7, min_n=2, **options)


def test_vectorized_paths_match_the_h_evaluator_path_by_path():
    rng = np.random.default_rng(1)
    closes = 100 + rng.normal(0, 3, (40, 30))
    highs, lows = closes + rng.uniform(0, 2, closes.shape), closes - rng.uniform(0, 2, closes.shape)
    levels = (97.0, 100.0, 103.0)
    expected = {o: 0 for o in OUTCOMES}
    for p in range(40):
        bars = [(i, {'ohlcv_5m_close': closes[p, i], 'ohlcv_5m_high': highs[p, i], 'ohlcv_5m_low': lows[p, i]})
                for i in range(30)]
        for o, hit in evaluate_outcomes(bars, *levels).items():
            expected[o] += hit
    assert evaluate_paths(closes, highs, lows, levels) == {o: expected[o] / 40 for o in OUTCOMES}


def test_log_bars_are_relative_to_each_bar_open():
    bars = [(0, {'ohlcv_5m_open': 100.0, 'ohlcv_5m_close': 110.0, 'ohlcv_5m_high': 120.0, 'ohlcv_5m_low': 90.0})] * 288
    array = log_bars(bars)
    assert array.shape == (288, 3)
    assert array[0] == pytest.approx([np.log(1.1), np.log(1.2), np.log(0.9)])


def test_aggregate_null_statistics_and_benjamini_hochberg():
    true = {o: True for o in OUTCOMES}
    false = {o: False for o in OUTCOMES}
    rows = [('inside|inside|inside', '1', '2024', true, {o: 0.5 for o in OUTCOMES})] * 3
    rows += [('inside|inside|inside', '1', '2025', false, {o: 0.5 for o in OUTCOMES})]
    cells, tested, significant = aggregate_null(rows, min_n=2, k=100)
    cell = cells['inside|inside|inside']['1']
    assert cell['n'] == 4 and cell['years'] == {'2024': 3, '2025': 1}
    out = cell['outcomes']['reach_above']
    variance = 4 * 0.25 * (1 + 1 / 100)
    z = (3 - 2) / sqrt(variance)
    assert out['n_success'] == 3 and out['p_hat'] == 0.75 and out['expected'] == 2.0
    assert out['p_null'] == 0.5 and out['edge'] == 0.25
    assert out['variance'] == pytest.approx(variance) and out['z'] == pytest.approx(z)
    assert out['q'] == pytest.approx(erfc(abs(z) / sqrt(2)))
    assert out['verdict'] == 'like_chance'
    assert (out['years_same_sign'], out['years_opposite_sign']) == (1, 1)
    assert tested == 7 and significant == 0


def test_aggregate_null_marks_small_cells_insufficient():
    rows = [('inside|inside|inside', '0', '2024', {o: True for o in OUTCOMES}, {o: 0.5 for o in OUTCOMES})]
    cells, tested, _ = aggregate_null(rows, min_n=2, k=100)
    out = cells['inside|inside|inside']['0']['outcomes']['close_inside']
    assert out['status'] == 'INSUFFICIENT_DATA' and out['p_hat'] is None and tested == 0


def test_strong_level_effect_is_detected_as_above_chance():
    rows = [('inside|inside|inside', '0', '2024', {o: True for o in OUTCOMES}, {o: 0.2 for o in OUTCOMES})] * 60
    cells, tested, significant = aggregate_null(rows, min_n=2, k=200)
    assert cells['inside|inside|inside']['0']['outcomes']['reach_vpoc']['verdict'] == 'above_chance'
    assert significant == tested == 7


def test_book_i_round_trip_references_h_and_is_deterministic(monkeypatch):
    frames, closes = history()
    book = build(monkeypatch, frames, closes)
    assert book.study_id == 'I' and book.book_id.startswith('I__')
    wire = book.to_dict()
    assert ProbabilityBook.from_dict(copy.deepcopy(wire)).to_dict() == wire
    detail = wire['session_null']
    assert detail['counts']['complete'] == 5 and detail['counts']['samples'] > 0
    assert detail['counts']['null_unavailable'] == 0
    h = runner.build_book(study_id='H', date_from=day(62), date_to=day(66), seed=7, min_n=2)
    assert detail['provenance']['h_reference_book_id'] == h.book_id
    assert build(monkeypatch, frames, closes).to_dict() == wire


def test_book_rejects_corrupted_statistics(monkeypatch):
    frames, closes = history()
    wire = build(monkeypatch, frames, closes).to_dict()
    ok = [(key, block, o) for key, blocks in wire['session_null']['cells'].items() for block, row in blocks.items()
          for o, c in row['outcomes'].items() if c['status'] == 'OK']
    assert ok
    key, block, o = ok[0]
    for field, value in (('p_null', 0.999), ('edge', 0.5), ('z', 9.0), ('verdict', 'above_chance'), ('q', -0.1)):
        bad = copy.deepcopy(wire)
        bad['session_null']['cells'][key][block]['outcomes'][o][field] = value
        with pytest.raises(ValueError):
            ProbabilityBook.from_dict(bad)
    bad = copy.deepcopy(wire)
    bad['session_null']['counts']['tested_cells'] += 1
    with pytest.raises(ValueError):
        ProbabilityBook.from_dict(bad)
    bad = copy.deepcopy(wire)
    del bad['session_null']
    with pytest.raises(ValueError):
        ProbabilityBook.from_dict(bad)


def test_no_lookahead_later_days_do_not_change_the_book(monkeypatch):
    frames, closes = history()
    wire = build(monkeypatch, frames, closes, date_to=day(64)).to_dict()
    changed = dict(frames)
    for n in range(65, 75):
        changed[day(n)] = frames[day(n)].assign(close=frames[day(n)].close * 1.5)
    assert build(monkeypatch, changed, closes, date_to=day(64)).to_dict() == wire


def test_pool_needs_forty_complete_days(monkeypatch):
    frames, closes = history()
    patch(monkeypatch, frames, closes, broken={day(n) for n in range(0, 22)})
    book = runner.build_book(study_id='I', date_from=day(62), date_to=day(62), seed=7, min_n=1,
                             null_variant='M1', null_k=20, null_placebo_seed=None)
    counts = book.to_dict()['session_null']['counts']
    assert counts['samples'] > 0 and counts['null_unavailable'] == 0
    patch(monkeypatch, frames, closes, broken={day(n) for n in range(0, 23)})
    book = runner.build_book(study_id='I', date_from=day(62), date_to=day(62), seed=7, min_n=1,
                             null_variant='M1', null_k=20, null_placebo_seed=None)
    counts = book.to_dict()['session_null']['counts']
    assert counts['null_unavailable'] == counts['samples'] > 0


def test_pure_random_walk_shows_no_systematic_edge(monkeypatch):
    frames, closes = history(days=100, seed=11)
    wire = build(monkeypatch, frames, closes, date_from=day(62), date_to=day(99), null_k=100).to_dict()
    cells = [c for blocks in wire['session_null']['cells'].values() for row in blocks.values()
             for c in row['outcomes'].values() if c['status'] == 'OK']
    assert len(cells) >= 20
    assert abs(np.mean([c['edge'] for c in cells])) < 0.05
    assert wire['session_null']['counts']['significant_cells'] <= max(1, len(cells) // 10)


def test_m2_and_placebo_are_recorded_and_change_results(monkeypatch):
    frames, closes = history()
    base = build(monkeypatch, frames, closes).to_dict()['session_null']
    m2 = build(monkeypatch, frames, closes, null_variant='M2').to_dict()['session_null']
    placebo = build(monkeypatch, frames, closes, null_placebo_seed=5).to_dict()['session_null']
    assert m2['provenance']['variant'] == 'M2' and m2['cells'] != base['cells']
    assert placebo['provenance']['placebo_seed'] == 5 and placebo['cells'] != base['cells']
    assert placebo['provenance']['h_reference_book_id'] == base['provenance']['h_reference_book_id']


def test_study_i_is_opt_in_for_refresh():
    assert 'I' not in parse_studies_arg('all')
    assert parse_studies_arg('') == ['A', 'B', 'C', 'D', 'E', 'F']
    assert parse_studies_arg('I') == ['I']


def test_placebo_chosen_m4_is_the_default_variant(monkeypatch):
    import inspect
    import sys
    from scripts import build_probability_book
    assert inspect.signature(runner.build_book).parameters['null_variant'].default == 'M4'
    monkeypatch.setattr(sys, 'argv', ['build_probability_book.py', '--study', 'I', '--from', day(62), '--to', day(62)])
    assert build_probability_book.parse_args().null_variant == 'M4'


def test_book_i_records_the_placebo_calibration_of_its_variant(monkeypatch):
    frames, closes = history()
    m4 = build(monkeypatch, frames, closes, null_variant='M4').to_dict()['session_null']['provenance']
    assert m4['placebo_reference'] == {
        'report': 'docs/SESSION_NULL_BASELINE_REPORT.md', 'placebo_seeds': [1, 2],
        'abs_z_gt_1_96_share': [0.1207, 0.1452], 'abs_z_p95': 2.682}
    m1 = build(monkeypatch, frames, closes).to_dict()['session_null']['provenance']
    assert m1['placebo_reference'] is None


def test_placebo_reference_rejects_lookalike_seeds(monkeypatch):
    from backend.probability.session_null_book import SessionNullStats
    frames, closes = history()
    detail = build(monkeypatch, frames, closes, null_variant='M4').to_dict()['session_null']
    for seeds in ([True, 2], [1.0, 2.0]):
        bad = copy.deepcopy(detail)
        bad['provenance']['placebo_reference']['placebo_seeds'] = seeds
        with pytest.raises(ValueError):
            SessionNullStats.from_dict(bad)
