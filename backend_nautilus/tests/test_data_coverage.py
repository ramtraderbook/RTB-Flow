"""Focused contracts for historical raw-feed coverage and validation honesty."""
from __future__ import annotations

import json
from pathlib import Path

from backend_nautilus.backtest.data_coverage import historical_feed_coverage


def _touch(root: Path, feed: str, *days: str) -> None:
    directory = root / "btcusdt" / feed
    directory.mkdir(parents=True, exist_ok=True)
    for day in days:
        (directory / f"{day}.parquet").touch()


def test_full_overlap_is_complete_and_json_deterministic(tmp_path: Path):
    for feed in ("aggTrades", "oi_history", "liquidations"):
        _touch(tmp_path, feed, "2026-08-26", "2026-08-27")

    coverage = historical_feed_coverage(tmp_path, "btcusdt", "2026-08-26", "2026-08-27")

    assert coverage == {
        "requested_dates": ["2026-08-26", "2026-08-27"],
        "feeds": {
            "aggTrades": {"present_dates": ["2026-08-26", "2026-08-27"], "missing_dates": []},
            "oi_history": {"present_dates": ["2026-08-26", "2026-08-27"], "missing_dates": []},
            "liquidations": {"present_dates": ["2026-08-26", "2026-08-27"], "missing_dates": []},
        },
        "three_way_overlap_dates": ["2026-08-26", "2026-08-27"],
    }
    assert json.dumps(coverage, sort_keys=True, separators=(",", ":")) == json.dumps(
        historical_feed_coverage(tmp_path, "btcusdt", "2026-08-26", "2026-08-27"),
        sort_keys=True,
        separators=(",", ":"),
    )


def test_disjoint_windows_keep_requested_present_and_missing_distinct(tmp_path: Path):
    _touch(tmp_path, "aggTrades", "2026-08-26")
    _touch(tmp_path, "oi_history", "2026-08-27")
    _touch(tmp_path, "liquidations", "2026-08-28")

    coverage = historical_feed_coverage(tmp_path, "btcusdt", "2026-08-26", "2026-08-28")

    assert coverage["requested_dates"] == ["2026-08-26", "2026-08-27", "2026-08-28"]
    assert coverage["feeds"]["aggTrades"] == {
        "present_dates": ["2026-08-26"],
        "missing_dates": ["2026-08-27", "2026-08-28"],
    }
    assert coverage["feeds"]["oi_history"]["present_dates"] == ["2026-08-27"]
    assert coverage["feeds"]["liquidations"]["present_dates"] == ["2026-08-28"]
    assert coverage["three_way_overlap_dates"] == []


def test_missing_oi_downgrades_validation():
    from scripts.run_backtest_nautilus import _classify_result, _coverage_validation_status

    coverage = {"feeds": {"oi_history": {"missing_dates": ["2026-08-26"]}, "liquidations": {"missing_dates": []}}}
    status = _coverage_validation_status("VALIDATED", coverage, liquidations_required=False)
    assert status == "WARNING"
    assert _classify_result(
        execution_mode="nautilus_trade_fill", used_cache=False,
        gate_status={"gate_status": "passed"}, validation_status=status,
    ) == "EXPERIMENTAL"


def test_liq_dependent_missing_days_downgrade_but_independent_is_disclosure_only():
    from scripts.run_backtest_nautilus import _classify_result, _coverage_validation_status

    coverage = {"feeds": {"oi_history": {"missing_dates": []}, "liquidations": {"missing_dates": ["2026-08-26"]}}}
    dependent = _coverage_validation_status("VALIDATED", coverage, liquidations_required=True)
    independent = _coverage_validation_status("VALIDATED", coverage, liquidations_required=False)
    assert dependent == "WARNING"
    assert independent == "VALIDATED"
    assert _classify_result(
        execution_mode="nautilus_trade_fill", used_cache=False,
        gate_status={"gate_status": "passed"}, validation_status=independent,
    ) == "VALIDATED"
