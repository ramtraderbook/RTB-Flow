"""Focused tests for Nautilus DataLoader availability validation."""

from __future__ import annotations

from unittest import mock

import pandas as pd

from backend_nautilus.backtest.data_loader import DataLoader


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
