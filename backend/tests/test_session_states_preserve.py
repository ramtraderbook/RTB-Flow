"""Pinned pre-H deterministic A-G fixture output, excluding identity."""
import hashlib
import json
import pytest
import pandas as pd
from backend.probability import runner
from backend.probability.studies import seasonal
from backend.probability.calendar import date_str_to_day_start_ms


@pytest.mark.parametrize('study,expected', [
    ('A', '4ca1a3a25f66c0e180c3fb7a43108f361b74cef6b1776c7345a2e9eb27ba1f3a'),
    ('B', 'fc188345bbcf3025a54c97975af7e8167ddd10093bcaf2abe926efe20ab5298b'),
    ('C', 'bdc5028b3d6ecb1ab57344cdd77e00fb7ac39b8faad4e98e1918cc02a52ce88a'),
    ('D', '8fe074a32d051131a4f55931aff1e93c723f206970abda7695a3b69171479a42'),
    ('E', '58066d6a0aef916cb6e6eaa1f5c3a011e210bb7630cf0034a9c8cb65137ee75d'),
    ('F', '27641d264b5be83435897ed69c338911b838962eb43742b9439d8c4b9c5fffd0'),
    ('G', '7cbca3371362ea97b1ca542e47a8766310ec14b52d420786b49e1b49b3af5165'),
])
def test_pre_h_statistical_output(monkeypatch, study, expected):
    start = date_str_to_day_start_ms('2026-04-03')
    prior = [(start, {'val_1D': 90, 'vpoc_1D': 100, 'vah_1D': 110})]
    bars = [(start + (i + 1) * 300000, {'ohlcv_5m_open': 100,
             'ohlcv_5m_high': 111 if i == 1 else 101, 'ohlcv_5m_low': 99,
             'ohlcv_5m_close': 100}) for i in range(288)]
    monkeypatch.setattr(runner, '_resolve_day_snapshots',
                        lambda day, **kwargs: prior if day == '2026-04-02' else bars)
    monkeypatch.setattr(seasonal, 'load_klines_1m_fn', lambda *args, **kwargs: pd.DataFrame(
        [{'open_time': start + i * 60000, 'open': 100, 'close': 100} for i in range(1440)]))
    book = runner.build_book(study_id=study, date_from='2026-04-03', date_to='2026-04-03',
                             seed=1, min_n=1, source='klines').to_dict()
    for key in ('book_id', 'code_hash', 'built_at'):
        book.pop(key)
    digest = hashlib.sha256(json.dumps(book, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    assert digest == expected
