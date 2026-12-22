"""Deterministic count-only tests for the BTC book-shock pilot (ODD T1)."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend_nautilus.analysis.book_shock import (
    SecondFrame,
    aggregate_trades,
    classify_ratio,
    cli_main,
    nominate_side,
    run_pilot,
)

BASE = 1_700_000_000_000  # aligned UTC second (2023-11-14T22:13:20Z)
DAY = date(2023, 11, 14)


def snap(ts, bids, asks, *, cp_ts=None, gap=False):
    return {
        "bids": dict(bids),
        "asks": dict(asks),
        "gap": gap,
        "checkpoint_ts": ts if cp_ts is None else cp_ts,
    }


def frame(ts, snapshot, trades=None, flags=(), rejected=0):
    return SecondFrame(
        ts_ms=ts,
        snapshot=snapshot,
        trades=trades or {"ask": {}, "bid": {}},
        flags=frozenset(flags),
        rejected_trades=rejected,
    )


def base_book(ts, ask_qty=10.0):
    return snap(ts, {99.0: 10.0}, {100.0: ask_qty})


def shock_series(decision_qty, *, flags_at=None, decision_offset=30):
    start, shock, decision = BASE, BASE + 1000, BASE + (1000 + decision_offset * 1000)
    end = BASE + 31000
    frames = []
    for ts in range(start, end + 1, 1000):
        if ts < shock:
            qty = 10.0
        elif ts == decision:
            qty = decision_qty
        else:
            qty = 4.0
        trades = {"ask": {100.0: 4.0}, "bid": {}} if ts == shock else {"ask": {}, "bid": {}}
        flags = (flags_at or {}).get(ts, ())
        frames.append(frame(ts, base_book(ts, qty), trades, flags))
    return frames, start, end


# ---------------------------------------------------------------------------
# Input validation and bounded no-output CLI behavior
# ---------------------------------------------------------------------------

def test_frame_grid_validation_rejects_gap_duplicate_and_out_of_order():
    good = [frame(BASE, base_book(BASE)), frame(BASE + 1000, base_book(BASE + 1000))]
    for bad in (
        [good[1], good[0]],
        [good[0], good[1], good[1]],
        [good[0], frame(BASE + 2000, base_book(BASE + 2000))],
    ):
        with pytest.raises(ValueError, match="grid|ordered|expected"):
            run_pilot(bad, BASE, BASE + 2000 if len(bad) == 3 else BASE + 1000)


def test_trade_validation_positive_finite_side_window_and_order():
    rows = [
        (BASE + 100, 100.0, 2.0, False),      # valid -> ask aggressor
        (BASE + 200, 99.0, 3.0, True),        # valid -> bid aggressor
        (BASE + 300, float("nan"), 1.0, False),
        (BASE + 400, 100.0, 0.0, False),
        (BASE + 500, -1.0, 1.0, True),
        (BASE + 600, 100.0, 1.0, 0),          # side is not bool
        (BASE + 50, 100.0, 1.0, False),       # out of order
        (BASE + 900, 100.0, 1.0, False),
    ]
    trades, rejected, invalid = aggregate_trades(rows, BASE, BASE + 1000)
    assert invalid is True and rejected == 5
    assert trades == {"ask": {100.0: 3.0}, "bid": {99.0: 3.0}}


def test_trade_at_lower_boundary_is_not_in_current_interval():
    rows = [(BASE, 100.0, 5.0, False), (BASE + 1000, 100.0, 2.0, False)]
    trades, rejected, invalid = aggregate_trades(rows, BASE, BASE + 1000)
    assert (rejected, invalid) == (0, False)
    assert trades == {"ask": {100.0: 2.0}, "bid": {}}


def test_invalid_book_snapshot_is_counted_and_never_nominates():
    bad = snap(BASE + 1000, {float("nan"): 10.0}, {100.0: 4.0})
    frames = [
        frame(BASE, base_book(BASE)),
        frame(BASE + 1000, bad, {"ask": {100.0: 4.0}, "bid": {}}),
    ]
    result = run_pilot(frames, BASE, BASE + 1000)
    assert result["tentative_shocks"] == 0
    assert result["rejected_book_snapshots"] == 1
    assert result["unknown_seconds"]["invalid_book"] == 1


def test_cli_rejects_bad_inputs_without_outputs(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)
    out = tmp_path / "out.json"
    bad_cases = [
        # window over 2h
        ["--start", "2026-06-18T10:00:00Z", "--end", "2026-06-18T12:00:01Z"],
        # unparseable / non-second timestamp
        ["--start", "2026-06-18T10:00:00.500", "--end", "2026-06-18T11:00:00Z"],
        # reversed
        ["--start", "2026-06-18T11:00:00Z", "--end", "2026-06-18T10:00:00Z"],
    ]
    for window in bad_cases:
        rc = cli_main([
            "--l2-root", str(tmp_path / "missing_l2"),
            "--agg-trades-dir", str(tmp_path / "missing_agg"),
            "--out", str(out), *window,
        ])
        assert rc == 2
        assert not out.exists()
        assert "error" in capsys.readouterr().err.lower()

    # Output inside an input root is refused before any write.
    root = tmp_path / "root"
    agg = tmp_path / "agg"
    root.mkdir()
    agg.mkdir()
    nested = root / "report.json"
    rc = cli_main([
        "--l2-root", str(root), "--agg-trades-dir", str(agg),
        "--start", "2026-06-18T10:00:00Z", "--end", "2026-06-18T10:10:00Z",
        "--out", str(nested), "--min-free-ram-gb", "0",
    ])
    assert rc == 2 and not nested.exists()


# ---------------------------------------------------------------------------
# As-of join, helper semantics and fixed band / at-price matching
# ---------------------------------------------------------------------------

def test_as_of_join_uses_trade_at_T_and_ignores_T_minus_1000():
    def frames_with(trade_ts):
        # A trade stamped T-1000 lives in the previous bucket (frame BASE),
        # not in the trade bucket attached to interval (T-1000, T].
        early = {"ask": {100.0: 4.0}, "bid": {}} if trade_ts == BASE else {"ask": {}, "bid": {}}
        at_t = {"ask": {100.0: 4.0}, "bid": {}} if trade_ts == BASE + 1000 else {"ask": {}, "bid": {}}
        return [
            frame(BASE, base_book(BASE), early),
            frame(BASE + 1000, base_book(BASE, 4.0), at_t),
            frame(BASE + 2000, base_book(BASE, 4.0)),
        ]

    ignored = run_pilot(frames_with(BASE), BASE, BASE + 2000)
    assert ignored["tentative_shocks"] == 0
    used = run_pilot(frames_with(BASE + 1000), BASE, BASE + 2000)
    assert used["tentative_shocks"] == 1  # decision beyond end -> censored
    assert used["discarded"]["incomplete_end_of_window"] == 1
    assert used["censor_flags"]["incomplete_end_of_window"] == 1


def test_overlapping_last_second_does_not_double_count_trade_boundary():
    rows = [(BASE, 100.0, 4.0, False), (BASE + 1000, 100.0, 4.0, False)]
    first, _, invalid = aggregate_trades(rows, BASE, BASE + 1000)
    second, _, invalid2 = aggregate_trades(rows, BASE + 1000, BASE + 2000)
    assert not invalid and not invalid2
    assert first == {"ask": {100.0: 4.0}, "bid": {}}
    assert second == {"ask": {}, "bid": {}}


def test_fixed_band_and_at_price_matching_thresholds():
    pre = snap(BASE, {99.0: 10.0}, {100.0: 10.0, 100.04: 10.0, 100.06: 10.0})
    post = snap(BASE + 1000, {99.0: 10.0}, {100.0: 4.0, 100.04: 4.0, 100.06: 4.0})
    good = nominate_side("ask", pre, post, {100.0: 3.0, 100.04: 3.0, 100.06: 100.0})
    assert good is not None
    assert (good["band_low"], good["band_high"]) == (100.0, 100.05)
    assert good["base_qty"] == 20.0 and good["drop_qty"] == 12.0
    assert good["matched_qty"] == 6.0 and good["match_ratio"] == 0.5
    # Insufficient at-price matching despite large off-band/other-price footprint.
    assert nominate_side("ask", pre, post, {100.0: 2.0, 100.04: 2.0, 100.06: 100.0}) is None
    # Nonzero actual footprint is mandatory.
    assert nominate_side("ask", pre, post, {}) is None
    # 30% drop threshold is inclusive; 29% is not.
    p30 = snap(BASE, {99.0: 10.0}, {100.0: 10.0})
    q30 = snap(BASE + 1000, {99.0: 10.0}, {100.0: 7.0})
    assert nominate_side("ask", p30, q30, {100.0: 2.0}) is not None
    q29 = snap(BASE + 1000, {99.0: 10.0}, {100.0: 7.1})
    assert nominate_side("ask", p30, q29, {100.0: 2.0}) is None


def test_fixed_band_does_not_move_with_mid_at_decision():
    start, end = BASE, BASE + 31000
    frames = []
    for ts in range(start, end + 1, 1000):
        if ts == BASE + 1000:
            book = snap(ts, {99.0: 10.0}, {100.0: 4.0})
            trades = {"ask": {100.0: 4.0}, "bid": {}}
        elif ts == BASE + 31000:
            # Mid has moved up and the old level is gone: fixed band is empty.
            book = snap(ts, {100.5: 10.0}, {101.0: 10.0})
            trades = {"ask": {}, "bid": {}}
        else:
            book = base_book(ts, 10.0 if ts < BASE + 1000 else 4.0)
            trades = {"ask": {}, "bid": {}}
        frames.append(frame(ts, book, trades))
    result = run_pilot(frames, start, end)
    assert result["classified"] == {"recovered": 0, "depleted": 1, "intermediate": 0}


# ---------------------------------------------------------------------------
# Classification, censor invalidation, non-overlap and active days
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("decision_qty", "expected"),
    [
        (8.0, "recovered"),     # >= 80%
        (7.9, "intermediate"),
        (7.0, "intermediate"),
        (5.1, "intermediate"),
        (5.0, "depleted"),      # <= 50%
        (4.0, "depleted"),
    ],
)
def test_four_way_classification_boundaries_and_active_day(decision_qty, expected):
    frames, start, end = shock_series(decision_qty)
    result = run_pilot(frames, start, end)
    assert result["tentative_shocks"] == 1
    assert result["classified"] == {
        "recovered": int(expected == "recovered"),
        "depleted": int(expected == "depleted"),
        "intermediate": int(expected == "intermediate"),
    }
    assert result["by_side"]["ask"]["classified"][expected] == 1
    assert result["by_active_day"][DAY.isoformat()]["tentative_shocks"] == 1


@pytest.mark.parametrize("flag", ["gap", "reseed", "seam", "cold", "stale", "truncated", "absent"])
@pytest.mark.parametrize("offset_seconds", [-1, 0, 1, 15, 30])
def test_censor_flag_anywhere_from_pre_shock_through_plus_30s(flag, offset_seconds):
    shock = BASE + 1000
    frames, start, end = shock_series(9.0, flags_at={shock + offset_seconds * 1000: {flag}})
    result = run_pilot(frames, start, end)
    assert result["tentative_shocks"] == 1
    assert result["discarded"]["unknown_span"] == 1
    assert result["censor_flags"][flag] == 1
    assert result["classified"] == {"recovered": 0, "depleted": 0, "intermediate": 0}


def test_overlap_burst_discards_second_shock():
    start, end = BASE, BASE + 33000
    frames = []
    for ts in range(start, end + 1, 1000):
        if ts == BASE + 1000:
            book = snap(ts, {99.0: 10.0}, {100.0: 4.0})
            trades = {"ask": {100.0: 4.0}, "bid": {}}
        elif ts == BASE + 3000:
            book = snap(ts, {99.0: 10.0}, {100.0: 4.0})
            trades = {"ask": {100.0: 4.0}, "bid": {}}
        elif ts == BASE + 31000:
            book = snap(ts, {99.0: 10.0}, {100.0: 10.0})
            trades = {"ask": {}, "bid": {}}
        else:
            # Refill the ask at T+2 so the next drop is observable.
            ask = 10.0 if ts == BASE + 2000 else (4.0 if ts > BASE + 1000 else 10.0)
            book = base_book(ts, ask)
            trades = {"ask": {}, "bid": {}}
        frames.append(frame(ts, book, trades))
    result = run_pilot(frames, start, end)
    assert result["tentative_shocks"] == 2
    assert result["discarded"]["overlap"] == 1
    assert result["classified"]["recovered"] == 1
    assert result["by_side"]["ask"]["discarded"]["overlap"] == 1


def test_same_second_side_tie_is_deterministic():
    frames, start, end = shock_series(10.0)
    # Both sides drop at the shock second with compatible aggressor volume.
    frames[1] = frame(
        BASE + 1000,
        snap(BASE + 1000, {99.0: 4.0}, {100.0: 4.0}),
        {"ask": {100.0: 4.0}, "bid": {99.0: 4.0}},
    )
    result = run_pilot(frames, start, end)
    assert result["tentative_shocks"] == 2
    assert result["by_side"]["ask"]["classified"]["recovered"] == 1
    assert result["by_side"]["bid"]["discarded"]["overlap"] == 1
    assert result["by_side"]["bid"]["classified"] == {
        "recovered": 0, "depleted": 0, "intermediate": 0,
    }


def test_explicit_incomplete_end_of_window_censor():
    frames, start, _ = shock_series(9.0)
    result = run_pilot(frames[:11], start, start + 10000)
    assert result["tentative_shocks"] == 1
    assert result["discarded"]["incomplete_end_of_window"] == 1
    assert result["censor_flags"]["incomplete_end_of_window"] == 1
    assert result["classified"] == {"recovered": 0, "depleted": 0, "intermediate": 0}


# ---------------------------------------------------------------------------
# Real reader integration, read-only inputs and memory abort
# ---------------------------------------------------------------------------

def _write_l2_fixture(root: Path, day: date, midnight: int, shock_ts: int, decision_ts: int):
    raw = root / "btcusdt" / "depth_l2_raw"
    for sub in ("diff", "checkpoint", "reports"):
        (raw / sub).mkdir(parents=True, exist_ok=True)
    day_str = day.isoformat()
    cp_ts = shock_ts - 10_000
    cp = {
        "timestamp": cp_ts, "last_u": 1,
        "bid_prices": [99.0], "bid_qtys": [10.0],
        "ask_prices": [100.0], "ask_qtys": [10.0],
    }
    pd.DataFrame([cp], columns=list(cp)).to_parquet(
        raw / "checkpoint" / f"{day_str}.parquet", compression="snappy", index=False)
    diffs = [
        {"timestamp": shock_ts, "U": 2, "u": 2, "pu": 1,
         "bid_prices": [], "bid_qtys": [], "ask_prices": [100.0], "ask_qtys": [4.0]},
        {"timestamp": decision_ts + 20_000, "U": 3, "u": 3, "pu": 2,
         "bid_prices": [], "bid_qtys": [], "ask_prices": [100.0], "ask_qtys": [4.0]},
    ]
    pd.DataFrame(diffs, columns=list(diffs[0])).to_parquet(
        raw / "diff" / f"{day_str}.parquet", compression="snappy", index=False)
    report = raw / "reports" / day_str / "_done.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({
        "day": day_str, "seed_source": "prev_day_snapshot", "gaps": [],
    }), encoding="utf-8")
    return raw


def _write_agg_fixture(agg_dir: Path, day: date, midnight: int, shock_ts: int):
    agg_dir.mkdir(parents=True, exist_ok=True)
    rows = [{
        "agg_trade_id": 1, "price": 100.0, "quantity": 4.0,
        "first_trade_id": 1, "last_trade_id": 1,
        "timestamp": shock_ts, "is_buyer_maker": False,
    }]
    pq.write_table(pa.Table.from_pylist(rows), agg_dir / f"{day.isoformat()}.parquet")


def test_cli_real_readers_read_only_and_deterministic(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)
    l2_root = tmp_path / "historical"
    agg_dir = tmp_path / "aggTrades"
    start = BASE
    shock = BASE + 10_000
    end = BASE + 60_000
    raw = _write_l2_fixture(l2_root, DAY, BASE, shock, shock + 30_000)
    _write_agg_fixture(agg_dir, DAY, BASE, shock)
    before = {
        str(p.relative_to(tmp_path)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in tmp_path.rglob("*") if p.is_file()
    }
    out1, out2 = tmp_path / "one.json", tmp_path / "two.json"
    for out in (out1, out2):
        rc = cli_main([
            "--l2-root", str(l2_root), "--agg-trades-dir", str(agg_dir),
            "--start", "2023-11-14T22:13:20Z", "--end", "2023-11-14T22:14:20Z",
            "--out", str(out), "--min-free-ram-gb", "0", "--max-rss-gb", "5",
        ])
        assert rc == 0, capsys.readouterr().err
    assert out1.read_bytes() == out2.read_bytes()
    report = json.loads(out1.read_text(encoding="utf-8"))
    assert report["tentative_shocks"] == 1
    assert report["classified"]["depleted"] == 1
    assert report["evidence"]["read_only_inputs"] is True
    assert report["evidence"]["l2_root"] == str(l2_root.resolve())
    assert report["evidence"]["agg_trades_dir"] == str(agg_dir.resolve())
    assert report["evidence"]["fidelity"] == "uncertified"
    assert "outcomes_measured" in report["evidence"] and report["evidence"]["outcomes_measured"] is False
    after = {
        str(p.relative_to(tmp_path)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in tmp_path.rglob("*")
        if p.is_file() and p not in (out1, out2)
    }
    assert after == before


def test_cli_declared_gap_censors_event(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)
    l2_root = tmp_path / "historical"
    agg_dir = tmp_path / "aggTrades"
    shock = BASE + 10_000
    raw = _write_l2_fixture(l2_root, DAY, BASE, shock, shock + 30_000)
    _write_agg_fixture(agg_dir, DAY, BASE, shock)
    report = raw / "reports" / DAY.isoformat() / "_done.json"
    report.write_text(json.dumps({
        "day": DAY.isoformat(), "seed_source": "prev_day_snapshot",
        "gaps": [{"day": DAY.isoformat(), "start": BASE + 15_000,
                  "end": BASE + 50_000, "reason": "snapshot_reseed"}],
    }), encoding="utf-8")
    out = tmp_path / "out.json"
    rc = cli_main([
        "--l2-root", str(l2_root), "--agg-trades-dir", str(agg_dir),
        "--start", "2023-11-14T22:13:20Z", "--end", "2023-11-14T22:14:20Z",
        "--out", str(out), "--min-free-ram-gb", "0",
    ])
    assert rc == 0, capsys.readouterr().err
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["tentative_shocks"] == 1
    assert result["discarded"]["unknown_span"] == 1
    assert result["censor_flags"]["gap"] >= 1
    assert result["classified"] == {"recovered": 0, "depleted": 0, "intermediate": 0}


def _write_l2_stream_fixture(root: Path, day: date, checkpoints, diffs, gaps=()):
    raw = root / "btcusdt" / "depth_l2_raw"
    for sub in ("diff", "checkpoint", "reports"):
        (raw / sub).mkdir(parents=True, exist_ok=True)
    day_str = day.isoformat()
    cp_cols = ["timestamp", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys", "last_u"]
    diff_cols = ["timestamp", "U", "u", "pu", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys"]
    pd.DataFrame(checkpoints, columns=cp_cols).to_parquet(
        raw / "checkpoint" / f"{day_str}.parquet", compression="snappy", index=False)
    pd.DataFrame(diffs, columns=diff_cols).to_parquet(
        raw / "diff" / f"{day_str}.parquet", compression="snappy", index=False)
    report = raw / "reports" / day_str / "_done.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps({
        "day": day_str, "seed_source": "prev_day_snapshot",
        "gaps": [dict(day=day_str, start=s, end=e, reason="snapshot_reseed") for s, e in gaps],
    }), encoding="utf-8")
    return raw


def _write_agg_rows(agg_dir: Path, day: date, rows):
    agg_dir.mkdir(parents=True, exist_ok=True)
    schema = pa.schema([
        ("price", pa.float64()), ("quantity", pa.float64()),
        ("timestamp", pa.int64()), ("is_buyer_maker", pa.bool_()),
    ])
    pq.write_table(pa.Table.from_pylist(rows, schema=schema),
                   agg_dir / f"{day.isoformat()}.parquet")


SEAM = int(datetime(2023, 11, 14, 0, 20, tzinfo=timezone.utc).timestamp() * 1000)
SEAM_SHOCK = SEAM - 10_000


def _seam_fixture(tmp_path, *, include_after_decision=True, broken_pu=False, reseed=False):
    l2_root = tmp_path / "historical"
    agg_dir = tmp_path / "aggTrades"
    cp1 = {
        "timestamp": SEAM - 60_000, "last_u": 1,
        "bid_prices": [99.0], "bid_qtys": [10.0],
        "ask_prices": [100.0], "ask_qtys": [10.0],
    }
    checkpoints = [cp1]
    if reseed:
        checkpoints.append({
            "timestamp": SEAM - 5_000, "last_u": 2,
            "bid_prices": [99.0], "bid_qtys": [10.0],
            "ask_prices": [100.0], "ask_qtys": [5.0],
        })
    diffs = [
        {"timestamp": SEAM_SHOCK, "U": 2, "u": 2, "pu": 999 if broken_pu else 1,
         "bid_prices": [], "bid_qtys": [], "ask_prices": [100.0], "ask_qtys": [4.0]},
        {"timestamp": SEAM - 2_000, "U": 3, "u": 3, "pu": 2,
         "bid_prices": [], "bid_qtys": [], "ask_prices": [100.0], "ask_qtys": [4.0]},
        {"timestamp": SEAM + 51, "U": 4, "u": 4, "pu": 3,
         "bid_prices": [], "bid_qtys": [], "ask_prices": [100.0], "ask_qtys": [4.0]},
    ]
    if include_after_decision:
        # Outside the requested window but bounded lookahead witnesses continuity;
        # its future book value must never be applied at the +30s decision.
        diffs.append({"timestamp": SEAM + 25_000, "U": 5, "u": 5, "pu": 4,
                      "bid_prices": [], "bid_qtys": [], "ask_prices": [100.0], "ask_qtys": [10.0]})
    _write_l2_stream_fixture(l2_root, DAY, checkpoints, diffs)
    _write_agg_rows(agg_dir, DAY, [{
        "timestamp": SEAM_SHOCK, "price": 100.0, "quantity": 4.0, "is_buyer_maker": False,
    }])
    return l2_root, agg_dir


def test_cli_seam_continuous_stream_depleted_no_false_truncated(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)
    l2_root, agg_dir = _seam_fixture(tmp_path)
    out = tmp_path / "seam.json"
    rc = cli_main([
        "--l2-root", str(l2_root), "--agg-trades-dir", str(agg_dir),
        "--start", "2023-11-14T00:19:49Z", "--end", "2023-11-14T00:20:20Z",
        "--out", str(out), "--min-free-ram-gb", "0",
    ])
    captured = capsys.readouterr()
    assert rc == 0 and captured.err == "", (rc, captured.err)
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["tentative_shocks"] == 1
    assert result["classified"] == {"recovered": 0, "depleted": 1, "intermediate": 0}
    assert result["discarded"] == {
        "overlap": 0, "unknown_span": 0, "incomplete_end_of_window": 0,
    }
    assert result["censor_flags"]["truncated"] == 0
    assert result["unknown_seconds"].get("truncated", 0) == 0
    assert result["by_side"]["ask"]["classified"]["depleted"] == 1


def _seam_tail_fixture(tmp_path, next_diff):
    l2_root = tmp_path / "historical"
    agg_dir = tmp_path / "aggTrades"
    decision = SEAM + 20_000
    checkpoints = [{
        "timestamp": SEAM - 60_000, "last_u": 1,
        "bid_prices": [99.0], "bid_qtys": [10.0],
        "ask_prices": [100.0], "ask_qtys": [10.0],
    }]
    diffs = [
        {"timestamp": SEAM_SHOCK, "U": 2, "u": 2, "pu": 1,
         "bid_prices": [], "bid_qtys": [], "ask_prices": [100.0], "ask_qtys": [4.0]},
        {"timestamp": decision - 1_000, "U": 3, "u": 3, "pu": 2,
         "bid_prices": [], "bid_qtys": [], "ask_prices": [100.0], "ask_qtys": [4.0]},
        next_diff,
    ]
    _write_l2_stream_fixture(l2_root, DAY, checkpoints, diffs)
    _write_agg_rows(agg_dir, DAY, [{
        "timestamp": SEAM_SHOCK, "price": 100.0, "quantity": 4.0, "is_buyer_maker": False,
    }])
    return l2_root, agg_dir


def test_cli_broken_next_event_after_decision_censors(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)
    decision = SEAM + 20_000
    l2_root, agg_dir = _seam_tail_fixture(tmp_path, {
        "timestamp": decision + 1, "U": 9, "u": 9, "pu": 8,
        "bid_prices": [], "bid_qtys": [], "ask_prices": [100.0], "ask_qtys": [4.0],
    })
    out = tmp_path / "broken_next.json"
    rc = cli_main([
        "--l2-root", str(l2_root), "--agg-trades-dir", str(agg_dir),
        "--start", "2023-11-14T00:19:49Z", "--end", "2023-11-14T00:20:20Z",
        "--out", str(out), "--min-free-ram-gb", "0",
    ])
    captured = capsys.readouterr()
    assert rc == 0 and captured.err == "", (rc, captured.err)
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["tentative_shocks"] == 1
    assert result["discarded"]["unknown_span"] == 1
    assert result["censor_flags"]["gap"] >= 1
    assert result["classified"] == {"recovered": 0, "depleted": 0, "intermediate": 0}


def test_cli_far_future_update_outside_lookahead_censors(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)
    decision = SEAM + 20_000
    l2_root, agg_dir = _seam_tail_fixture(tmp_path, {
        "timestamp": decision + 3 * 60 * 60 * 1000, "U": 4, "u": 4, "pu": 3,
        "bid_prices": [], "bid_qtys": [], "ask_prices": [100.0], "ask_qtys": [4.0],
    })
    out = tmp_path / "far_future.json"
    rc = cli_main([
        "--l2-root", str(l2_root), "--agg-trades-dir", str(agg_dir),
        "--start", "2023-11-14T00:19:49Z", "--end", "2023-11-14T00:20:20Z",
        "--out", str(out), "--min-free-ram-gb", "0",
    ])
    captured = capsys.readouterr()
    assert rc == 0 and captured.err == "", (rc, captured.err)
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["tentative_shocks"] == 1
    assert result["discarded"]["unknown_span"] == 1
    assert result["censor_flags"]["truncated"] >= 1
    assert result["classified"] == {"recovered": 0, "depleted": 0, "intermediate": 0}


def test_cli_genuine_missing_suffix_censors(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)
    l2_root, agg_dir = _seam_fixture(tmp_path, include_after_decision=False)
    out = tmp_path / "missing.json"
    rc = cli_main([
        "--l2-root", str(l2_root), "--agg-trades-dir", str(agg_dir),
        "--start", "2023-11-14T00:19:49Z", "--end", "2023-11-14T00:20:20Z",
        "--out", str(out), "--min-free-ram-gb", "0",
    ])
    assert rc == 0, capsys.readouterr().err
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["tentative_shocks"] == 1
    assert result["discarded"]["unknown_span"] == 1
    assert result["censor_flags"]["truncated"] >= 1
    assert result["classified"] == {"recovered": 0, "depleted": 0, "intermediate": 0}


def test_cli_broken_sequence_and_reseed_still_censor(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)
    for name, kwargs, flag in (
        ("broken", {"broken_pu": True}, "gap"),
        ("reseed", {"reseed": True}, "reseed"),
    ):
        case = tmp_path / name
        case.mkdir()
        l2_root, agg_dir = _seam_fixture(case, **kwargs)
        out = case / "out.json"
        rc = cli_main([
            "--l2-root", str(l2_root), "--agg-trades-dir", str(agg_dir),
            "--start", "2023-11-14T00:19:49Z", "--end", "2023-11-14T00:20:20Z",
            "--out", str(out), "--min-free-ram-gb", "0",
        ])
        assert rc == 0, capsys.readouterr().err
        result = json.loads(out.read_text(encoding="utf-8"))
        assert result["tentative_shocks"] == 1
        assert result["discarded"]["unknown_span"] == 1
        assert result["censor_flags"][flag] >= 1
        assert result["classified"] == {"recovered": 0, "depleted": 0, "intermediate": 0}


@pytest.mark.parametrize("bad_field", ["quantity", "price", "is_buyer_maker"])
def test_cli_null_trade_field_localized_censors_without_abort(tmp_path, monkeypatch, capsys, bad_field):
    from backend_nautilus.analysis.edge_scan import safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)
    l2_root = tmp_path / "historical"
    agg_dir = tmp_path / "aggTrades"
    start, shock, end = BASE, BASE + 10_000, BASE + 60_000
    _write_l2_fixture(l2_root, DAY, start, shock, shock + 30_000)
    bad = {"timestamp": shock + 2_000, "price": 100.0, "quantity": 1.0, "is_buyer_maker": False}
    bad[bad_field] = None
    _write_agg_rows(agg_dir, DAY, [
        {"timestamp": shock, "price": 100.0, "quantity": 4.0, "is_buyer_maker": False},
        bad,
    ])
    before = {
        str(p.relative_to(tmp_path)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in tmp_path.rglob("*") if p.is_file()
    }
    out = tmp_path / "out.json"
    rc = cli_main([
        "--l2-root", str(l2_root), "--agg-trades-dir", str(agg_dir),
        "--start", "2023-11-14T22:13:20Z", "--end", "2023-11-14T22:14:20Z",
        "--out", str(out), "--min-free-ram-gb", "0",
    ])
    captured = capsys.readouterr()
    assert rc == 0 and captured.err == "", (rc, captured.err)
    assert "tentative=1" in captured.out
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["tentative_shocks"] == 1
    assert result["rejected_trades"] == 1
    assert result["discarded"]["unknown_span"] == 1
    assert result["censor_flags"]["invalid_trade"] == 1
    assert result["classified"] == {"recovered": 0, "depleted": 0, "intermediate": 0}
    after = {
        str(p.relative_to(tmp_path)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in tmp_path.rglob("*") if p.is_file() and p != out
    }
    assert after == before


def test_cli_out_of_window_nulls_ignored_and_null_timestamp_fails_closed(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)
    l2_root = tmp_path / "historical"
    agg_dir = tmp_path / "aggTrades"
    start, shock, end = BASE, BASE + 10_000, BASE + 60_000
    _write_l2_fixture(l2_root, DAY, start, shock, shock + 30_000)
    _write_agg_rows(agg_dir, DAY, [
        {"timestamp": shock, "price": 100.0, "quantity": 4.0, "is_buyer_maker": False},
        {"timestamp": end + 1_000, "price": None, "quantity": None, "is_buyer_maker": None},
    ])
    out = tmp_path / "ok.json"
    rc = cli_main([
        "--l2-root", str(l2_root), "--agg-trades-dir", str(agg_dir),
        "--start", "2023-11-14T22:13:20Z", "--end", "2023-11-14T22:14:20Z",
        "--out", str(out), "--min-free-ram-gb", "0",
    ])
    assert rc == 0, capsys.readouterr().err
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["rejected_trades"] == 0
    assert result["tentative_shocks"] == 1
    assert result["classified"]["depleted"] == 1

    null_ts_dir = tmp_path / "null_ts"
    _write_agg_rows(null_ts_dir, DAY, [
        {"timestamp": None, "price": 100.0, "quantity": 4.0, "is_buyer_maker": False},
    ])
    out2 = tmp_path / "fail.json"
    rc = cli_main([
        "--l2-root", str(l2_root), "--agg-trades-dir", str(null_ts_dir),
        "--start", "2023-11-14T22:13:20Z", "--end", "2023-11-14T22:14:20Z",
        "--out", str(out2), "--min-free-ram-gb", "0",
    ])
    captured = capsys.readouterr()
    assert rc == 2
    assert "null aggTrades timestamp" in captured.err
    assert not out2.exists()


def test_decimal_band_drop_match_and_classification_exact_boundaries():
    pre = snap(BASE, {50599.0: 10.0}, {50600.0: 1.0, 50625.3: 1.0})
    post = snap(BASE + 1000, {50599.0: 10.0}, {50600.0: 0.7, 50625.3: 0.7})
    good = nominate_side("ask", pre, post, {50600.0: 0.3, 50625.3: 0.3})
    assert good is not None
    assert good["base_qty"] == 2.0
    assert good["drop_qty"] == 0.6
    assert good["band_high"] == 50625.3
    # Prices just above the exact 5 bps edge are excluded (no broad epsilon).
    for edge in (50625.4, 50625.30001):
        pre_out = snap(BASE, {50599.0: 10.0}, {50600.0: 1.0, edge: 1.0})
        post_out = snap(BASE + 1000, {50599.0: 10.0}, {50600.0: 0.7, edge: 0.7})
        out = nominate_side("ask", pre_out, post_out, {50600.0: 0.3, edge: 0.3})
        assert out is not None and out["base_qty"] == 1.0
    # 30% drop threshold is exact in decimal (float division failed at 0.2999...).
    p30 = snap(BASE, {99.0: 10.0}, {100.0: 0.030})
    q30 = snap(BASE + 1000, {99.0: 10.0}, {100.0: 0.021})
    at30 = nominate_side("ask", p30, q30, {100.0: 0.005})
    assert at30 is not None and at30["drop_ratio"] == 0.3
    assert nominate_side("ask", p30, snap(BASE + 1000, {99.0: 10.0}, {100.0: 0.0211}),
                         {100.0: 0.005}) is None
    # Attribution 50% boundary exactly nominates; just below/above behave.
    assert nominate_side("ask", p30, q30, {100.0: 0.0045}) is not None
    assert nominate_side("ask", p30, q30, {100.0: 0.0046}) is not None
    assert nominate_side("ask", p30, q30, {100.0: 0.0044}) is None
    # 80% recovery and 50% depletion boundaries are exact in decimal.
    assert classify_ratio(0.025, 0.020) == "recovered"
    assert classify_ratio(0.025, 0.0199) == "intermediate"
    assert classify_ratio(0.025, 0.0201) == "recovered"
    assert classify_ratio(0.030, 0.015) == "depleted"
    assert classify_ratio(0.030, 0.0151) == "intermediate"
    assert classify_ratio(0.030, 0.0149) == "depleted"


def test_cli_memory_abort_leaves_no_output(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 1024**3)
    l2_root = tmp_path / "historical"
    agg_dir = tmp_path / "aggTrades"
    _write_l2_fixture(l2_root, DAY, BASE, BASE + 10_000, BASE + 40_000)
    _write_agg_fixture(agg_dir, DAY, BASE, BASE + 10_000)
    out = tmp_path / "out.json"
    rc = cli_main([
        "--l2-root", str(l2_root), "--agg-trades-dir", str(agg_dir),
        "--start", "2023-11-14T22:13:20Z", "--end", "2023-11-14T22:14:20Z",
        "--out", str(out), "--min-free-ram-gb", "15",
    ])
    assert rc == 3
    assert "available system RAM" in capsys.readouterr().err
    assert not out.exists()
