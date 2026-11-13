"""Replay input evidence: unavailable observation is never a coverage claim.

The existing subprocess does not publish the input files actually consumed.
Without that observation, even a readable file cannot prove Replay coverage.
"""

from pathlib import Path

from backend_nautilus.backtest.data_coverage import _inclusive_dates


def inspect_inputs(data_root: str | Path, date_from: str, date_to: str) -> dict:
    """Snapshot canonical filenames, not contents or proof of consumption."""
    dates = _inclusive_dates(date_from, date_to)
    root = Path(data_root) / "btcusdt"
    result = {"date_from": date_from, "date_to": date_to}
    for label, directory in (("oi", "oi_history"), ("force_order", "liquidations")):
        try:
            # Listing the parent distinguishes an absent directory from an inaccessible root.
            entries = {p.name: p for p in root.iterdir()}
            if directory not in entries:
                present = []
            else:
                feed = entries[directory]
                if feed.is_symlink() or not feed.is_dir():
                    raise OSError("feed directory unavailable")
                files = {p.name: p for p in feed.iterdir()}
                present = [day for day in dates if f"{day}.parquet" in files and files[f"{day}.parquet"].is_file()]
            status = 'present_unverified' if len(present) == len(dates) else 'partial' if present else 'absent'
        except OSError:
            present, status = [], 'unknown'
        result[label] = {"status": status, "dates_expected": dates, "dates_covered": present}
    return result


def describe_inputs(date_from: str, date_to: str) -> dict:
    return {
        "date_from": date_from,
        "date_to": date_to,
        "oi": {"status": "unknown", "dates_covered": []},
        "force_order": {"status": "unknown", "dates_covered": []},
    }
