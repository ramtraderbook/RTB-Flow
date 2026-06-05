from __future__ import annotations

from pathlib import Path

import pytest

from backend_nautilus.tests.fixtures import fixture_data


def _touch(base: Path, rel: str) -> None:
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("fixture", encoding="utf-8")


def test_resolve_data_dir_prefers_local(monkeypatch, tmp_path):
    required = "btcusdt/aggTrades/2026-03-10.parquet"
    local = tmp_path / "local"
    fixture = tmp_path / "fixture"
    _touch(local, required)
    _touch(fixture, required)

    monkeypatch.setattr(fixture_data, "LOCAL_DATA_DIR", local)
    monkeypatch.setattr(fixture_data, "FIXTURE_DATA_DIR", fixture)
    monkeypatch.delenv(fixture_data.FORCE_FIXTURE_ENV, raising=False)

    assert fixture_data.resolve_data_dir([required]) == local


def test_resolve_data_dir_falls_back_to_fixture(monkeypatch, tmp_path):
    required = "btcusdt/aggTrades/2026-03-10.parquet"
    local = tmp_path / "local"
    fixture = tmp_path / "fixture"
    _touch(fixture, required)

    monkeypatch.setattr(fixture_data, "LOCAL_DATA_DIR", local)
    monkeypatch.setattr(fixture_data, "FIXTURE_DATA_DIR", fixture)
    monkeypatch.delenv(fixture_data.FORCE_FIXTURE_ENV, raising=False)

    assert fixture_data.resolve_data_dir([required]) == fixture


def test_resolve_data_dir_can_force_fixture(monkeypatch, tmp_path):
    required = "btcusdt/aggTrades/2026-03-10.parquet"
    local = tmp_path / "local"
    fixture = tmp_path / "fixture"
    _touch(local, required)
    _touch(fixture, required)

    monkeypatch.setattr(fixture_data, "LOCAL_DATA_DIR", local)
    monkeypatch.setattr(fixture_data, "FIXTURE_DATA_DIR", fixture)
    monkeypatch.setenv(fixture_data.FORCE_FIXTURE_ENV, "1")

    assert fixture_data.resolve_data_dir([required]) == fixture


def test_resolve_data_dir_raises_when_missing(monkeypatch, tmp_path):
    required = "btcusdt/aggTrades/2026-03-10.parquet"
    monkeypatch.setattr(fixture_data, "LOCAL_DATA_DIR", tmp_path / "local")
    monkeypatch.setattr(fixture_data, "FIXTURE_DATA_DIR", tmp_path / "fixture")
    monkeypatch.delenv(fixture_data.FORCE_FIXTURE_ENV, raising=False)

    with pytest.raises(FileNotFoundError, match="Required test data not found"):
        fixture_data.resolve_data_dir([required])
