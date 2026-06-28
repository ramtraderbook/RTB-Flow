"""Tests for DataDownloader: parquet validation and atomic write safety."""
from __future__ import annotations

import os
import tempfile
from unittest import mock

import pandas as pd
import pytest

from backend.backtest.data_downloader import DataDownloader


# ── _validate_parquet ──────────────────────────────────────────────────────


def test_validate_parquet_valid_file(tmp_path) -> None:
    """A valid parquet with expected columns passes validation via metadata only."""
    path = tmp_path / "valid.parquet"
    df = pd.DataFrame({"timestamp": [1, 2], "price": [100.0, 101.0]})
    df.to_parquet(path, index=False)

    with mock.patch(
        "backend.backtest.data_downloader.pd.read_parquet",
        side_effect=AssertionError("full scan forbidden"),
    ):
        assert DataDownloader._validate_parquet(str(path), ["timestamp", "price"])


def test_validate_parquet_missing_file() -> None:
    """Non-existent path returns False."""
    assert not DataDownloader._validate_parquet("/nonexistent/path.parquet", ["timestamp"])


def test_validate_parquet_missing_column(tmp_path) -> None:
    """A file missing an expected column returns False without full-scanning."""
    path = tmp_path / "missing_col.parquet"
    df = pd.DataFrame({"timestamp": [1], "price": [100.0]})
    df.to_parquet(path, index=False)

    with mock.patch(
        "backend.backtest.data_downloader.pd.read_parquet",
        side_effect=AssertionError("full scan forbidden"),
    ):
        assert not DataDownloader._validate_parquet(
            str(path), ["timestamp", "price", "volume"]
        )


def test_validate_parquet_empty(tmp_path) -> None:
    """An empty parquet file returns False without full-scanning."""
    path = tmp_path / "empty.parquet"
    df = pd.DataFrame(columns=["timestamp", "price"])
    df.to_parquet(path, index=False)

    with mock.patch(
        "backend.backtest.data_downloader.pd.read_parquet",
        side_effect=AssertionError("full scan forbidden"),
    ):
        assert not DataDownloader._validate_parquet(str(path), ["timestamp", "price"])


def test_validate_parquet_corrupt_file(tmp_path) -> None:
    """A corrupt/non-parquet file returns False."""
    path = tmp_path / "corrupt.parquet"
    path.write_bytes(b"this is not a parquet file")

    assert not DataDownloader._validate_parquet(str(path), ["timestamp"])


# ── _write_parquet_atomic ──────────────────────────────────────────────────


def test_write_parquet_atomic_success(tmp_path) -> None:
    """Atomic write creates the final file with correct content."""
    final = tmp_path / "result.parquet"
    df = pd.DataFrame({"timestamp": [1, 2], "value": [10.0, 20.0]})

    DataDownloader._write_parquet_atomic(df, str(final))

    assert final.exists()
    result = pd.read_parquet(final)
    assert len(result) == 2
    assert list(result.columns) == ["timestamp", "value"]


def test_write_parquet_atomic_no_tmp_leftover(tmp_path) -> None:
    """No temp file is left behind after successful write."""
    before = set(os.listdir(str(tmp_path)))
    final = tmp_path / "result.parquet"
    df = pd.DataFrame({"x": [1]})

    DataDownloader._write_parquet_atomic(df, str(final))

    after = set(os.listdir(str(tmp_path)))
    new_files = after - before
    assert new_files == {"result.parquet"}, f"Unexpected files left: {new_files}"


def test_write_parquet_atomic_overwrites_existing(tmp_path) -> None:
    """Atomic write replaces existing file correctly."""
    final = tmp_path / "result.parquet"
    old_df = pd.DataFrame({"timestamp": [999]})
    old_df.to_parquet(final, index=False)

    new_df = pd.DataFrame({"timestamp": [1, 2, 3]})
    DataDownloader._write_parquet_atomic(new_df, str(final))

    result = pd.read_parquet(final)
    assert len(result) == 3
    assert result["timestamp"].tolist() == [1, 2, 3]


def test_write_parquet_atomic_original_preserved_on_failure(tmp_path) -> None:
    """If the write/replace fails for the SAME target path, the original must survive.

    Uses a mocked os.replace to simulate failure during the atomic swap step.
    This proves that a partially-written temp file does not corrupt or replace
    the existing valid parquet at the target path.
    """
    final = tmp_path / "result.parquet"
    original_df = pd.DataFrame({"timestamp": [42]})
    original_df.to_parquet(final, index=False)

    new_df = pd.DataFrame({"timestamp": [1, 2, 3]})

    # Simulate os.replace failure — the temp file is written but cannot be swapped in
    with mock.patch("os.replace", side_effect=OSError("simulated replace failure")):
        with pytest.raises(OSError):
            DataDownloader._write_parquet_atomic(new_df, str(final))

    # Original file must still be intact
    assert final.exists()
    result = pd.read_parquet(final)
    assert len(result) == 1
    assert result["timestamp"].iloc[0] == 42

    # No temp file left behind (the except block cleans it up)
    tmp_files = [f for f in os.listdir(str(tmp_path)) if f != "result.parquet"]
    assert len(tmp_files) == 0, f"Temp files left behind: {tmp_files}"


# ── Klines validation uses actual persisted columns ────────────────────────


def test_validate_parquet_with_actual_kline_columns(tmp_path) -> None:
    """Validation for klines uses metadata/schema, never a pandas full read."""
    path = tmp_path / "klines.parquet"
    # Real kline columns (matching download_klines_1m schema)
    df = pd.DataFrame({
        "open_time": [1700000000000],
        "open": [42000.0],
        "high": [42100.0],
        "low": [41900.0],
        "close": [42050.0],
        "volume": [100.5],
        "close_time": [1700000059999],
        "quote_volume": [4220000.0],
        "trades": [1500],
        "taker_buy_volume": [60.0],
        "taker_buy_quote_volume": [2520000.0],
    })
    df.to_parquet(path, index=False)

    klines_cols = ["open_time", "close_time", "open", "high", "low", "close", "volume"]
    with mock.patch(
        "backend.backtest.data_downloader.pd.read_parquet",
        side_effect=AssertionError("full scan forbidden"),
    ):
        assert DataDownloader._validate_parquet(str(path), klines_cols)


def test_validate_parquet_rejects_non_kline_columns(tmp_path) -> None:
    """A file without kline-specific columns fails kline validation."""
    path = tmp_path / "not_klines.parquet"
    df = pd.DataFrame({"timestamp": [1], "price": [100.0], "quantity": [0.5]})
    df.to_parquet(path, index=False)

    klines_cols = ["open_time", "close_time", "open", "high", "low", "close", "volume"]
    assert not DataDownloader._validate_parquet(str(path), klines_cols)
