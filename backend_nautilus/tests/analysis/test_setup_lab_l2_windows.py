"""Tests for causal L2 window features used by the zone-trigger study (T1 S3)."""
from __future__ import annotations

import calendar
from datetime import date
import math
from pathlib import Path

import pandas as pd
import pytest

from backend_nautilus.analysis.setup_lab import l2_windows


DAY = date(2026, 10, 5)
DAY_MS = calendar.timegm((2026, 10, 5, 0, 0, 0)) * 1000
START = DAY_MS + 60_000

BASE_BIDS = {99.99: 2.0, 99.96: 3.0, 99.94: 1.0, 99.90: 4.0, 99.80: 10.0}
BASE_ASKS = {100.01: 1.0, 100.04: 2.0, 100.08: 3.0, 100.10: 4.0, 100.30: 10.0}


def checkpoint(ts, last_u, bids, asks):
    return {
        "timestamp": ts, "last_u": last_u,
        "bid_prices": [p for p, _ in sorted(bids.items())],
        "bid_qtys": [q for _, q in sorted(bids.items())],
        "ask_prices": [p for p, _ in sorted(asks.items())],
        "ask_qtys": [q for _, q in sorted(asks.items())],
    }


def diff(ts, u, pu, bids=(), asks=()):
    return {
        "timestamp": ts, "U": u, "u": u, "pu": pu,
        "bid_prices": [p for p, _ in bids], "bid_qtys": [q for _, q in bids],
        "ask_prices": [p for p, _ in asks], "ask_qtys": [q for _, q in asks],
    }


