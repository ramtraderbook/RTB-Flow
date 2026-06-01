from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_module():
    module_path = Path(__file__).resolve().parents[2] / "scripts" / "convert_aggTrades_to_catalog.py"
    spec = importlib.util.spec_from_file_location("convert_aggTrades_to_catalog", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_should_skip_day_when_marker_matches_source(tmp_path):
    mod = _load_module()
    day = "2026-03-10"
    symbol = "btcusdt"
    parquet = tmp_path / "data" / symbol / "aggTrades" / f"{day}.parquet"
    parquet.parent.mkdir(parents=True, exist_ok=True)
    parquet.write_bytes(b"abc")

    payload = mod._build_marker_payload(day=day, symbol=symbol, parquet_path=parquet)
    mod._mark_converted(str(tmp_path), day, payload)

    assert mod._should_skip_day(
        catalog_dir=str(tmp_path),
        day_str=day,
        symbol=symbol,
        parquet_path=parquet,
        force=False,
    )


def test_should_not_skip_when_source_signature_changes(tmp_path):
    mod = _load_module()
    day = "2026-03-10"
    symbol = "btcusdt"
    parquet = tmp_path / "data" / symbol / "aggTrades" / f"{day}.parquet"
    parquet.parent.mkdir(parents=True, exist_ok=True)
    parquet.write_bytes(b"abc")

    payload = mod._build_marker_payload(day=day, symbol=symbol, parquet_path=parquet)
    mod._mark_converted(str(tmp_path), day, payload)

    parquet.write_bytes(b"changed")

    assert not mod._should_skip_day(
        catalog_dir=str(tmp_path),
        day_str=day,
        symbol=symbol,
        parquet_path=parquet,
        force=False,
    )
