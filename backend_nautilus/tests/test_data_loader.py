"""Focused tests for Nautilus DataLoader availability validation."""

from __future__ import annotations

from unittest import mock
from datetime import datetime, timezone

import pandas as pd

from backend_nautilus.backtest.data_loader import DataLoader


def _ts_ms(value: str) -> int:
    return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp() * 1000)


def test_validate_parquet_structural_valid_file_uses_metadata_only(tmp_path) -> None:
    path = tmp_path / "valid.parquet"
    pd.DataFrame({"timestamp": [1], "price": [100.0]}).to_parquet(path, index=False)

    with mock.patch(
        "backend_nautilus.backtest.data_loader.pd.read_parquet",
        side_effect=AssertionError("full scan forbidden"),
    ):
        assert DataLoader._validate_parquet_structural(
            str(path), expected_columns=["timestamp", "price"]
        )


def test_check_data_availability_rejects_wrong_schema_in_precise_mode(tmp_path) -> None:
    loader = DataLoader(data_dir=str(tmp_path))
    agg_dir = tmp_path / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    pd.DataFrame({"wrong": [1], "price": [100.0]}).to_parquet(
        agg_dir / "2026-06-27.parquet", index=False
    )

    with mock.patch(
        "backend_nautilus.backtest.data_loader.pd.read_parquet",
        side_effect=AssertionError("full scan forbidden"),
    ):
        availability = loader.check_data_availability(
            "2026-06-27", "2026-06-27", "precise"
        )

    assert availability["available_days"] == []
    assert availability["missing_days"] == ["2026-06-27"]
    assert availability["complete"] is False


def test_check_data_availability_rejects_wrong_schema_in_full_mode_secondary_path(
    tmp_path,
) -> None:
    loader = DataLoader(data_dir=str(tmp_path))
    root = tmp_path / "btcusdt"
    agg_dir = root / "aggTrades"
    depth_dir = root / "depth_snapshots"
    agg_dir.mkdir(parents=True)
    depth_dir.mkdir(parents=True)

    pd.DataFrame(
        {
            "timestamp": [1],
            "price": [100.0],
            "quantity": [0.1],
            "is_buyer_maker": [True],
        }
    ).to_parquet(agg_dir / "2026-06-27.parquet", index=False)
    pd.DataFrame({"open_time": [1], "close": [100.0]}).to_parquet(
        depth_dir / "2026-06-27.parquet", index=False
    )

    with mock.patch(
        "backend_nautilus.backtest.data_loader.pd.read_parquet",
        side_effect=AssertionError("full scan forbidden"),
    ):
        availability = loader.check_data_availability(
            "2026-06-27", "2026-06-27", "full"
        )

    assert availability["available_days"] == []
    assert availability["missing_days"] == ["2026-06-27"]
    assert availability["complete"] is False


def test_check_data_availability_rejects_timestamp_only_depth_snapshot_file(tmp_path) -> None:
    loader = DataLoader(data_dir=str(tmp_path))
    root = tmp_path / "btcusdt"
    agg_dir = root / "aggTrades"
    depth_dir = root / "depth_snapshots"
    agg_dir.mkdir(parents=True)
    depth_dir.mkdir(parents=True)

    pd.DataFrame(
        {
            "timestamp": [1],
            "price": [100.0],
            "quantity": [0.1],
            "is_buyer_maker": [True],
        }
    ).to_parquet(agg_dir / "2026-06-27.parquet", index=False)
    pd.DataFrame({"timestamp": [1]}).to_parquet(
        depth_dir / "2026-06-27.parquet", index=False
    )

    with mock.patch(
        "backend_nautilus.backtest.data_loader.pd.read_parquet",
        side_effect=AssertionError("full scan forbidden"),
    ):
        availability = loader.check_data_availability(
            "2026-06-27", "2026-06-27", "full"
        )

    assert availability["available_days"] == []
    assert availability["missing_days"] == ["2026-06-27"]
    assert availability["complete"] is False


