from datetime import date

import pandas as pd
import pytest

from backend_nautilus.data.price_evidence import (
    build_price_evidence,
    verify_price_evidence,
)


def test_temp_parquet_envelope_is_content_bound_and_verifiable(tmp_path):
    root = tmp_path / "aggTrades"
    root.mkdir()
    path = root / "2026-01-01.parquet"
    pd.DataFrame(
        {"timestamp": [1767225600000, 1767225601000], "price": [80000.0, 81000.0]}
    ).to_parquet(path)
    receipt = build_price_evidence(
        root,
        symbol="BTCUSDT",
        date_from=date(2026, 1, 1),
        date_to=date(2026, 1, 2),
        expected_yaml_sha256="a" * 64,
    )
    assert receipt["min_price"] == "80000.0"
    assert receipt["max_price"] == "81000.0"
    assert verify_price_evidence(receipt, root, expected_yaml_sha256="a" * 64)


def test_missing_day_and_mutated_file_fail_closed(tmp_path):
    root = tmp_path / "aggTrades"
    root.mkdir()
    with pytest.raises(ValueError, match="coverage"):
        build_price_evidence(
            root,
            symbol="BTCUSDT",
            date_from=date(2026, 1, 1),
            date_to=date(2026, 1, 2),
            expected_yaml_sha256="a" * 64,
        )


def test_exact_seven_day_price_coverage(tmp_path):
    root = tmp_path / "aggTrades"
    root.mkdir()
    start = date(2026, 1, 1)
    for offset in range(7):
        day = start.fromordinal(start.toordinal() + offset)
        pd.DataFrame(
            {
                "timestamp": [int(pd.Timestamp(day, tz="UTC").timestamp() * 1000)],
                "price": [80_000.0 + offset],
            }
        ).to_parquet(root / f"{day.isoformat()}.parquet")

    receipt = build_price_evidence(
        root,
        symbol="BTCUSDT",
        date_from=start,
        date_to=date(2026, 1, 8),
        expected_yaml_sha256="a" * 64,
        required_days=7,
    )
    assert len(receipt["files"]) == 7
    assert verify_price_evidence(
        receipt, root, expected_yaml_sha256="a" * 64, required_days=7
    )

    with pytest.raises(ValueError, match="exactly 7"):
        build_price_evidence(
            root,
            symbol="BTCUSDT",
            date_from=start,
            date_to=date(2026, 1, 7),
            expected_yaml_sha256="a" * 64,
            required_days=7,
        )
