"""Trade-count warmup must use aggTrade events, never kline executions."""
import pandas as pd

from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor
from backend_nautilus.registry.adapter import RegistryAdapter


def test_warmup_uses_aggtrades_and_excludes_forming_bars(tmp_path):
    base = 1_735_689_600_000
    klines = tmp_path / 'btcusdt' / 'klines_1m'
    agg = tmp_path / 'btcusdt' / 'aggTrades'
    klines.mkdir(parents=True)
    agg.mkdir(parents=True)
    pd.DataFrame({'open_time': [base + i * 60_000 for i in range(11)],
                  'volume': [1.0] * 10 + [1000.0], 'trades': [100] * 11}).to_parquet(klines / '2025-01-01.parquet')
    pd.DataFrame({'timestamp': [base + 1, base + 2, base + 300_001, base + 600_001]}).to_parquet(agg / '2025-01-01.parquet')
    registry = RegistryAdapter()
    actor = GeneralAccumulatorsActor(registry, data_dir=tmp_path)
    actor._seed_all(base + 630_000)
    assert registry.get('trades_5m') == 1
    assert registry.get('volume_5m') == 5.0


def test_missing_aggtrades_never_seeds_kline_counts(tmp_path):
    base = 1_735_689_600_000
    klines = tmp_path / 'btcusdt' / 'klines_1m'
    klines.mkdir(parents=True)
    pd.DataFrame({'open_time': [base + i * 60_000 for i in range(5)], 'volume': [1.0] * 5, 'trades': [99] * 5}).to_parquet(klines / '2025-01-01.parquet')
    registry = RegistryAdapter()
    actor = GeneralAccumulatorsActor(registry, data_dir=tmp_path)
    actor._seed_all(base + 300_000)
    assert registry.get('volume_5m') == 5.0
    assert registry.get('trades_5m') is None


def test_aggtrade_seed_without_klines_missing_days_and_boundary(tmp_path):
    base = 1_735_689_600_000
    day = 86_400_000
    agg = tmp_path / 'btcusdt' / 'aggTrades'
    agg.mkdir(parents=True)
    # Missing Jan 2; Jan 3 closes exactly at the replay start.
    pd.DataFrame({'timestamp': [base + 1, base + 2]}).to_parquet(agg / '2025-01-01.parquet')
    pd.DataFrame({'timestamp': [base + 2 * day + 1, base + 3 * day - 1]}).to_parquet(agg / '2025-01-03.parquet')
    pd.DataFrame({'timestamp': [base + 3 * day]}).to_parquet(agg / '2025-01-04.parquet')
    registry = RegistryAdapter()
    actor = GeneralAccumulatorsActor(registry, data_dir=tmp_path)
    actor._seed_all(base + 3 * day)
    assert registry.get('trades_1D') == 2
    assert actor._trades.get_history('1D') == [{'trade_count': 2}, {'trade_count': 2}]
    assert registry.get('volume_1D') is None


def test_partial_day_and_out_of_day_rows_are_filtered(tmp_path):
    base = 1_735_689_600_000
    day = 86_400_000
    agg = tmp_path / 'btcusdt' / 'aggTrades'
    agg.mkdir(parents=True)
    pd.DataFrame({'timestamp': [base - 1, base + 1, base + day]}).to_parquet(agg / '2025-01-01.parquet')
    pd.DataFrame({'timestamp': [base + day + 1, base + day + 300_001, base + day + 600_000]}).to_parquet(agg / '2025-01-02.parquet')
    registry = RegistryAdapter()
    actor = GeneralAccumulatorsActor(registry, data_dir=tmp_path)
    actor._seed_all(base + day + 600_000)
    assert registry.get('trades_1D') == 1
    assert actor._trades.get_history('5m')[-2:] == [{'trade_count': 1}, {'trade_count': 1}]


def test_corrupt_aggtrade_file_is_skipped_not_fatal(tmp_path):
    """Review advisory R3/R4: one unreadable daily file shortens the history; start never aborts."""
    base = 1_735_689_600_000
    day = 86_400_000
    agg = tmp_path / 'btcusdt' / 'aggTrades'
    agg.mkdir(parents=True)
    pd.DataFrame({'timestamp': [base + 1, base + 2]}).to_parquet(agg / '2025-01-01.parquet')
    (agg / '2025-01-02.parquet').write_bytes(b'not a parquet file')
    registry = RegistryAdapter()
    actor = GeneralAccumulatorsActor(registry, data_dir=tmp_path)
    actor._seed_all(base + 2 * day)
    assert actor._trades.get_history('1D') == [{'trade_count': 2}]
