"""Price evidence: unresolvable symlinks are transient only when they hide the day's data."""
import os
from datetime import date

import pandas as pd
import pytest

from backend_nautilus.data.price_evidence import build_price_evidence

DAY = date(2026, 1, 1)
NEXT = date(2026, 1, 2)
SHA = "a" * 64


def _symlink(target, link):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks unavailable: {exc}")


def _valid_day(root):
    start = int(pd.Timestamp(DAY, tz="UTC").timestamp() * 1000)
    pd.DataFrame({"timestamp": [start + 1_000, start + 2_000], "price": [100.0, 101.0]}).to_parquet(
        root / "BTCUSDT-aggTrades-2026-01-01.parquet")


def test_dangling_symlink_beside_a_valid_file_is_ignored(tmp_path):
    _valid_day(tmp_path)
    _symlink(tmp_path / "missing-target", tmp_path / "BTCUSDT-aggTrades-2026-01-01-extra.parquet")
    evidence = build_price_evidence(tmp_path, symbol="BTCUSDT", date_from=DAY, date_to=NEXT, expected_yaml_sha256=SHA)
    assert (float(evidence["min_price"]), float(evidence["max_price"])) == (100.0, 101.0)


def test_only_an_unresolvable_symlink_for_the_day_is_an_os_error(tmp_path):
    _symlink(tmp_path / "loop-b", tmp_path / "BTCUSDT-aggTrades-2026-01-01.parquet")
    _symlink(tmp_path / "BTCUSDT-aggTrades-2026-01-01.parquet", tmp_path / "loop-b")
    with pytest.raises(OSError):
        build_price_evidence(tmp_path, symbol="BTCUSDT", date_from=DAY, date_to=NEXT, expected_yaml_sha256=SHA)
