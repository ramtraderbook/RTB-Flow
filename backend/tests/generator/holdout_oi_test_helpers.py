"""Archivos OI sintéticos para preflight de tests aislados."""
from datetime import date, timedelta

from backend_nautilus.api import backtest_routes


def seed_holdout_oi(monkeypatch, data_dir, end):
    monkeypatch.setattr(backtest_routes, '_DATA_DIR', data_dir)
    folder = data_dir / 'btcusdt' / 'oi_history'
    folder.mkdir(parents=True, exist_ok=True)
    last = date.fromisoformat(end)
    for offset in range(7):
        (folder / f'{(last - timedelta(days=offset)).isoformat()}.parquet').touch()
