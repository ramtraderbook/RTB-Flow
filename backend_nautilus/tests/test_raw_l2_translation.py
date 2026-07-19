"""Translation gate: RawL2Snapshot from DataLoader.load_raw_l2() must reproduce
DepthL2Reconstructor.reconstruct_book_at(T) EXACTLY for sampled T.

Covers spec "RawL2Snapshot contract parity" (nautilus-raw-l2-feed domain):
the backtest rail's `RawL2Snapshot` must carry the same full per-price
bids/asks/gap as an independent `reconstruct_book_at(T)` call on a fresh
`DepthL2Reconstructor` over the same fixture — and a day with zero seed
checkpoints must emit `no_data=True` (never a silently fabricated empty
book indistinguishable from `gap=True`).

RED (Phase 1.3) before Phase 2's chunked per-day loader exists:
`DataLoader.load_raw_l2` does not exist yet -> AttributeError. Phase 2 makes
this GREEN by feeding `RawL2Snapshot` from `DepthL2Reconstructor` through
<=20min self-seeding sub-windows (design D2 Option A) without touching the
reconstructor itself (D3 — cross-import only, zero behavior change).
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

import pandas as pd

from backend.recorder.depth_l2_raw_recorder import CHECKPOINT_COLS, DIFF_COLS
from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor
from backend_nautilus.backtest.data_loader import DataLoader
from backend_nautilus.data.depth_data import RawL2Snapshot

# Fija en el rango real de L2 (raw L2 data existe desde 2026-07-09, ver spec
# Non-Goals) — aunque el fixture es sintético, mantiene la fecha honesta.
_BASE_MS = int(datetime(2026, 7, 9, tzinfo=timezone.utc).timestamp() * 1000)


# ── Fixture helpers (mismo schema que DepthL2RawRecorder — mold
# backend/tests/test_depth_l2_reconstructor.py) ──────────────────────────────

def _raw_dirs(base_data_dir: str, symbol: str = "btcusdt") -> tuple[str, str]:
    root = os.path.join(base_data_dir, symbol, "depth_l2_raw")
    diff_dir = os.path.join(root, "diff")
    ckpt_dir = os.path.join(root, "checkpoint")
    os.makedirs(diff_dir, exist_ok=True)
    os.makedirs(ckpt_dir, exist_ok=True)
    return diff_dir, ckpt_dir


def _date_str(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def _write_diffs(diff_dir: str, diffs: list[dict]) -> None:
    by_date: dict[str, list[dict]] = {}
    for d in diffs:
        row = {
            "timestamp": int(d["timestamp"]),
            "U": int(d["U"]),
            "u": int(d["u"]),
            "pu": int(d["pu"]),
            "bid_prices": [float(p) for p in d["bids"].keys()],
            "bid_qtys": [float(q) for q in d["bids"].values()],
            "ask_prices": [float(p) for p in d["asks"].keys()],
            "ask_qtys": [float(q) for q in d["asks"].values()],
        }
        by_date.setdefault(_date_str(row["timestamp"]), []).append(row)
    for date_str, rows in by_date.items():
        df = pd.DataFrame(rows, columns=DIFF_COLS)
        df.to_parquet(os.path.join(diff_dir, f"{date_str}.parquet"), compression="snappy", index=False)


def _write_checkpoints(ckpt_dir: str, checkpoints: list[dict]) -> None:
    by_date: dict[str, list[dict]] = {}
    for c in checkpoints:
        bid_items = sorted(c["bids"].items(), key=lambda x: x[0], reverse=True)
        ask_items = sorted(c["asks"].items(), key=lambda x: x[0])
        row = {
            "timestamp": int(c["timestamp"]),
            "bid_prices": [float(p) for p, _ in bid_items],
            "bid_qtys": [float(q) for _, q in bid_items],
            "ask_prices": [float(p) for p, _ in ask_items],
            "ask_qtys": [float(q) for _, q in ask_items],
            "last_u": int(c["last_u"]),
        }
        by_date.setdefault(_date_str(row["timestamp"]), []).append(row)
    for date_str, rows in by_date.items():
        df = pd.DataFrame(rows, columns=CHECKPOINT_COLS)
        df.to_parquet(os.path.join(ckpt_dir, f"{date_str}.parquet"), compression="snappy", index=False)


class TestRawL2TranslationGate:
    """Scenario: backtest rail emits the same schema, exact vs the oracle."""

    def test_snapshots_match_reconstruct_book_at_for_sampled_t(self, tmp_path):
        diff_dir, ckpt_dir = _raw_dirs(str(tmp_path))

        checkpoint_ts = _BASE_MS
        checkpoints = [{
            "timestamp": checkpoint_ts,
            "last_u": 100,
            "bids": {70200.0: 1.5, 70100.0: 2.0, 70000.0: 0.5},
            "asks": {70300.0: 1.1, 70400.0: 0.9},
        }]

        # 10 diffs, one per second, in-sequence (pu == prev.u) -> no gap.
        diffs = []
        u = 100
        for i in range(1, 11):
            u += 1
            diffs.append({
                "timestamp": checkpoint_ts + i * 1000,
                "U": u,
                "u": u,
                "pu": u - 1,
                "bids": {70200.0 - i: round(1.0 + i * 0.01, 4)},
                "asks": {70300.0 + i: round(0.5 + i * 0.01, 4)},
            })

        _write_checkpoints(ckpt_dir, checkpoints)
        _write_diffs(diff_dir, diffs)

        loader = DataLoader(data_dir=str(tmp_path))
        date_str = _date_str(checkpoint_ts)
        # sample_interval_ms=5000: aligns to the day's 20min sub-window grid
        # (day start is a multiple of 5000) and still spans the diffs above.
        snapshots = loader.load_raw_l2(
            date_str, date_str, symbol="btcusdt", sample_interval_ms=5_000,
        )

        assert snapshots, "loader must materialize RawL2Snapshot instances"
        assert all(isinstance(s, RawL2Snapshot) for s in snapshots)
        assert list(s.ts_init for s in snapshots) == sorted(s.ts_init for s in snapshots)

        # Verdad independiente: un reconstructor fresco, cargado sobre el
        # mismo rango en memoria, consultado punto a punto (no cadena de
        # sub-ventanas — el gate compara CONTRA la API pública, no contra
        # una re-implementación de la ventana del loader).
        oracle = DepthL2Reconstructor(data_dir=str(tmp_path), symbol="btcusdt")
        oracle.load(checkpoint_ts, checkpoint_ts + 15_000)

        by_ts = {s.ts_event // 1_000_000: s for s in snapshots}
        sample_ts_list = [checkpoint_ts + k * 5_000 for k in range(0, 3)]  # 0s, 5s, 10s

        for sample_ts in sample_ts_list:
            book = oracle.reconstruct_book_at(sample_ts)
            snap = by_ts[sample_ts]
            assert snap.bid_prices == list(book["bids"].keys())
            assert snap.bid_qtys == list(book["bids"].values())
            assert snap.ask_prices == list(book["asks"].keys())
            assert snap.ask_qtys == list(book["asks"].values())
            assert snap.gap == book["gap"]
            assert snap.no_data == (book["checkpoint_ts"] == -1)
            assert snap.no_data is False


class TestRawL2NoSeedCheckpoint:
    """Scenario: no seed checkpoint is distinguishable from a mid-stream gap."""

    def test_no_seed_checkpoint_yields_no_data_never_gap(self, tmp_path):
        # No diff/checkpoint files written at all for this day.
        _raw_dirs(str(tmp_path))
        loader = DataLoader(data_dir=str(tmp_path))
        date_str = _date_str(_BASE_MS)

        snapshots = loader.load_raw_l2(
            date_str, date_str, symbol="btcusdt", sample_interval_ms=600_000,
        )

        assert snapshots
        for snap in snapshots:
            assert snap.no_data is True
            assert snap.gap is False
            assert snap.bid_prices == []
            assert snap.bid_qtys == []
            assert snap.ask_prices == []
            assert snap.ask_qtys == []
