"""Tests for DataLoader.load_depth()/iter_depth() — streams BucketedDepthSnapshot alongside trades.

Cubre spec "Depth Loader Streaming": (a) depth+trades disponibles para la misma
ventana, ambos no vacios y ordenados por ts_init; (b) rango con solo aggTrades
(sin parquet de depth_snapshots) retorna depth vacio sin lanzar excepcion, y la
carga de trades no se ve afectada.
"""

from __future__ import annotations

import pandas as pd

from backend_nautilus.backtest.data_loader import DataLoader
from backend_nautilus.data.depth_data import BucketedDepthSnapshot


def _write_depth_snapshot(path, n_rows: int = 3, start_ts_ms: int = 1_768_000_000_000):
    rows = []
    for r in range(n_rows):
        ts_ms = start_ts_ms + r * 1000
        row = {"timestamp": ts_ms, "mark_price": 70200.5}
        for i in range(20):
            row[f"bid_price_{i}"] = 70200.0 - i * 100.0
            row[f"bid_qty_{i}"] = round(1.0 + i * 0.01, 3)
            row[f"ask_price_{i}"] = 70300.0 + i * 100.0
            row[f"ask_qty_{i}"] = round(2.0 + i * 0.01, 3)
        rows.append(row)
    pd.DataFrame(rows).to_parquet(path, index=False)


def _write_agg_trades(path, n_rows: int = 3, start_ts_ms: int = 1_768_000_000_000):
    rows = []
    for r in range(n_rows):
        rows.append(
            {
                "timestamp": start_ts_ms + r * 1000,
                "price": 70200.0 + r,
                "quantity": 0.01,
                "is_buyer_maker": bool(r % 2),
            }
        )
    pd.DataFrame(rows).to_parquet(path, index=False)


class TestDepthAndTradesSameWindow:
    def test_depth_and_trades_both_load_nonempty_sorted(self, tmp_path):
        loader = DataLoader(data_dir=str(tmp_path))
        depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
        trades_dir = tmp_path / "btcusdt" / "aggTrades"
        depth_dir.mkdir(parents=True)
        trades_dir.mkdir(parents=True)

        _write_depth_snapshot(depth_dir / "2026-06-27.parquet", n_rows=5)
        _write_agg_trades(trades_dir / "2026-06-27.parquet", n_rows=5)

        depths = loader.load_depth("2026-06-27", "2026-06-27", symbol="btcusdt")
        trades = loader.load_agg_trades("2026-06-27", "2026-06-27", symbol="btcusdt")

        assert len(depths) == 5
        assert all(isinstance(d, BucketedDepthSnapshot) for d in depths)
        assert not trades.empty

        ts_inits = [d.ts_init for d in depths]
        assert ts_inits == sorted(ts_inits)

    def test_iter_depth_yields_same_count_as_load_depth(self, tmp_path):
        loader = DataLoader(data_dir=str(tmp_path))
        depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
        depth_dir.mkdir(parents=True)
        _write_depth_snapshot(depth_dir / "2026-06-27.parquet", n_rows=4)

        streamed = list(loader.iter_depth("2026-06-27", "2026-06-27", symbol="btcusdt"))
        materialized = loader.load_depth("2026-06-27", "2026-06-27", symbol="btcusdt")

        assert len(streamed) == 4
        assert len(materialized) == 4


class TestMissingDepthDoesNotBreakTrades:
    def test_trades_only_range_returns_empty_depth_without_raising(self, tmp_path):
        loader = DataLoader(data_dir=str(tmp_path))
        trades_dir = tmp_path / "btcusdt" / "aggTrades"
        trades_dir.mkdir(parents=True)
        _write_agg_trades(trades_dir / "2026-06-27.parquet", n_rows=3)
        # No depth_snapshots dir/file created at all for this range.

        depths = loader.load_depth("2026-06-27", "2026-06-27", symbol="btcusdt")
        trades = loader.load_agg_trades("2026-06-27", "2026-06-27", symbol="btcusdt")

        assert depths == []
        assert not trades.empty
        assert len(trades) == 3

    def test_iter_depth_missing_dir_entirely_yields_nothing(self, tmp_path):
        loader = DataLoader(data_dir=str(tmp_path))
        # tmp_path has no btcusdt/depth_snapshots directory at all.

        results = list(loader.iter_depth("2026-06-27", "2026-06-27", symbol="btcusdt"))

        assert results == []
