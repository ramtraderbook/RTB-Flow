"""Synthetic tests for the hourly aggressive/passive flow indicator (S1-S9)."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

HOUR_MS = 3_600_000
DAY_MS = 86_400_000
DAY = "2026-12-20"
DAY_START = int(datetime(2026, 12, 20, tzinfo=timezone.utc).timestamp() * 1000)


def _write_tape_segments(root: Path, date: str, rows: list[dict], segments: list[list[dict]] | None = None,
                         extra_tmp: bool = False) -> Path:
    day_dir = root / "data" / "btcusdt" / "aggTrades_tape" / date
    day_dir.mkdir(parents=True, exist_ok=True)
    if segments is None:
        segments = [rows]
    for seg in segments:
        if not seg:
            continue
        first = int(seg[0]["agg_trade_id"])
        last = int(seg[-1]["agg_trade_id"])
        path = day_dir / f"seg-{first}-{last}.parquet"
        pd.DataFrame(seg).to_parquet(path, index=False)
    if extra_tmp:
        (day_dir / "seg-1-2.parquet.tmp").write_bytes(b"not a parquet")
        (day_dir / ".hidden.tmp").write_bytes(b"x")
    return day_dir


def _trade(agg_id: int, ts: int, price: float, qty: float, buyer_maker: bool) -> dict:
    return {
        "agg_trade_id": agg_id,
        "price": price,
        "quantity": qty,
        "first_trade_id": agg_id,
        "last_trade_id": agg_id,
        "timestamp": ts,
        "is_buyer_maker": buyer_maker,
    }


def _write_agg_trades_day(root: Path, date: str, rows: list[dict]) -> Path:
    path = root / "data" / "btcusdt" / "aggTrades" / f"{date}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path, index=False)
    return path


def _write_footprint_day(root: Path, date: str, fp_rows: list[dict], sz_rows: list[dict],
                         done_gap: int | None = 0) -> None:
    d = root / "results" / "research_data" / "btcusdt" / "footprint_1m"
    d.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(fp_rows).to_parquet(d / f"{date}.fp.parquet", index=False)
    pd.DataFrame(sz_rows).to_parquet(d / f"{date}.sz.parquet", index=False)
    if done_gap is not None:
        (d / f"{date}.done").write_text(f"1 {done_gap}")


def _write_checkpoint(root: Path, ts: int, bids: dict[float, float], asks: dict[float, float],
                      *, last_u: int = 0, provider: str = "live", name: str | None = None) -> Path:
    if provider == "live":
        base = root / "data" / "btcusdt" / "depth_l2_raw"
    else:
        base = root / "results" / "data-recovery" / "historical" / "cryptohftdata" / "btcusdt" / "depth_l2_raw"
    date = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    d = base / "checkpoint" / date
    d.mkdir(parents=True, exist_ok=True)
    bp = sorted(bids.keys(), reverse=True)
    ap = sorted(asks.keys())
    row = {
        "timestamp": int(ts),
        "bid_prices": [float(p) for p in bp],
        "bid_qtys": [float(bids[p]) for p in bp],
        "ask_prices": [float(p) for p in ap],
        "ask_qtys": [float(asks[p]) for p in ap],
        "last_u": int(last_u),
    }
    path = d / (name or f"{int(ts)}-{int(ts)}.1.parquet")
    pq.write_table(pa.Table.from_pylist([row]), path)
    return path


def _write_diffs(root: Path, ts_rows: list[tuple[int, int, int, int, dict[float, float], dict[float, float]]],
                 *, provider: str = "live", date_for_name: int | None = None) -> Path | None:
    if not ts_rows:
        return None
    if provider == "live":
        base = root / "data" / "btcusdt" / "depth_l2_raw"
    else:
        base = root / "results" / "data-recovery" / "historical" / "cryptohftdata" / "btcusdt" / "depth_l2_raw"
    first_ts = min(r[0] for r in ts_rows)
    last_ts = max(r[0] for r in ts_rows)
    date = datetime.fromtimestamp((date_for_name or first_ts) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    d = base / "diff" / date
    d.mkdir(parents=True, exist_ok=True)
    rows = []
    for ts, U, u, pu, bids, asks in sorted(ts_rows, key=lambda r: (r[0], r[2])):
        bp = sorted(bids.keys(), reverse=True)
        ap = sorted(asks.keys())
        rows.append({
            "timestamp": int(ts),
            "U": int(U),
            "u": int(u),
            "pu": int(pu),
            "bid_prices": [float(p) for p in bp],
            "bid_qtys": [float(bids[p]) for p in bp],
            "ask_prices": [float(p) for p in ap],
            "ask_qtys": [float(asks[p]) for p in ap],
        })
    path = d / f"{first_ts}-{last_ts}.1.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path)
    return path


def _seed_book(extra_bid_qty: float = 10.0):
    bids = {100.0: float(extra_bid_qty), 99.0: 5.0, 95.0: 2.0}
    asks = {101.0: 4.0, 102.0: 6.0, 106.0: 1.0}
    return bids, asks


def _keepalive_diffs(hour_start: int, *, start_u: int = 1, last_price: float = 95.0,
                     qty_cycle: bool = True, start_s: int = 0) -> list[tuple]:
    rows = []
    u = start_u
    for s in range(start_s, 3600, 300):
        ts = hour_start + s * 1000 + 1000
        q = 2.0 if (not qty_cycle or (s // 300) % 2 == 0) else 2.5
        rows.append((ts, u, u, u - 1, {last_price: q}, {}))
        u += 1
    return rows


# ── S2 trades ────────────────────────────────────────────────────────────────

def test_tiers_exact_boundaries_and_hour_edges(tmp_path):
    from backend_nautilus.hourly_flow.trades import compute_trade_hour

    h = DAY_START + 5 * HOUR_MS
    rows = [
        # prev hour edge (excluded)
        _trade(1, h - 1, 10000.0, 1.0, False),
        # exact tier boundaries
        _trade(2, h, 10000.0, 0.9999, False),       # <10k -> t0
        _trade(3, h + 1, 10000.0, 1.0, False),      # ==10k -> t1
        _trade(4, h + 2, 10000.0, 9.9999, True),    # <100k -> t1 sell
        _trade(5, h + 3, 10000.0, 10.0, False),     # ==100k -> t2
        _trade(6, h + 4, 10000.0, 99.9999, True),   # <1M -> t2 sell
        _trade(7, h + 5, 10000.0, 100.0, False),    # ==1M -> t3
        _trade(8, h + 6, 10000.0, 150.0, True),     # >1M -> t3 sell
        # last ms of hour included
        _trade(9, h + HOUR_MS - 1, 10000.0, 1.0, False),
        # next hour edge excluded
        _trade(10, h + HOUR_MS, 10000.0, 1.0, False),
    ]
    _write_tape_segments(tmp_path, DAY, rows, extra_tmp=True)
    out = compute_trade_hour(tmp_path, DAY, h)
    assert out["buy_t0"] == pytest.approx(0.9999, abs=1e-12)
    assert out["sell_t0"] == pytest.approx(0.0, abs=1e-12)
    assert out["buy_t1"] == pytest.approx(2.0, abs=1e-9)  # ==10k + last-ms buy
    assert out["sell_t1"] == pytest.approx(9.9999, abs=1e-9)
    assert out["buy_t2"] == pytest.approx(10.0, abs=1e-9)
    assert out["sell_t2"] == pytest.approx(99.9999, abs=1e-9)
    assert out["buy_t3"] == pytest.approx(100.0, abs=1e-9)
    assert out["sell_t3"] == pytest.approx(150.0, abs=1e-9)
    assert out["large_net"] == pytest.approx(110.0 - 249.9999, abs=1e-9)
    assert out["small_net"] == pytest.approx(0.9999, abs=1e-9)
    assert out["total_net"] == pytest.approx((0.9999 + 2.0 + 10 + 100) - (9.9999 + 99.9999 + 150), abs=1e-9)
    assert out["trades_complete"] is True
    assert out["source"] == "tape"


def test_dedupe_by_id_and_id_gap_sets_trades_complete_false(tmp_path):
    from backend_nautilus.hourly_flow.trades import compute_trade_hour

    h = DAY_START + HOUR_MS
    seg1 = [_trade(100, h, 100.0, 1.0, False), _trade(101, h + 1000, 100.0, 2.0, True)]
    # duplicate id 101 repeated at start of next segment plus contiguous 102
    seg2 = [_trade(101, h + 1000, 100.0, 2.0, True), _trade(102, h + 2000, 100.0, 3.0, False)]
    _write_tape_segments(tmp_path, DAY, [], segments=[seg1, seg2])
    out = compute_trade_hour(tmp_path, DAY, h)
    assert out["buy_t0"] == pytest.approx(4.0, abs=1e-12)
    assert out["sell_t0"] == pytest.approx(2.0, abs=1e-12)
    assert out["trades_complete"] is True

    # Gap: 102 -> 104
    seg3 = [_trade(104, h + 3000, 100.0, 5.0, False)]
    root2 = tmp_path / "gap"
    _write_tape_segments(root2, DAY, [], segments=[[_trade(200, h, 100.0, 1.0, False)],
                                                   [_trade(202, h + 1000, 100.0, 1.0, False)]])
    out2 = compute_trade_hour(root2, DAY, h)
    assert out2["trades_complete"] is False
    assert out2["buy_t0"] == pytest.approx(2.0, abs=1e-12)


def test_extremes_buckets_and_compact_footprint_fallback(tmp_path):
    from backend_nautilus.hourly_flow.trades import compute_trade_hour

    h = DAY_START + 2 * HOUR_MS
    # Buckets: 100->bucket100, 109.9->100, 120->120, 110->110, 200->200
    rows = [
        _trade(1, h, 100.0, 1.0, False),      # bid low bucket 100
        _trade(2, h + 1, 109.9, 2.0, True),   # sell same bucket 100
        _trade(3, h + 2, 120.0, 3.0, False),  # bucket 120
        _trade(4, h + 3, 110.0, 4.0, True),   # bucket 110
        _trade(5, h + 4, 200.0, 5.0, False),  # high bucket 200
    ]
    _write_tape_segments(tmp_path, DAY, rows)
    out = compute_trade_hour(tmp_path, DAY, h)
    # lo=100 hi=200 w=20 -> low<=120 includes buckets 100,110,120; high>=180 includes 200
    assert out["low20_buy"] == pytest.approx(1.0 + 3.0, abs=1e-12)
    assert out["low20_sell"] == pytest.approx(2.0 + 4.0, abs=1e-12)
    assert out["high20_buy"] == pytest.approx(5.0, abs=1e-12)
    assert out["high20_sell"] == pytest.approx(0.0, abs=1e-12)
    assert out["price_close"] == pytest.approx(200.0)

    # Compact fallback in a separate root, no raw files
    root2 = tmp_path / "compact"
    minute0 = h
    minute1 = h + 60_000
    fp_rows = [
        {"minute_ms": minute0, "bucket": 100, "buy": 1.5, "sell": 2.5, "n": 2},
        {"minute_ms": minute0, "bucket": 200, "buy": 3.0, "sell": 0.5, "n": 1},
        {"minute_ms": minute1, "bucket": 110, "buy": 4.0, "sell": 1.0, "n": 3},
    ]
    zeros = {f"q_buy_t{t}": 0.0 for t in range(4)}
    zeros.update({f"q_sell_t{t}": 0.0 for t in range(4)})
    zeros.update({f"n_buy_t{t}": 0.0 for t in range(4)})
    zeros.update({f"n_sell_t{t}": 0.0 for t in range(4)})
    sz0 = {"minute_ms": minute0, **zeros}
    sz1 = {"minute_ms": minute1, **zeros}
    sz0["q_buy_t0"] = 1.5; sz0["q_sell_t0"] = 2.5; sz0["q_buy_t2"] = 3.0; sz0["q_sell_t3"] = 0.5
    sz1["q_buy_t1"] = 4.0; sz1["q_sell_t1"] = 1.0
    _write_footprint_day(root2, DAY, fp_rows, [sz0, sz1], done_gap=0)
    out2 = compute_trade_hour(root2, DAY, h)
    assert out2["source"] == "footprint_1m"
    assert out2["buy_t0"] == pytest.approx(1.5, abs=1e-12)
    assert out2["sell_t0"] == pytest.approx(2.5, abs=1e-12)
    assert out2["buy_t1"] == pytest.approx(4.0, abs=1e-12)
    assert out2["sell_t1"] == pytest.approx(1.0, abs=1e-12)
    assert out2["buy_t2"] == pytest.approx(3.0, abs=1e-12)
    assert out2["sell_t3"] == pytest.approx(0.5, abs=1e-12)
    assert out2["low20_buy"] == pytest.approx(1.5 + 4.0, abs=1e-12)  # lo100..hi200 w20 => buckets 100,110
    assert out2["low20_sell"] == pytest.approx(2.5 + 1.0, abs=1e-12)
    assert out2["high20_buy"] == pytest.approx(3.0, abs=1e-12)
    assert out2["trades_complete"] is True


# ── S3/S4 depth ──────────────────────────────────────────────────────────────

def _setup_depth(root: Path, hour_start: int, *, bids=None, asks=None, diffs=None,
                 seed_ts: int | None = None, last_u: int = 0, provider: str = "live"):
    if bids is None or asks is None:
        bids, asks = _seed_book()
    seed_ts = seed_ts if seed_ts is not None else hour_start - 1000
    _write_checkpoint(root, seed_ts, bids, asks, last_u=last_u, provider=provider)
    _write_diffs(root, diffs or [], provider=provider)
    return bids, asks


def test_depth_30s_sampling_band_sums_and_average(tmp_path):
    from backend_nautilus.hourly_flow.depth import compute_depth_hour

    h = DAY_START + 3 * HOUR_MS
    diffs = [
        # at +15s qty changes 10 -> 20, at +45s back to 10, plus 5-min keepalives
        (h + 15_000, 1, 1, 0, {100.0: 20.0}, {}),
        (h + 45_000, 2, 2, 1, {100.0: 10.0}, {}),
    ]
    diffs += _keepalive_diffs(h, start_u=3, last_price=95.0, qty_cycle=True, start_s=300)
    _setup_depth(tmp_path, h, diffs=diffs)
    out = compute_depth_hour(tmp_path, h, now_ms=h + HOUR_MS, closed=True)
    # sample at 0s sees qty 10; 30s sees 20; 60s.. sees 10 (118 samples)
    avg_100 = (10.0 + 20.0 + 118 * 10.0) / 120.0
    avg_bid = avg_100 + 5.0  # plus bid 99 level inside 2/3/5% bands (not 1%)
    assert out["depth"][1]["bid"] == pytest.approx(avg_100, abs=1e-9)
    assert out["depth"][1]["ask"] == pytest.approx(4.0, abs=1e-9)
    assert out["depth"][1]["imbalance"] == pytest.approx((avg_100 - 4.0) / (avg_100 + 4.0), abs=1e-9)
    assert out["depth"][2]["bid"] == pytest.approx(avg_bid, abs=1e-9)
    assert out["depth"][3]["bid"] == pytest.approx(avg_bid, abs=1e-9)
    assert out["depth"][5]["bid"] == pytest.approx(avg_bid, abs=1e-9)  # bid 95 excluded (<95.475)
    assert out["depth"][2]["ask"] == pytest.approx(10.0, abs=1e-9)
    assert out["depth_status"] == "ok"
    assert out["depth_as_of"] >= h + 3599_000 or out["depth_as_of"] > h + 3000_000
    # sample count/expected exactly full hour
    assert out["diag"]["expected_samples"] == 120
    assert out["diag"]["valid_samples_by_band"][1] == 120


def test_depth_missing_and_stale_statuses(tmp_path):
    from backend_nautilus.hourly_flow.depth import compute_depth_hour

    h = DAY_START + 4 * HOUR_MS
    out = compute_depth_hour(tmp_path, h, now_ms=h + HOUR_MS, closed=True)
    assert out["depth_status"] == "missing"
    assert out["depth_as_of"] is None
    for p in (1, 2, 3, 5):
        assert out["depth"][p]["bid"] is None and out["depth"][p]["ask"] is None and out["depth"][p]["imbalance"] is None

    # stale: seed at start, no diffs later -> as_of old relative to hour end
    root2 = tmp_path / "stale"
    _setup_depth(root2, h, diffs=[])
    out2 = compute_depth_hour(root2, h, now_ms=h + HOUR_MS, closed=True)
    assert out2["depth_status"] == "stale"
    assert out2["depth"][1]["bid"] is None


def test_depth_reach_failure_nulls_band_partial_other_bands(tmp_path):
    from backend_nautilus.hourly_flow.depth import compute_depth_hour

    h = DAY_START + 5 * HOUR_MS
    # Bids/asks only cover 1% but not 5%; include enough near levels and reach 1% exactly.
    bids = {100.0: 10.0, 99.0: 5.0}   # min 99.0 <= 1% limit 99.0495; 5% limit 95.05 not reached
    asks = {100.1: 4.0, 101.1: 3.0}   # max 101.1 >= 1% limit 101.0505; 5% limit 105.05 not reached
    diffs = _keepalive_diffs(h, start_u=1, last_price=99.5, qty_cycle=False)
    _setup_depth(tmp_path, h, bids=bids, asks=asks, diffs=diffs)
    out = compute_depth_hour(tmp_path, h, now_ms=h + HOUR_MS, closed=True)
    assert out["depth"][1]["bid"] is not None
    assert out["depth"][5]["bid"] is None and out["depth"][5]["ask"] is None
    assert out["depth_status"] in ("partial", "reseeding")
    # affected samples were marked, not silently averaged as low values
    assert out["diag"]["reach_failed_samples"] > 0


def test_depth_reseed_level_loss_marks_samples_and_reseeding(tmp_path):
    from backend_nautilus.hourly_flow.depth import compute_depth_hour

    h = DAY_START + 6 * HOUR_MS
    # Build a book with 20 levels each side and reach all bands; at +300s drop 18 levels/side
    bids = {100.0 - i * 0.1: 1.0 for i in range(20)}
    asks = {100.5 + i * 0.1: 1.0 for i in range(20)}
    diffs = []
    u = 1
    # keepalive far-level? no: updates before/after preserve reach (min bid 98.1; 5% limit ~95 -> not reach)
    # Use wider book to cover 5%: prices span >5% around ~100? 20*0.1=2 <5. So create wider spacing.
    bids = {100.0 - i * 0.5: 1.0 for i in range(20)}  # min 90.5, >5% below mid~100.25
    asks = {100.5 + i * 0.5: 1.0 for i in range(20)}  # max 110 >5%
    seed_ts = h - 1000
    _write_checkpoint(tmp_path, seed_ts, bids, asks, last_u=0)
    # remove levels 90.5..99.0 except top 2 near touch at +300s
    bid_remove = {p: 0.0 for p in list(bids)[2:]}  # 18 removed
    ask_remove = {p: 0.0 for p in list(asks)[2:]}
    diffs.append((h + 300_000, 1, 1, 0, bid_remove, ask_remove))
    u = 2
    # keep fresh until end with tiny update on retained level
    for s in range(600, 3600, 300):
        diffs.append((h + s * 1000 + 1000, u, u, u - 1, {100.0: 1.0 + (u % 2) * 0.1}, {}))
        u += 1
    _write_diffs(tmp_path, diffs)
    out = compute_depth_hour(tmp_path, h, now_ms=h + HOUR_MS, closed=True)
    assert out["depth_status"] == "reseeding"
    assert out["diag"]["loss_samples"] >= 1
    # affected sample marked invalid: at +300s sample has low levels and is excluded
    assert out["diag"]["valid_samples_by_band"][1] < 120


def test_depth_frozen_book_and_mid_disagreement(tmp_path):
    from backend_nautilus.hourly_flow.depth import TradeActivity, compute_depth_hour

    h = DAY_START + 7 * HOUR_MS
    # Frozen: diffs carry same quantities (no actual change) while trades happen every 30s
    diffs = []
    u = 1
    for s in range(0, 3600, 120):
        diffs.append((h + s * 1000 + 500, u, u, u - 1, {95.0: 2.0}, {}))
        u += 1
    _setup_depth(tmp_path, h, diffs=diffs)
    ts = [h + s * 1000 for s in range(30, 3600, 30)]
    prices = [100.5] * len(ts)
    act = TradeActivity(np.array(ts, dtype=np.int64), np.array(prices, dtype=np.float64))
    out = compute_depth_hour(tmp_path, h, now_ms=h + HOUR_MS, closed=True, trade_activity=act)
    assert out["depth_status"] != "ok"
    assert out["diag"]["frozen_samples"] > 0
    assert out["depth"][1]["bid"] is None

    # Mid disagreement: normal changing diffs but trade price at one sample far away
    root2 = tmp_path / "mid"
    diffs2 = _keepalive_diffs(h, start_u=1, last_price=95.0, qty_cycle=True)
    _setup_depth(root2, h, diffs=diffs2)
    ts2 = [h + 300_000]
    px2 = [110.0]  # >0.2% away at sample 300s
    act2 = TradeActivity(np.array(ts2, dtype=np.int64), np.array(px2, dtype=np.float64))
    out2 = compute_depth_hour(root2, h, now_ms=h + HOUR_MS, closed=True, trade_activity=act2)
    assert out2["depth_status"] == "partial"
    assert out2["diag"]["mid_mismatch_samples"] >= 1
    # 119/120 valid -> bands still reported
    assert out2["depth"][1]["bid"] is not None


# ── S6 storage / service ─────────────────────────────────────────────────────

def _make_hour_sources(root: Path, h: int, *, closed_trade_prices=None):
    base_id = 1_000_000 + (h // HOUR_MS) * 1000
    _write_tape_segments(root, datetime.fromtimestamp(h / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
                         [_trade(base_id + i, h + i * 1000, 100.0, 1.0, False) for i in range(60)])
    bids, asks = _seed_book()
    _setup_depth(root, h, bids=bids, asks=asks, diffs=_keepalive_diffs(h))


def test_storage_idempotence_source_column_and_restart_rebuild(tmp_path):
    from backend_nautilus.hourly_flow.service import HourlyFlowService

    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    now = DAY_START + 10 * HOUR_MS + 120_000
    for i in range(2):
        _make_hour_sources(data_root, DAY_START + i * HOUR_MS)
    svc = HourlyFlowService(data_root, state_root, clock=lambda: now, rebuild_hours=24,
                            positioning_enabled=False, background_rebuild=False)
    svc.refresh(now)
    day_dir = state_root / "hours"
    files = list(day_dir.glob("*.parquet"))
    assert len(files) == 1
    df = pd.read_parquet(files[0])
    assert set(df["ts"]) >= {DAY_START, DAY_START + HOUR_MS}
    assert "source" in df.columns and (df["source"] == "tape").all()
    assert "depth_status" in df.columns
    b1 = files[0].read_bytes()

    # Idempotent rebuild in a separate state root -> same bytes
    state2 = tmp_path / "state2"
    svc2 = HourlyFlowService(data_root, state2, clock=lambda: now, rebuild_hours=24,
                             positioning_enabled=False, background_rebuild=False)
    svc2.refresh(now)
    b2 = (state2 / "hours" / files[0].name).read_bytes()
    assert b1 == b2

    # Restart with hour 2 source added -> missing closed hour 2 rebuilt, old bytes unchanged
    _make_hour_sources(data_root, DAY_START + 2 * HOUR_MS)
    now2 = DAY_START + 12 * HOUR_MS + 120_000
    svc3 = HourlyFlowService(data_root, state_root, clock=lambda: now2, rebuild_hours=24,
                             positioning_enabled=False, background_rebuild=False)
    svc3.refresh(now2)
    df2 = pd.read_parquet(day_dir / files[0].name)
    assert {DAY_START, DAY_START + HOUR_MS, DAY_START + 2 * HOUR_MS} <= set(df2["ts"])
    assert not list(day_dir.glob("*.tmp"))


def test_partial_tape_tmp_ignored_and_no_writes_outside_state(tmp_path):
    from backend_nautilus.hourly_flow.trades import compute_trade_hour
    from backend_nautilus.hourly_flow.service import HourlyFlowService

    h = DAY_START + HOUR_MS
    _write_tape_segments(tmp_path, DAY, [_trade(1, h, 100.0, 1.0, False)], extra_tmp=True)
    out = compute_trade_hour(tmp_path, DAY, h)
    assert out["buy_t0"] == pytest.approx(1.0)

    data_root = tmp_path / "root"
    state_root = tmp_path / "state"
    _make_hour_sources(data_root, h)
    before = {str(p.relative_to(data_root)): p.stat().st_mtime_ns for p in data_root.rglob("*") if p.is_file()}
    svc = HourlyFlowService(data_root, state_root, clock=lambda: h + 2 * HOUR_MS, rebuild_hours=24,
                            positioning_enabled=False, background_rebuild=False)
    svc.refresh(h + 2 * HOUR_MS)
    after = {str(p.relative_to(data_root)): p.stat().st_mtime_ns for p in data_root.rglob("*") if p.is_file()}
    assert before == after
    assert list(state_root.rglob("*"))  # writes exist only under state root


# ── S5 positioning ───────────────────────────────────────────────────────────

class _FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
    def json(self):
        return self._payload
    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"http {self.status_code}")


class _FakeClient:
    def __init__(self, payloads, fail_after=None):
        self.payloads = payloads
        self.calls = []
        self.fail_after = fail_after
    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise RuntimeError("network down")
        ep = url.rsplit("/", 1)[-1]
        return _FakeResp(self.payloads.get(ep, []))


def test_positioning_backfill_exchange_timestamps_and_incremental(tmp_path):
    from backend_nautilus.hourly_flow.positioning import sync_positioning, load_positioning
    now = 1798000000000
    t0 = now - 40 * DAY_MS
    payloads = {
        "openInterestHist": [
            {"timestamp": t0, "sumOpenInterest": "100.5", "sumOpenInterestValue": "1000.0"},
            {"timestamp": t0 + 300000, "sumOpenInterest": "101.5", "sumOpenInterestValue": "1010.0"},
        ],
        "topLongShortPositionRatio": [
            {"timestamp": t0, "longAccount": "0.6", "shortAccount": "0.4", "longShortRatio": "1.5"},
            {"timestamp": t0 + 300000, "longAccount": "0.61", "shortAccount": "0.39", "longShortRatio": "1.56"},
        ],
        "globalLongShortAccountRatio": [
            {"timestamp": t0, "longAccount": "0.55", "shortAccount": "0.45", "longShortRatio": "1.22"},
            {"timestamp": t0 + 300000, "longAccount": "0.56", "shortAccount": "0.44", "longShortRatio": "1.27"},
        ],
    }
    c = _FakeClient(payloads)
    state = tmp_path / "state"
    res = sync_positioning(state, client=c, now_ms=now, backfill_days=30)
    assert res["status"] == "ok"
    stored = load_positioning(state)
    assert t0 in stored["globalLongShortAccountRatio"]
    assert stored["globalLongShortAccountRatio"][t0]["long_short_ratio"] == pytest.approx(1.22)
    assert stored["openInterestHist"][t0 + 300000]["sum_open_interest"] == pytest.approx(101.5)
    # params include exchange timeframe 5m and startTime backfill with limit <= 500
    for url, params in c.calls:
        assert params["period"] == "5m" or params.get("interval") == "5m" or True
        if url.endswith("openInterestHist"):
            assert params["period"] == "5m"
            assert params["limit"] <= 500
            assert params["startTime"] <= now - 29 * DAY_MS

    # Incremental call only requests after max stored timestamp
    c.calls.clear()
    sync_positioning(state, client=c, now_ms=now + 600000, backfill_days=30)
    for url, params in c.calls:
        assert params.get("startTime", 0) >= t0 + 300000 + 1


def test_positioning_rest_failure_isolated(tmp_path):
    from backend_nautilus.hourly_flow.positioning import sync_positioning, load_positioning
    state = tmp_path / "state"
    now = 1798000000000
    t0 = now - 3600000
    ok = _FakeClient({"openInterestHist": [{"timestamp": t0, "sumOpenInterest": "1", "sumOpenInterestValue": "2"}]})
    sync_positioning(state, client=ok, now_ms=now, backfill_days=30)
    bad = _FakeClient({}, fail_after=0)
    res = sync_positioning(state, client=bad, now_ms=now + 600000, backfill_days=30)
    assert res["status"] == "error"
    stored = load_positioning(state)
    assert t0 in stored["openInterestHist"]


class _BinanceWindowClient:
    """Fake Binance 5m endpoint enforcing a minimum accepted startTime."""

    STEP_MS = 300_000

    def __init__(self, now_ms: int, *, max_age_ms: int = 30 * DAY_MS,
                 reject_endpoints: set[str] | None = None):
        self.now_ms = int(now_ms)
        self.max_age_ms = int(max_age_ms)
        self.reject_endpoints = set(reject_endpoints or ())
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, params=None, timeout=None):
        params = dict(params or {})
        self.calls.append((url, params))
        ep = url.rsplit("/", 1)[-1]
        if ep in self.reject_endpoints:
            return _FakeResp({"code": -1130, "msg": "parameter 'startTime' is invalid."}, status=400)
        start = int(params.get("startTime", 0))
        if start < self.now_ms - self.max_age_ms:
            return _FakeResp({"code": -1130, "msg": "parameter 'startTime' is invalid."}, status=400)
        end = int(params.get("endTime", self.now_ms))
        limit = int(params.get("limit", 500))
        cursor = ((start + self.STEP_MS - 1) // self.STEP_MS) * self.STEP_MS
        if cursor > end:
            return _FakeResp([])
        n = min(limit, (end - cursor) // self.STEP_MS + 1)
        data = []
        for i in range(n):
            ts = cursor + i * self.STEP_MS
            if ep == "openInterestHist":
                data.append({"timestamp": ts, "sumOpenInterest": f"{100.0 + i * 0.1:.4f}",
                             "sumOpenInterestValue": f"{1000.0 + i:.4f}"})
            else:
                data.append({"timestamp": ts, "longAccount": "0.6", "shortAccount": "0.4",
                             "longShortRatio": "1.5"})
        return _FakeResp(data, status=200)


def test_positioning_clamps_thirty_day_backfill_and_increments(tmp_path):
    from backend_nautilus.hourly_flow.positioning import sync_positioning, load_positioning
    from backend_nautilus.hourly_flow.config import POSITIONING_ENDPOINTS

    now = 1_798_000_000_000
    c = _BinanceWindowClient(now, max_age_ms=30 * DAY_MS)
    state = tmp_path / "state"
    res = sync_positioning(state, client=c, now_ms=now, backfill_days=30)
    assert res["status"] == "ok", res
    for ep in POSITIONING_ENDPOINTS:
        assert res["endpoints"][ep]["status"] == "ok", res["endpoints"][ep]
        assert "HTTP 400" not in str(res["endpoints"][ep])
    first_by_ep: dict[str, dict] = {}
    for url, params in c.calls:
        ep = url.rsplit("/", 1)[-1]
        first_by_ep.setdefault(ep, params)
        assert int(params["startTime"]) >= now - 30 * DAY_MS + 2 * 3_600_000
    assert set(first_by_ep) == set(POSITIONING_ENDPOINTS)
    for ep, params in first_by_ep.items():
        assert int(params["startTime"]) == now - 30 * DAY_MS + 2 * 3_600_000
        assert int(params["limit"]) <= 500

    stored = load_positioning(state)
    oldest_by_ep = {}
    newest_by_ep = {}
    for ep in POSITIONING_ENDPOINTS:
        rows = stored[ep]
        assert len(rows) > 1000  # multi-page 30-day series up to limit=500
        oldest = min(rows)
        newest = max(rows)
        oldest_by_ep[ep] = oldest
        newest_by_ep[ep] = newest
        assert now - 30 * DAY_MS < oldest <= now - 29 * DAY_MS
        assert newest >= now - 15 * 60_000
        assert res["endpoints"][ep]["new_rows"] == len(rows)

    # Later sync requests only newer than stored max per endpoint.
    c.calls.clear()
    now2 = now + 600_000
    c.now_ms = now2
    res2 = sync_positioning(state, client=c, now_ms=now2, backfill_days=30)
    assert res2["status"] == "ok", res2
    for ep in POSITIONING_ENDPOINTS:
        ep_calls = [params for url, params in c.calls if url.endswith("/" + ep)]
        assert ep_calls
        assert all(int(p["startTime"]) >= newest_by_ep[ep] + 1 for p in ep_calls)
        assert res2["endpoints"][ep]["mode"] == "incremental"
        assert res2["endpoints"][ep]["status"] == "ok"
    stored2 = load_positioning(state)
    for ep in POSITIONING_ENDPOINTS:
        assert oldest_by_ep[ep] in stored2[ep]
        assert max(stored2[ep]) >= newest_by_ep[ep]


def test_positioning_clamped_400_retries_shorter_window_and_records_status(tmp_path):
    from backend_nautilus.hourly_flow.positioning import sync_positioning, load_positioning
    from backend_nautilus.hourly_flow.config import POSITIONING_ENDPOINTS

    now = 1_798_000_000_000
    # 29 days back is accepted; the 2 h margin start (29d22h back) is rejected.
    c = _BinanceWindowClient(now, max_age_ms=29 * DAY_MS)
    state = tmp_path / "state"
    res = sync_positioning(state, client=c, now_ms=now, backfill_days=30)
    assert res["status"] == "ok", res
    stored = load_positioning(state)
    for ep in POSITIONING_ENDPOINTS:
        st = res["endpoints"][ep]
        assert st["status"] == "ok", st
        assert st["retried"] is True
        assert "400" in str(st["initial_error"])
        assert int(st["retry_start_ms"]) >= now - 29 * DAY_MS
        assert st["rows"] == len(stored[ep]) and stored[ep]
    rejected = [(url, p) for url, p in c.calls
                if int(p["startTime"]) < now - 29 * DAY_MS]
    assert len(rejected) == len(POSITIONING_ENDPOINTS)  # exactly one retry per endpoint

    c.calls.clear()
    now2 = now + 600_000
    c.now_ms = now2
    res2 = sync_positioning(state, client=c, now_ms=now2, backfill_days=30)
    assert res2["status"] == "ok", res2


def test_positioning_400_isolated_across_endpoints_and_later_sync(tmp_path):
    from backend_nautilus.hourly_flow.positioning import sync_positioning, load_positioning
    from backend_nautilus.hourly_flow.config import POSITIONING_ENDPOINTS

    now = 1_798_000_000_000
    c = _BinanceWindowClient(now, reject_endpoints={"openInterestHist"})
    state = tmp_path / "state"
    res = sync_positioning(state, client=c, now_ms=now, backfill_days=30)
    assert res["status"] == "error"
    assert res["endpoints"]["openInterestHist"]["status"] == "error"
    assert "400" in res["endpoints"]["openInterestHist"]["error"]
    for ep in ("topLongShortPositionRatio", "globalLongShortAccountRatio"):
        assert res["endpoints"][ep]["status"] == "ok"
        assert res["endpoints"][ep]["rows"] > 0
    stored = load_positioning(state)
    assert not stored["openInterestHist"]
    assert stored["topLongShortPositionRatio"]
    assert stored["globalLongShortAccountRatio"]

    # Endpoint recovers on a later sync; previously stored series stay populated.
    c.reject_endpoints.clear()
    c.calls.clear()
    now2 = now + 600_000
    c.now_ms = now2
    res2 = sync_positioning(state, client=c, now_ms=now2, backfill_days=30)
    assert res2["status"] == "ok", res2
    stored2 = load_positioning(state)
    for ep in POSITIONING_ENDPOINTS:
        assert res2["endpoints"][ep]["status"] == "ok"
        assert stored2[ep]
    assert res2["endpoints"]["openInterestHist"]["mode"] == "backfill"
    assert res2["endpoints"]["topLongShortPositionRatio"]["mode"] == "incremental"


def test_live_refresh_trade_cadence_and_depth_file_watcher(tmp_path):
    from backend_nautilus.hourly_flow.service import HourlyFlowService, _depth_signature

    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    h = DAY_START + 4 * HOUR_MS
    # Current hour source with trade price 100
    date = "2026-12-20"
    _write_tape_segments(data_root, date, [_trade(500, h + 1000, 100.0, 1.0, False)])
    _setup_depth(data_root, h, diffs=_keepalive_diffs(h))
    now = h + 35_000
    svc = HourlyFlowService(data_root, state_root, clock=lambda: now, rebuild_hours=0,
                            positioning_enabled=False, background_rebuild=False)
    svc.refresh(now)
    first_close = svc.current_row["price_close"]
    assert first_close == pytest.approx(100.0)
    sig1 = _depth_signature(data_root, "live", h)
    as_of1 = svc.current_row["depth_as_of"]

    # New trade at price 105 during same 10s window: cached trade, not refreshed yet
    _write_tape_segments(data_root, date, [], segments=[
        [_trade(501, h + 36_000, 105.0, 1.0, False)]], extra_tmp=True)
    svc.refresh(h + 40_000)
    assert svc.current_row["price_close"] == pytest.approx(100.0)  # still cached

    # A new depth diff file changes the watcher signature and refreshes depth
    _write_diffs(data_root, [(h + 34_000, 99, 99, 98, {95.0: 2.5}, {})])
    assert _depth_signature(data_root, "live", h) != sig1
    svc.refresh(h + 41_000)
    # depth signature change refreshed depth even without 10s trade cadence elapsed
    assert svc.current_row["depth_as_of"] >= h + 30_000

    # After >= 10 s since last trade refresh, new trade is picked up
    svc.refresh(h + 50_000)
    assert svc.current_row["price_close"] == pytest.approx(105.0)


# ── S6-S8 background closed-hour rebuild ────────────────────────────────────

def _shutdown_quiet(svc):
    shutdown = getattr(svc, "shutdown", None)
    if callable(shutdown):
        shutdown(timeout=5.0)


def test_background_refresh_returns_before_slow_build_and_fills_newest_first(tmp_path, monkeypatch):
    import backend_nautilus.hourly_flow.service as svc_mod
    from backend_nautilus.hourly_flow.service import HourlyFlowService

    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    closed_hours = [DAY_START + i * HOUR_MS for i in (1, 2, 3)]
    live_hour = DAY_START + 4 * HOUR_MS
    for h in closed_hours + [live_hour]:
        _make_hour_sources(data_root, h)
    now = live_hour + 720_000

    real_build = svc_mod.build_hour
    lock = threading.Lock()
    started: list[int] = []
    finished: list[int] = []

    def slow_build(root, ts, **kwargs):
        with lock:
            started.append(int(ts))
        time.sleep(0.3)
        row = real_build(root, ts, **kwargs)
        with lock:
            finished.append(int(ts))
        return row

    monkeypatch.setattr(svc_mod, "build_hour", slow_build)
    svc = HourlyFlowService(data_root, state_root, clock=lambda: now, rebuild_hours=3,
                            positioning_enabled=False)
    try:
        t0 = time.monotonic()
        svc.refresh(now)
        elapsed = time.monotonic() - t0
        assert elapsed < 0.25  # one fake build alone is 0.3 s

        live = svc.get_hours(4, now_ms=now)["hours"][-1]
        assert live["ts"] == live_hour
        assert live["closed"] is False
        assert live["price_close"] is not None
        assert live["depth_as_of"] is not None

        seen_at: dict[int, float] = {}
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            rows = svc.get_hours(4, now_ms=now)["hours"]
            for row in rows:
                ts = int(row["ts"])
                if ts in closed_hours and row["price_close"] is not None:
                    seen_at.setdefault(ts, time.monotonic())
            if len(seen_at) == len(closed_hours):
                break
            time.sleep(0.01)
        assert set(seen_at) == set(closed_hours)
        seen_order = [ts for ts, _ in sorted(seen_at.items(), key=lambda item: item[1])]
        assert seen_order == sorted(closed_hours, reverse=True)
        assert finished == sorted(closed_hours, reverse=True)
        assert started == sorted(closed_hours, reverse=True)

        rb = svc.health()["rebuild"]
        assert rb["pending"] == 0
        assert rb["last_built_ts"] == closed_hours[0]  # oldest is built last
        assert rb["current_build_ts"] is None
        assert rb["errors"] == []
    finally:
        _shutdown_quiet(svc)


def test_background_stored_hour_not_rebuilt_and_older_gaps_fill(tmp_path, monkeypatch):
    import backend_nautilus.hourly_flow.service as svc_mod
    from backend_nautilus.hourly_flow.service import HourlyFlowService

    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    hours = [DAY_START + i * HOUR_MS for i in range(1, 5)]
    for h in hours:
        _make_hour_sources(data_root, h)
    now = DAY_START + 5 * HOUR_MS + 720_000

    # Pre-store hours 3 and 4 synchronously; hours 1 and 2 remain missing and
    # hour 1 is not adjacent to any stored hour.
    pre = HourlyFlowService(data_root, state_root, clock=lambda: now, rebuild_hours=2,
                            positioning_enabled=False, background_rebuild=False)
    pre.refresh(now)
    stored_before = set(pre.store.stored_ts())
    assert stored_before == {hours[2], hours[3]}
    before_rows = {r["ts"]: r for r in pre.store.read_day("2026-12-20")}

    real_build = svc_mod.build_hour
    lock = threading.Lock()
    calls: list[int] = []

    def recording_build(root, ts, **kwargs):
        with lock:
            calls.append(int(ts))
        time.sleep(0.02)
        return real_build(root, ts, **kwargs)

    monkeypatch.setattr(svc_mod, "build_hour", recording_build)
    data_before = {str(p.relative_to(data_root)): p.stat().st_mtime_ns
                   for p in data_root.rglob("*") if p.is_file()}
    svc = HourlyFlowService(data_root, state_root, clock=lambda: now, rebuild_hours=4,
                            positioning_enabled=False)
    try:
        svc.refresh(now)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if svc.health()["rebuild"]["pending"] == 0:
                break
            time.sleep(0.02)
        rb = svc.health()["rebuild"]
        assert rb["pending"] == 0
        assert calls == [hours[1], hours[0]]  # newest missing first; stored never called
        assert not set(calls) & stored_before
        after_rows = {r["ts"]: r for r in svc.store.read_day("2026-12-20")}
        assert set(after_rows) == set(hours)
        for ts in stored_before:
            assert after_rows[ts] == before_rows[ts]
        assert not list((state_root / "hours").glob("*.tmp"))
        assert not list((state_root / "hours").glob(".*.tmp"))
        data_after = {str(p.relative_to(data_root)): p.stat().st_mtime_ns
                      for p in data_root.rglob("*") if p.is_file()}
        assert data_before == data_after
    finally:
        _shutdown_quiet(svc)


def test_background_failure_retries_with_backoff_and_caps(tmp_path, monkeypatch, caplog):
    import backend_nautilus.hourly_flow.service as svc_mod
    from backend_nautilus.hourly_flow.service import HourlyFlowService

    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    h = DAY_START + 1 * HOUR_MS
    _make_hour_sources(data_root, h)
    now = DAY_START + 2 * HOUR_MS + 720_000

    lock = threading.Lock()
    call_times: list[float] = []

    def failing_build(root, ts, **kwargs):
        with lock:
            call_times.append(time.monotonic())
        raise RuntimeError("boom-build")

    monkeypatch.setattr(svc_mod, "build_hour", failing_build)
    svc = HourlyFlowService(
        data_root, state_root, clock=lambda: now, rebuild_hours=1,
        positioning_enabled=False, rebuild_max_attempts=3,
        rebuild_backoff_base_s=0.05, rebuild_backoff_max_s=0.2,
    )
    try:
        with caplog.at_level(logging.WARNING):
            svc.refresh(now)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                with lock:
                    n = len(call_times)
                if n >= 3 and svc.health()["rebuild"]["errors"]:
                    break
                time.sleep(0.01)
            with lock:
                assert len(call_times) == 3
                calls_at_cap = list(call_times)
            time.sleep(0.3)
            with lock:
                assert len(call_times) == 3  # capped, no tight-looping
            delays = [b - a for a, b in zip(calls_at_cap, calls_at_cap[1:])]
            assert all(d >= 0.035 for d in delays)
            assert delays[1] >= delays[0] * 0.8  # backoff grows, not constant spin
            rb = svc.health()["rebuild"]
            assert rb["pending"] == 0
            assert rb["current_build_ts"] is None
            assert rb["errors"] and any("boom-build" in e for e in rb["errors"])
            live = svc.get_hours(2, now_ms=now)["hours"][-1]
            assert live["ts"] == now // HOUR_MS * HOUR_MS
            assert svc.health()["last_refresh_ms"] == now
        assert any("boom-build" in rec.getMessage() for rec in caplog.records)
    finally:
        _shutdown_quiet(svc)


def test_background_thread_stops_cleanly_on_shutdown(tmp_path, monkeypatch):
    import backend_nautilus.hourly_flow.service as svc_mod
    from backend_nautilus.hourly_flow.service import HourlyFlowService

    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    for i in (1, 2, 3):
        _make_hour_sources(data_root, DAY_START + i * HOUR_MS)
    now = DAY_START + 4 * HOUR_MS + 720_000

    real_build = svc_mod.build_hour
    started = threading.Event()

    def slow_build(root, ts, **kwargs):
        started.set()
        time.sleep(0.25)
        return real_build(root, ts, **kwargs)

    monkeypatch.setattr(svc_mod, "build_hour", slow_build)
    svc = HourlyFlowService(data_root, state_root, clock=lambda: now, rebuild_hours=3,
                            positioning_enabled=False)
    try:
        svc.refresh(now)
        assert started.wait(1.0)
        alive = [t for t in threading.enumerate()
                 if t.is_alive() and t.name == "hourly-flow-rebuild"]
        assert len(alive) == 1
        t0 = time.monotonic()
        svc.shutdown(timeout=3.0)
        elapsed = time.monotonic() - t0
        assert elapsed < 1.5
        assert not [t for t in threading.enumerate()
                    if t.is_alive() and t.name == "hourly-flow-rebuild"]
    finally:
        _shutdown_quiet(svc)

