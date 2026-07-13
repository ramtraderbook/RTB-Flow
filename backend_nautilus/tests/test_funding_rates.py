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

_GRID_MS = funding_rates.FUNDING_GRID_MS  # R2-002: single source of truth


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

    def test_broken_table_failure_is_cached_not_reparsed_every_call(self, tmp_path, monkeypatch):
        """JD-B-002: a broken/corrupt table's validation FAILURE must be
        cached — repeated calls (via the default singleton path, `path=None`)
        must short-circuit instead of re-opening and re-validating the file
        from scratch every time."""
        path = _write_table(tmp_path, [[_GRID_MS + 1, 0.0001]])  # off-grid -> raises
        monkeypatch.setattr(funding_rates, "_DATA_PATH", path)

        open_calls = []
        _real_open = open

        def _counting_open(*args, **kwargs):
            open_calls.append(args)
            return _real_open(*args, **kwargs)

        monkeypatch.setattr("builtins.open", _counting_open)

        with pytest.raises(funding_rates.FundingTableError, match="OFF the 8h"):
            funding_rates.load_table()  # first call: real parse+raise, cached
        calls_after_first = len(open_calls)
        assert calls_after_first >= 1

        with pytest.raises(funding_rates.FundingTableError, match="OFF the 8h"):
            funding_rates.load_table()  # second call: must replay cached error
        with pytest.raises(funding_rates.FundingTableError, match="OFF the 8h"):
            funding_rates.load_table()  # third call: same

        # No additional file opens on the second/third calls.
        assert len(open_calls) == calls_after_first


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

    def test_same_raw_timestamp_conflicting_rates_raises_loudly(self):
        """R4-004/JA-C-003: two raw rows with the IDENTICAL fundingTime but
        DIFFERENT fundingRate must be rejected loudly — not silently
        last-write-wins once both snap to the same grid point. BEFORE the
        fix, the dupe guard compared only raw_ms (equal here), so it never
        fired and whichever row iterated last silently won."""
        raw_rows = [
            {"fundingTime": _GRID_MS, "fundingRate": "0.00010000"},
            {"fundingTime": _GRID_MS, "fundingRate": "0.00020000"},  # same time, DIFFERENT rate
        ]
        with pytest.raises(ValueError, match="DIFFERENT fundingRate"):
            snap_and_validate(raw_rows)

    def test_same_raw_timestamp_identical_rate_still_collapses(self):
        """Idempotent-merge companion: identical (time, rate) duplicates must
        still collapse cleanly (no false-positive conflict raise)."""
        raw_rows = [
            {"fundingTime": _GRID_MS, "fundingRate": "0.00010000"},
            {"fundingTime": _GRID_MS, "fundingRate": "0.00010000"},
        ]
        snapped, rejected = snap_and_validate(raw_rows)
        assert rejected == []
        assert snapped == [(_GRID_MS, 0.0001)]


class TestDownloaderAtomicWrite:
    def test_main_write_is_atomic_no_partial_file_on_crash(self, tmp_path, monkeypatch):
        """R4-003: drives the REAL `main()`. An interrupt mid-write (`json.dump`
        raises, simulating Ctrl-C/crash/power loss) must never leave a
        truncated/corrupt JSON at the FINAL output path — the temp file is
        written first, `os.replace` only happens on success."""
        import scripts.download_funding_history as dfh

        out_path = tmp_path / "funding_rates.json"
        monkeypatch.setattr(
            dfh, "_parse_args",
            lambda: __import__("argparse").Namespace(
                date_from="2026-01-01", date_to="2026-01-02",
                symbol="BTCUSDT", out=str(out_path),
            ),
        )
        monkeypatch.setattr(
            dfh, "fetch_all",
            lambda symbol, start_ms, end_ms: [
                {"fundingTime": _GRID_MS, "fundingRate": "0.0001"},
            ],
        )

        def _boom_dump(obj, f, **kwargs):
            f.write('{"partial')  # simulate a partial write before the crash
            raise RuntimeError("simulated crash mid-write")

        monkeypatch.setattr(dfh.json, "dump", _boom_dump)

        with pytest.raises(RuntimeError, match="simulated crash"):
            dfh.main()

        # The FINAL path was never created/touched — no truncated file there.
        assert not out_path.exists()
        # No leftover temp file either (best-effort cleanliness check — the
        # crash happens mid-`json.dump`, so the temp file DOES exist with
        # partial content; this documents that `os.replace` never ran).
        leftovers = list(tmp_path.glob("funding_rates.json.tmp-*"))
        assert len(leftovers) == 1  # the temp file, never promoted to final

    def test_main_write_succeeds_atomically_on_happy_path(self, tmp_path, monkeypatch):
        import scripts.download_funding_history as dfh

        out_path = tmp_path / "funding_rates.json"
        monkeypatch.setattr(
            dfh, "_parse_args",
            lambda: __import__("argparse").Namespace(
                date_from="2026-01-01", date_to="2026-01-02",
                symbol="BTCUSDT", out=str(out_path),
            ),
        )
        monkeypatch.setattr(
            dfh, "fetch_all",
            lambda symbol, start_ms, end_ms: [
                {"fundingTime": _GRID_MS, "fundingRate": "0.0001"},
            ],
        )

        dfh.main()

        assert out_path.exists()
        assert list(tmp_path.glob("*.tmp-*")) == []  # no leftover temp file
        with open(out_path, encoding="utf-8") as f:
            data = json.load(f)
        assert data["rows"] == [[_GRID_MS, 0.0001]]
