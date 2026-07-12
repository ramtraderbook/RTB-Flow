"""Tests for backend_nautilus/backtest/funding_rates.py (Group 1, T1.3).

Synthetic JSON fixtures only — no network, no real table. Mirrors the
margin_tiers.py test conventions.
"""

from __future__ import annotations

import json
import logging

import pytest

from backend_nautilus.backtest import funding_rates
from scripts.download_funding_history import snap_and_validate, _snap_to_grid

_GRID_MS = 28_800_000


@pytest.fixture(autouse=True)
def _reset_funding_table_cache():
    funding_rates._reset_cache_for_tests()
    yield
    funding_rates._reset_cache_for_tests()


def _write_table(tmp_path, rows, **overrides):
    payload = {
        "schema_version": "1.0",
        "symbol": "BTCUSDT",
        "source_url": "https://fapi.binance.com/fapi/v1/fundingRate",
        "retrieved_at_utc": "2026-07-12T00:00:00+00:00",
        "rows": rows,
    }
    payload.update(overrides)
    path = tmp_path / "funding_rates.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


class TestLoaderValidation:
    def test_grid_alignment_rejects_off_grid_row(self, tmp_path):
        path = _write_table(tmp_path, [[_GRID_MS + 7, 0.0001]])
        with pytest.raises(funding_rates.FundingTableError, match="OFF the 8h"):
            funding_rates.load_table(path)

    def test_monotonicity_rejects_non_increasing(self, tmp_path):
        path = _write_table(
            tmp_path, [[_GRID_MS * 2, 0.0001], [_GRID_MS, 0.0002]]
        )
        with pytest.raises(funding_rates.FundingTableError, match="strictly increasing"):
            funding_rates.load_table(path)

    def test_rate_cap_rejects_out_of_bounds(self, tmp_path):
        path = _write_table(tmp_path, [[_GRID_MS, 0.01]])
        with pytest.raises(funding_rates.FundingTableError, match="sanity cap"):
            funding_rates.load_table(path)

    def test_schema_violation_unparsable_row(self, tmp_path):
        path = _write_table(tmp_path, [["not-a-timestamp", 0.0001]])
        with pytest.raises(funding_rates.FundingTableError, match="unparsable"):
            funding_rates.load_table(path)

    def test_empty_rows_rejected(self, tmp_path):
        path = _write_table(tmp_path, [])
        with pytest.raises(funding_rates.FundingTableError, match="no rows"):
            funding_rates.load_table(path)

    def test_valid_table_loads(self, tmp_path):
        path = _write_table(
            tmp_path, [[_GRID_MS, 0.0001], [_GRID_MS * 2, -0.0002]]
        )
        table = funding_rates.load_table(path)
        assert table is not None
        assert table.rates == {_GRID_MS: 0.0001, _GRID_MS * 2: -0.0002}


class TestFailSoftPosture:
    def test_file_not_found_is_info_not_critical(self, tmp_path, caplog):
        missing_path = str(tmp_path / "does_not_exist.json")
        with caplog.at_level(logging.INFO):
            table = funding_rates.load_table(missing_path)
        assert table is None
        assert any(
            rec.levelno == logging.INFO and "not provisioned" in rec.message
            for rec in caplog.records
        )
        assert not any(rec.levelno >= logging.CRITICAL for rec in caplog.records)

    def test_schema_violation_is_not_swallowed_as_absent(self, tmp_path):
        path = _write_table(tmp_path, [[_GRID_MS + 1, 0.0001]])
        # Distinguishable from file-not-found: raises, does not return None.
        with pytest.raises(funding_rates.FundingTableError):
            funding_rates.load_table(path)


class TestGetRate:
    def test_exact_hit(self, tmp_path):
        path = _write_table(tmp_path, [[_GRID_MS, 0.00015]])
        funding_rates.load_table(path)
        funding_rates._TABLE = funding_rates.load_table(path)
        funding_rates._TABLE_LOADED = True
        assert funding_rates.get_rate(_GRID_MS) == 0.00015

    def test_gap_returns_none(self, tmp_path):
        path = _write_table(tmp_path, [[_GRID_MS, 0.00015]])
        table = funding_rates.load_table(path)
        funding_rates._TABLE = table
        funding_rates._TABLE_LOADED = True
        assert funding_rates.get_rate(_GRID_MS * 5) is None

    def test_table_meta_provenance(self, tmp_path):
        path = _write_table(tmp_path, [[_GRID_MS, 0.0001]])
        table = funding_rates.load_table(path)
        funding_rates._TABLE = table
        funding_rates._TABLE_LOADED = True
        meta = funding_rates.table_meta()
        assert meta["coverage_from_ms"] == _GRID_MS
        assert meta["coverage_to_ms"] == _GRID_MS
        assert meta["rows"] == 1


class TestDownloaderSnapContract:
    def test_jitter_fixture_every_boundary_resolves(self):
        """JA-001: canned API-shaped rows with +-ms jitter snap to every
        boundary in a replay window."""
        raw_rows = [
            {"fundingTime": _GRID_MS + 7, "fundingRate": "0.00010000"},
            {"fundingTime": _GRID_MS * 2 - 4, "fundingRate": "-0.00005000"},
            {"fundingTime": _GRID_MS * 3 + 1, "fundingRate": "0.00020000"},
        ]
        snapped, rejected = snap_and_validate(raw_rows)
        assert rejected == []
        grid_points = sorted(g for g, _ in snapped)
        assert grid_points == [_GRID_MS, _GRID_MS * 2, _GRID_MS * 3]

    def test_snap_distance_exceeding_tolerance_rejected(self):
        raw_rows = [
            {"fundingTime": _GRID_MS + 6000, "fundingRate": "0.0001"},
        ]
        snapped, rejected = snap_and_validate(raw_rows)
        assert snapped == []
        assert len(rejected) == 1
        assert rejected[0]["distance_ms"] == 6000

    def test_dupe_to_grid_raises(self):
        raw_rows = [
            {"fundingTime": _GRID_MS + 10, "fundingRate": "0.0001"},
            {"fundingTime": _GRID_MS - 10, "fundingRate": "0.0002"},
        ]
        with pytest.raises(ValueError, match="same grid point"):
            snap_and_validate(raw_rows)

    def test_pure_int_snap_no_float_round(self):
        # Exactly half-window rounds UP (matches the +half//grid formula).
        assert _snap_to_grid(_GRID_MS + _GRID_MS // 2) == _GRID_MS * 2
        assert _snap_to_grid(_GRID_MS) == _GRID_MS
        assert _snap_to_grid(_GRID_MS - 1) == _GRID_MS
