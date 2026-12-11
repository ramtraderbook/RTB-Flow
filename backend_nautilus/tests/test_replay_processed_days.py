import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from scripts import run_backtest_nautilus as runner


def ms(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


class Engine:
    def __init__(self, fail=False):
        self.fail = fail
        self.runs = 0

    def add_data(self, data, **kwargs):
        pass

    def sort_data(self):
        pass

    def run(self, **kwargs):
        self.runs += 1
        if self.fail:
            raise RuntimeError('engine failed')

    def clear_data(self):
        pass


def test_chunk_loop_records_only_successfully_consumed_in_window_ticks(monkeypatch):
    from backend_nautilus.data import catalog_helpers

    monkeypatch.setattr(catalog_helpers, 'bars_from_df', lambda *a, **k: [])
    monkeypatch.setattr(catalog_helpers, 'trade_ticks_from_df', lambda df, instrument: [
        SimpleNamespace(ts_event=int(t) * 1_000_000, price=1) for t in df.timestamp
    ])
    days = set()
    engine = Engine()
    start = ms('2026-01-01')
    runner._run_day_chunked_by_subwindow(
        engine=engine, instrument=None,
        df=pd.DataFrame({'timestamp': [start, start + 1000, ms('2026-01-04')]}),
        day_str='2026-01-01', day_start_ms=start, feed_bracket_quotes=False,
        depth_active=False, raw_l2_active=False, data_dir='', symbol='btcusdt',
        last_tick_price=None, last_tick_ts_ns=None, processed_days=days,
        replay_start_ns=start * 1_000_000, replay_end_ns=ms('2026-01-04') * 1_000_000,
    )
    assert days == {'2026-01-01'}
    assert engine.runs >= 1


def test_failed_consumption_does_not_record_ticks(monkeypatch):
    from backend_nautilus.data import catalog_helpers
    monkeypatch.setattr(catalog_helpers, 'bars_from_df', lambda *a, **k: [])
    monkeypatch.setattr(catalog_helpers, 'trade_ticks_from_df', lambda df, instrument: [
        SimpleNamespace(ts_event=int(t) * 1_000_000, price=1) for t in df.timestamp
    ])
    start = ms('2026-01-01')
    days = set()
    with pytest.raises(RuntimeError, match='engine failed'):
        runner._run_day_chunked_by_subwindow(
            engine=Engine(fail=True), instrument=None, df=pd.DataFrame({'timestamp': [start]}),
            day_str='2026-01-01', day_start_ms=start, feed_bracket_quotes=False,
            depth_active=False, raw_l2_active=False, data_dir='', symbol='btcusdt',
            last_tick_price=None, last_tick_ts_ns=None, processed_days=days,
            replay_start_ns=start * 1_000_000, replay_end_ns=ms('2026-01-02') * 1_000_000,
        )
    assert days == set()


def test_processed_days_survive_metrics_persistence(tmp_path):
    metrics = {'processed_aggtrade_days_utc': ['2026-01-01', '2026-01-03']}
    runner._save_outputs(
        out_dir=str(tmp_path), strategy_name='synthetic', date_from='2026-01-01',
        date_to='2026-01-03', capital=1000, leverage=1, slippage_pct=0,
        fees_pct=0, execution_mode='nautilus_trade_fill', trades=[],
        metrics=metrics, equity_curve=[],
    )
    saved = json.loads((tmp_path / 'metrics.json').read_text(encoding='utf-8'))
    assert saved['processed_aggtrade_days_utc'] == ['2026-01-01', '2026-01-03']
