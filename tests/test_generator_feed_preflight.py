"""Read-only preflight reports the same window feed exclusions as admission."""
from datetime import datetime, timezone
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import generator_routes as routes


def _timestamp(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


def test_preflight_handles_out_of_range_oi_timestamp(tmp_path, monkeypatch):
    folder = tmp_path / 'btcusdt' / 'oi_history'
    folder.mkdir(parents=True)
    pd.DataFrame({'timestamp': [_timestamp('2026-03-01') * 1_000_000],
                  'sum_open_interest': [100.]}).to_parquet(folder / '2026-03-01.parquet')
    monkeypatch.setattr(routes, '_engine', SimpleNamespace(data_dir=str(tmp_path)))
    app = FastAPI()
    app.include_router(routes.router)
    body = {'strategy_brief': 'scalping', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-01'}}
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_preflight_launch_checks', return_value={'milestone_configured': True,
             'engine_available': True, 'run_in_progress': None, 'config_errors': []}), \
         patch('backend.llm.factory.list_available_providers', return_value=[]), TestClient(app) as client:
        response = client.post('/api/generator/llm/preflight', json=body)
    assert response.status_code == 200, response.text
    assert response.json()['excluded_families']['oi']['ranges'] == [['2026-02-09', '2026-03-01']]


def test_preflight_reports_feed_exclusions_without_admitting(tmp_path, monkeypatch):
    for feed, values in (
        ('oi_history', {'timestamp': [_timestamp('2026-03-01')], 'sum_open_interest': [100.]}),
        ('liquidations', {'timestamp': [_timestamp('2026-03-02')], 'price': [1.], 'quantity': [2.], 'side': ['BUY']}),
    ):
        folder = tmp_path / 'btcusdt' / feed
        folder.mkdir(parents=True)
        pd.DataFrame(values).to_parquet(folder / ('2026-03-01.parquet' if feed == 'oi_history' else '2026-03-02.parquet'))
    monkeypatch.setattr(routes, '_engine', SimpleNamespace(data_dir=str(tmp_path)))
    app = FastAPI()
    app.include_router(routes.router)
    body = {'strategy_brief': 'scalping', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-02'}}
    from backend.backtest import indicator_availability
    scan_threads = []
    original_scan = indicator_availability.generator_feed_coverage
    def scan(*args):
        scan_threads.append(threading.current_thread().name)
        return original_scan(*args)
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_preflight_launch_checks', return_value={'milestone_configured': True,
             'engine_available': True, 'run_in_progress': None, 'config_errors': []}), \
         patch('backend.llm.factory.list_available_providers', return_value=[]), \
         patch.object(indicator_availability, 'generator_feed_coverage', side_effect=scan), \
         patch.object(routes, '_get_storage') as storage, \
         patch.object(routes.subprocess, 'Popen') as spawn, TestClient(app) as client:
        response = client.post('/api/generator/llm/preflight', json=body)
    assert scan_threads and all(name.startswith('asyncio_') for name in scan_threads)
    assert response.status_code == 200, response.text
    exclusions = response.json()['excluded_families']
    assert exclusions['oi']['ranges'] == [['2026-02-09', '2026-02-28'], ['2026-03-02', '2026-03-02']]
    assert exclusions['liquidations']['ranges'] == [['2026-01-30', '2026-03-01']]
    assert all(value['reason'] for value in exclusions.values())
    storage.assert_not_called()
    spawn.assert_not_called()
