"""Archivos OI sintéticos para preflight de tests aislados."""
from datetime import date, timedelta

from backend_nautilus.api import backtest_routes
from backend_nautilus.api.fresh_run_artifacts import FRESH_PREROLL_DAYS


def seed_holdout_oi(monkeypatch, data_dir, end):
    monkeypatch.setattr(backtest_routes, '_DATA_DIR', data_dir)
    folder = data_dir / 'btcusdt' / 'oi_history'
    folder.mkdir(parents=True, exist_ok=True)
    last = date.fromisoformat(end)
    trades = data_dir / 'btcusdt' / 'aggTrades'
    trades.mkdir(parents=True, exist_ok=True)
    for offset in range(7 + FRESH_PREROLL_DAYS):
        name = f'{(last - timedelta(days=offset)).isoformat()}.parquet'
        (folder / name).touch()
        (trades / name).touch()
