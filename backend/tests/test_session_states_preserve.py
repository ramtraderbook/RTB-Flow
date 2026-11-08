"""Pinned pre-H deterministic B/G fixture output, excluding identity."""
import hashlib
import json
import pytest
from backend.probability import runner
from backend.probability.calendar import date_str_to_day_start_ms


@pytest.mark.parametrize('study,expected', [('B', 'fc188345bbcf3025a54c97975af7e8167ddd10093bcaf2abe926efe20ab5298b'), ('G', '7cbca3371362ea97b1ca542e47a8766310ec14b52d420786b49e1b49b3af5165')])
def test_pre_h_statistical_output(monkeypatch, study, expected):
    start = date_str_to_day_start_ms('2026-04-03')
    prior = [(start, {'val_1D': 90, 'vpoc_1D': 100, 'vah_1D': 110})]
    bars = [(start + (i + 1) * 300000, {'ohlcv_5m_open': 100,
             'ohlcv_5m_high': 111 if i == 1 else 101, 'ohlcv_5m_low': 99,
             'ohlcv_5m_close': 100}) for i in range(288)]
    monkeypatch.setattr(runner, '_resolve_day_snapshots',
                        lambda day, **kwargs: prior if day == '2026-04-02' else bars)
    book = runner.build_book(study_id=study, date_from='2026-04-03', date_to='2026-04-03',
                             seed=1, min_n=1, source='klines').to_dict()
    for key in ('book_id', 'code_hash', 'built_at'):
        book.pop(key)
    digest = hashlib.sha256(json.dumps(book, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    assert digest == expected
