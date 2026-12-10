"""Coverage is based on readable Nautilus feed data, not fixed dates."""
from datetime import datetime, timezone

import pandas as pd
import pytest

from backend.backtest import indicator_availability


def generator_feed_coverage(*args):
    return indicator_availability.generator_feed_coverage(*args)


def _timestamp(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


def _parquet(root, family, day, rows):
    directory = root / 'btcusdt' / family
    directory.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(directory / f'{day}.parquet')


def test_coverage_counts_content_and_missing_days(tmp_path):
    _parquet(tmp_path, 'oi_history', '2026-03-01', {'timestamp': [_timestamp('2026-03-01')], 'sumOpenInterest': [100.]})
    _parquet(tmp_path, 'liquidations', '2026-03-02', {'timestamp': [_timestamp('2026-03-02')], 'price': [1.], 'quantity': [2.], 'side': ['BUY']})
    result = generator_feed_coverage(tmp_path, '2026-03-01', '2026-03-03')
    assert result['oi'] == {'covered_days': ['2026-03-01'], 'missing_days': ['2026-03-02', '2026-03-03']}
    assert result['liquidations'] == {'covered_days': ['2026-03-02'], 'missing_days': ['2026-03-01', '2026-03-03']}


def test_invalid_or_empty_feed_is_not_coverage(tmp_path):
    _parquet(tmp_path, 'oi_history', '2026-03-01', {'timestamp': [_timestamp('2026-03-01')], 'wrong': [1.]})
    _parquet(tmp_path, 'liquidations', '2026-03-01', {'timestamp': [], 'price': [], 'quantity': [], 'side': []})
    result = generator_feed_coverage(tmp_path, '2026-03-01', '2026-03-01')
    assert result['oi']['missing_days'] == ['2026-03-01']
    assert result['liquidations']['missing_days'] == ['2026-03-01']


def test_liquidation_invalid_price_does_not_count_as_coverage(tmp_path):
    _parquet(tmp_path, 'liquidations', '2026-03-01', {
        'timestamp': [_timestamp('2026-03-01')], 'price': ['not-a-price'],
        'quantity': [2.], 'side': ['BUY'],
    })
    result = generator_feed_coverage(tmp_path, '2026-03-01', '2026-03-01')
    assert result['liquidations']['missing_days'] == ['2026-03-01']


def test_reversed_window_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        generator_feed_coverage(tmp_path, '2026-03-02', '2026-03-01')