def write_l2(root: Path, checkpoints, diffs, *, gaps=()):
    raw = root / "btcusdt" / "depth_l2_raw"
    for sub in ("diff", "checkpoint", "reports"):
        (raw / sub).mkdir(parents=True, exist_ok=True)
    day = DAY.isoformat()
    cp_cols = ["timestamp", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys", "last_u"]
    diff_cols = ["timestamp", "U", "u", "pu", "bid_prices", "bid_qtys",
                 "ask_prices", "ask_qtys"]
    pd.DataFrame(checkpoints, columns=cp_cols).to_parquet(
        raw / "checkpoint" / f"{day}.parquet", compression="snappy", index=False)
    pd.DataFrame(diffs, columns=diff_cols).to_parquet(
        raw / "diff" / f"{day}.parquet", compression="snappy", index=False)
    if gaps:
        report = raw / "reports" / day / "_done.json"
        report.parent.mkdir(parents=True)
        import json
        report.write_text(json.dumps({
            "day": day, "seed_source": "prev_day_snapshot",
            "gaps": [{"day": day, "start": s, "end": e, "reason": "snapshot_reseed"}
                     for s, e in gaps],
        }), encoding="utf-8")
    return root


def base_root(root: Path, *, checkpoints=None, diffs=None, gaps=()):
    cps = checkpoints if checkpoints is not None else [
        checkpoint(START - 10_000, 1, BASE_BIDS, BASE_ASKS)]
    return write_l2(root, cps, diffs or [], gaps=gaps)


def rows_by_ts(rows):
    return {row["ts_ms"]: row for row in rows}


def assert_rows_equal(left, right):
    assert len(left) == len(right)
    for a, b in zip(left, right):
        assert a.keys() == b.keys()
        for key in a:
            av, bv = a[key], b[key]
            if isinstance(av, float) and isinstance(bv, float) and math.isnan(av) and math.isnan(bv):
                continue
            assert av == bv, (key, av, bv)


def test_hand_computed_bands_largest_level_and_age(tmp_path):
    root = base_root(tmp_path / "l2")
    rows = l2_windows.l2_window_rows(root, [(START, START + 5_000)])
    assert len(rows) == 6
    row = rows_by_ts(rows)[START + 5_000]
    assert row["usable"] is True
    assert row["mid"] == pytest.approx(100.0)
    assert row["spread_bps"] == pytest.approx(2.0)
    assert row["bid_depth_5bps"] == pytest.approx(5.0)
    assert row["ask_depth_5bps"] == pytest.approx(3.0)
    assert row["imbalance_5bps"] == pytest.approx(0.25)
    assert row["bid_depth_10bps"] == pytest.approx(10.0)
    assert row["ask_depth_10bps"] == pytest.approx(10.0)
    assert row["imbalance_10bps"] == pytest.approx(0.0)
    assert row["bid_depth_25bps"] == pytest.approx(20.0)
    assert row["ask_depth_25bps"] == pytest.approx(10.0)
    assert row["imbalance_25bps"] == pytest.approx(10.0 / 30.0)
    assert row["bid_largest_price"] == pytest.approx(99.80)
    assert row["bid_largest_qty"] == pytest.approx(10.0)
    assert row["bid_largest_age_s"] == pytest.approx(5.0)
    assert row["ask_largest_price"] == pytest.approx(100.10)
    assert row["ask_largest_qty"] == pytest.approx(4.0)
    assert row["ask_largest_age_s"] == pytest.approx(5.0)
    assert rows_by_ts(rows)[START]["bid_largest_age_s"] == pytest.approx(0.0)


def test_trailing_ten_and_sixty_second_depth_changes(tmp_path):
    diffs = [
        diff(START + 10_000, 2, 1, bids=[(99.90, 0.0)]),
        diff(START + 20_000, 3, 2, asks=[(100.10, 0.0)]),
    ]
    root = base_root(tmp_path / "l2", diffs=diffs)
    rows = rows_by_ts(l2_windows.l2_window_rows(root, [(START, START + 70_000)]))
    assert rows[START]["bid_depth_10bps"] == pytest.approx(10.0)
    assert math.isnan(rows[START]["bid_depth_10bps_change_10s"])
    assert math.isnan(rows[START]["bid_depth_10bps_change_60s"])
    at_10 = rows[START + 10_000]
    assert at_10["bid_depth_10bps"] == pytest.approx(6.0)
    assert at_10["bid_depth_10bps_change_10s"] == pytest.approx(-4.0)
    assert at_10["ask_depth_10bps_change_10s"] == pytest.approx(0.0)
    at_20 = rows[START + 20_000]
    assert at_20["ask_depth_10bps"] == pytest.approx(6.0)
    assert at_20["ask_depth_10bps_change_10s"] == pytest.approx(-4.0)
    at_60 = rows[START + 60_000]
    assert at_60["bid_depth_10bps_change_60s"] == pytest.approx(-4.0)
    assert at_60["ask_depth_10bps_change_60s"] == pytest.approx(-4.0)


def test_changing_data_after_second_t_does_not_change_row_at_t(tmp_path):
    first = base_root(tmp_path / "a", diffs=[
        diff(START + 20_000, 2, 1, asks=[(100.10, 0.0)]),
    ])
    second = base_root(tmp_path / "b", diffs=[
        diff(START + 20_000, 2, 1, bids=[(99.80, 50.0)]),
        diff(START + 30_000, 9, 2, asks=[(100.01, 0.0)]),
    ])
    t = START + 10_000
    a = rows_by_ts(l2_windows.l2_window_rows(first, [(START, START + 40_000)]))[t]
    b = rows_by_ts(l2_windows.l2_window_rows(second, [(START, START + 40_000)]))[t]
    assert_rows_equal([a], [b])


def test_usable_false_for_declared_gap_sequence_break_empty_and_crossed(tmp_path):
    gap_root = base_root(
        tmp_path / "gap", gaps=[(START + 10_000, START + 20_000)])
    gap_rows = rows_by_ts(l2_windows.l2_window_rows(
        gap_root, [(START, START + 15_000)]))
    assert gap_rows[START]["usable"] is True
    assert gap_rows[START + 11_000]["usable"] is False

    broken = base_root(tmp_path / "broken", diffs=[
        diff(START + 10_000, 2, 999, bids=[(99.99, 2.0)]),
    ])
    broken_rows = rows_by_ts(l2_windows.l2_window_rows(
        broken, [(START, START + 15_000)]))
    assert broken_rows[START]["usable"] is True
    assert broken_rows[START + 10_000]["usable"] is False

    empty = base_root(tmp_path / "empty", checkpoints=[
        checkpoint(START - 10_000, 1, {}, {})])
    assert l2_windows.l2_window_rows(empty, [(START, START + 1_000)])[0]["usable"] is False

    crossed = base_root(tmp_path / "crossed", checkpoints=[
        checkpoint(START - 10_000, 1, {100.05: 1.0}, {100.01: 1.0})])
    assert l2_windows.l2_window_rows(crossed, [(START, START + 1_000)])[0]["usable"] is False


def test_window_longer_than_twenty_minutes_matches_single_chunk(tmp_path, monkeypatch):
    checkpoints = [checkpoint(START - 10_000, 1, BASE_BIDS, BASE_ASKS)]
    for minute in range(5, 25, 5):
        checkpoints.append(
            checkpoint(START + minute * 60_000, 1, BASE_BIDS, BASE_ASKS))
    root = base_root(tmp_path / "l2", checkpoints=checkpoints)
    window = (START, START + 21 * 60_000)
    chunked = l2_windows.l2_window_rows(root, [window])
    assert len(chunked) == 21 * 60 + 1
    assert all(row["usable"] for row in chunked)
    monkeypatch.setattr(l2_windows, "MAX_CHUNK_MS", 60 * 60_000)
    single = l2_windows.l2_window_rows(root, [window])
    assert_rows_equal(chunked, single)


def test_determinism_two_runs_identical(tmp_path):
    diffs = [
        diff(START + 10_000, 2, 1, bids=[(99.90, 0.0)]),
        diff(START + 20_000, 3, 2, asks=[(100.10, 0.0)]),
    ]
    root = base_root(tmp_path / "l2", diffs=diffs)
    windows = [(START, START + 70_000)]
    first = l2_windows.l2_window_rows(root, windows)
    second = l2_windows.l2_window_rows(root, windows)
    assert_rows_equal(first, second)

def test_largest_age_capped_at_120s_and_merged_matches_unmerged(tmp_path):
    root = base_root(tmp_path / "l2")
    decision = START + 200_000
    merged = l2_windows.l2_window_rows(root, [(START, decision)])[-1]
    separate = l2_windows.l2_window_rows(root, [(decision - 120_000, decision)])[-1]
    for side in ("bid", "ask"):
        key = f"{side}_largest_age_s"
        assert merged[key] == pytest.approx(120.0)
        assert separate[key] == pytest.approx(120.0)
    assert_rows_equal([merged], [separate])
    later = l2_windows.l2_window_rows(root, [(START, START + 130_000)])[-1]
    assert later["bid_largest_age_s"] == pytest.approx(120.0)
    assert later["ask_largest_age_s"] == pytest.approx(120.0)