def test_get_available_ranges_excludes_recovery_sidecars(tmp_path) -> None:
    loader = DataLoader(data_dir=str(tmp_path))
    depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
    depth_dir.mkdir(parents=True)

    pd.DataFrame({"timestamp": [1], "mark_price": [100.0]}).to_parquet(
        depth_dir / "2026-06-27.parquet", index=False
    )
    pd.DataFrame({"timestamp": [2], "mark_price": [101.0]}).to_parquet(
        depth_dir / "2026-06-26.recovery_1.parquet", index=False
    )
    pd.DataFrame({"timestamp": [3], "mark_price": [102.0]}).to_parquet(
        depth_dir / "2026-06-28.recovery_2.parquet", index=False
    )

    ranges = loader.get_available_ranges(symbol="btcusdt")

    assert ranges["depth"]["from"] == "2026-06-27"
    assert ranges["depth"]["to"] == "2026-06-27"
    assert ranges["depth"]["days"] == 1


def test_check_data_availability_accepts_snake_case_oi_history_schema(tmp_path) -> None:
    path = tmp_path / "2026-06-27.parquet"

    pd.DataFrame(
        {
            "timestamp": [1],
            "sum_open_interest": [100.0],
            "sum_open_interest_value": [200.0],
        }
    ).to_parquet(path, index=False)

    with mock.patch(
        "backend_nautilus.backtest.data_loader.pd.read_parquet",
        side_effect=AssertionError("full scan forbidden"),
    ):
        assert DataLoader._validate_parquet_structural(
            str(path),
            expected_columns=DataLoader._AVAILABILITY_SCHEMA_COLUMNS["oi_history"],
        )


def test_load_agg_trades_before_reads_bounded_utc_days_and_strict_boundary(tmp_path) -> None:
    loader = DataLoader(data_dir=str(tmp_path))
    agg_dir = tmp_path / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    pd.DataFrame(
        {
            "timestamp": [_ts_ms("2026-06-26T23:00:00")],
            "price": [1.0],
            "quantity": [0.1],
            "is_buyer_maker": [False],
        }
    ).to_parquet(agg_dir / "2026-06-26.parquet", index=False)
    pd.DataFrame(
        {
            "timestamp": [_ts_ms("2026-06-27T13:00:00"), _ts_ms("2026-06-27T23:59:59")],
            "price": [2.0, 3.0],
            "quantity": [0.2, 0.3],
            "is_buyer_maker": [True, False],
        }
    ).to_parquet(agg_dir / "2026-06-27.parquet", index=False)
    pd.DataFrame(
        {
            "timestamp": [_ts_ms("2026-06-28T00:00:00"), _ts_ms("2026-06-28T00:00:01")],
            "price": [4.0, 5.0],
            "quantity": [0.4, 0.5],
            "is_buyer_maker": [True, False],
        }
    ).to_parquet(agg_dir / "2026-06-28.parquet", index=False)

    df = loader.load_agg_trades_before(
        replay_start_ms=_ts_ms("2026-06-28T00:00:00"),
        lookback_days=1,
    )

    assert df["timestamp"].tolist() == [
        _ts_ms("2026-06-27T13:00:00"),
        _ts_ms("2026-06-27T23:59:59"),
    ]
    assert df["price"].tolist() == [2.0, 3.0]


def test_load_agg_trades_before_includes_same_day_pre_start_rows(tmp_path) -> None:
    loader = DataLoader(data_dir=str(tmp_path))
    agg_dir = tmp_path / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    pd.DataFrame(
        {
            "timestamp": [
                _ts_ms("2026-06-28T11:59:59"),
                _ts_ms("2026-06-28T12:00:00"),
            ],
            "price": [10.0, 11.0],
            "quantity": [1.0, 1.1],
            "is_buyer_maker": [False, True],
        }
    ).to_parquet(agg_dir / "2026-06-28.parquet", index=False)

    df = loader.load_agg_trades_before(
        replay_start_ms=_ts_ms("2026-06-28T12:00:00"),
        lookback_days=1,
    )

    assert df["timestamp"].tolist() == [_ts_ms("2026-06-28T11:59:59")]
    assert df["price"].tolist() == [10.0]
