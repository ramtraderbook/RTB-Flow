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


# ── download_agg_trades deterministic same-ms tie-breaking ──────────────────


def test_download_agg_trades_same_millisecond_burst_sorted_by_agg_trade_id(tmp_path) -> None:
    """Same-millisecond trade bursts are deterministically tie-broken by agg_trade_id."""
    import asyncio
    import io
    import zipfile

    day = "2026-03-10"
    base_ts = int(pd.Timestamp(day, tz="UTC").timestamp() * 1000)
    burst_ts = base_ts + 5000

    # Mix out-of-order timestamps and a 40-trade same-millisecond burst (including scrambled IDs).
    burst_ids = list(range(1020, 1041)) + list(range(1001, 1020))[::-1]
    csv_rows = [
        {
            "agg_trade_id": 1041,
            "price": 51041.0,
            "quantity": 0.05,
            "first_trade_id": 2041,
            "last_trade_id": 2041,
            "transact_time": base_ts + 86399000,
            "is_buyer_maker": True,
        },
        {
            "agg_trade_id": 1000,
            "price": 51000.0,
            "quantity": 0.01,
            "first_trade_id": 2000,
            "last_trade_id": 2000,
            "transact_time": base_ts + 1000,
            "is_buyer_maker": False,
        },
    ]
    for tid in burst_ids:
        csv_rows.append({
            "agg_trade_id": tid,
            "price": 50000.0 + tid,
            "quantity": 0.02,
            "first_trade_id": 1000 + tid,
            "last_trade_id": 1000 + tid,
            "transact_time": burst_ts,
            "is_buyer_maker": bool(tid % 2),
        })

    csv_buf = io.StringIO()
    pd.DataFrame(csv_rows).to_csv(csv_buf, index=False)
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"BTCUSDT-aggTrades-{day}.csv", csv_buf.getvalue())

    fake_response = mock.Mock()
    fake_response.status_code = 200
    fake_response.content = zip_buf.getvalue()
    fake_response.raise_for_status = mock.Mock()

    async def fake_get(self_client, url, *args, **kwargs):
        return fake_response

    downloader = DataDownloader(data_dir=str(tmp_path), symbol="BTCUSDT")
    with mock.patch("backend.backtest.data_downloader.httpx.AsyncClient.get", new=fake_get):
        summary = asyncio.run(downloader.download_agg_trades(day, day))

    assert summary == {"days_downloaded": 1, "days_skipped": 0, "total_trades": 42}
    out_parquet = tmp_path / "btcusdt" / "aggTrades" / f"{day}.parquet"
    persisted = pd.read_parquet(out_parquet)
    assert persisted["agg_trade_id"].tolist() == list(range(1000, 1042))
    assert persisted["timestamp"].is_monotonic_increasing
    burst_slice = persisted[persisted["timestamp"] == burst_ts]
    assert len(burst_slice) == 40
    assert burst_slice["agg_trade_id"].tolist() == list(range(1001, 1041))
    assert burst_slice["price"].tolist() == [50000.0 + tid for tid in range(1001, 1041)]
