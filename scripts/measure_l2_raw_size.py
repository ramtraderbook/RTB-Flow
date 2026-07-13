"""measure_l2_raw_size.py — Design-phase measurement spike for raw-l2-depth-recorder.

Standalone, manual-run probe. Taps the SAME point the future recorder will tap
(REST snapshot init + @depth@100ms diff apply via DOMProcessor), captures for a
bounded duration, and REPORTS the numbers that finalize retention / cadence /
level-cap / format — WITHOUT committing to the full recorder or writing to the
production data dir.

It does NOT touch backend/main.py's hot path, does NOT acquire any writer lock,
and writes only ephemeral sample files under --out (default: system temp).

Run (needs pyarrow; use the nautilus venv which already has it):
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        scripts/measure_l2_raw_size.py --minutes 30 --checkpoint-secs 1 --cap 0

Read off the printed report:
  - bytes/day extrapolation for the DIFF file and the CHECKPOINT file, per format
  - level-count distribution per checkpoint (p50/p95/p99/max) -> sets --cap
  - per-diff-message width distribution (levels changed) -> sizing the diff file
Then set the recorder config defaults (retention_days, checkpoint cadence, cap,
format) from these real numbers. See openspec/changes/raw-l2-depth-recorder/design.md.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

# Ensure repo root on path so we reuse the real parsers / book engine.
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pandas as pd  # noqa: E402
import websockets  # noqa: E402

from backend.binance.rest_client import RestClient  # noqa: E402
from backend.binance.stream_parser import parse_depth  # noqa: E402
from backend.engine.dom import DOMProcessor  # noqa: E402

WS_URL = "wss://fstream.binance.com/ws/btcusdt@depth@100ms"


def _pct(values: list[int], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(q * len(s)))
    return float(s[idx])


def _nested_bytes(rows: list[dict], cols: list[str]) -> int:
    """Serialize rows as nested list-columns parquet and return byte size."""
    if not rows:
        return 0
    fd, tmp = tempfile.mkstemp(suffix=".parquet")
    os.close(fd)
    try:
        pd.DataFrame(rows, columns=cols).to_parquet(tmp, compression="snappy", index=False)
        return os.path.getsize(tmp)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


async def run(minutes: float, checkpoint_secs: float, cap: int, out: str) -> None:
    os.makedirs(out, exist_ok=True)
    dom = DOMProcessor()

    # 1) REST snapshot init (mirrors backend/main.py book init).
    rest = RestClient()
    snap = await rest.get_depth(symbol="BTCUSDT", limit=1000)
    dom.initialize_book(snap["bids"], snap["asks"])
    print(f"[init] book seeded: {len(snap['bids'])} bids / {len(snap['asks'])} asks")

    diff_rows: list[dict] = []       # one row per applied diff message
    ckpt_rows: list[dict] = []       # one row per checkpoint (nested list-columns)
    diff_widths: list[int] = []      # levels changed per diff
    ckpt_levels: list[int] = []      # total book levels per checkpoint
    deadline = time.monotonic() + minutes * 60.0
    last_ckpt = 0.0
    applied = gaps = 0

    async with websockets.connect(WS_URL, max_size=2**24) as ws:
        print(f"[ws] connected, capturing for {minutes} min...")
        while time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
            except asyncio.TimeoutError:
                continue
            depth = parse_depth(json.loads(raw))
            ok = dom.apply_depth_update(depth)
            if not ok:
                gaps += 1
                # Re-seed on gap so measurement continues (recorder handles via resync).
                snap = await rest.get_depth(symbol="BTCUSDT", limit=1000)
                dom.initialize_book(snap["bids"], snap["asks"])
                continue
            applied += 1
            width = len(depth["bids"]) + len(depth["asks"])
            diff_widths.append(width)
            diff_rows.append({
                "timestamp": depth["timestamp"],
                "U": depth["first_update_id"],
                "u": depth["final_update_id"],
                "pu": depth["prev_final_update_id"],
                "bid_prices": [p for p, _ in depth["bids"]],
                "bid_qtys":   [q for _, q in depth["bids"]],
                "ask_prices": [p for p, _ in depth["asks"]],
                "ask_qtys":   [q for _, q in depth["asks"]],
            })

            now = time.monotonic()
            if now - last_ckpt >= checkpoint_secs:
                last_ckpt = now
                book = dom.get_book_snapshot()
                bids = sorted(book["bids"], key=lambda x: x[0], reverse=True)
                asks = sorted(book["asks"], key=lambda x: x[0])
                if cap > 0:
                    bids, asks = bids[:cap], asks[:cap]
                ckpt_levels.append(len(bids) + len(asks))
                ckpt_rows.append({
                    "timestamp": book["timestamp"],
                    "bid_prices": [p for p, _ in bids],
                    "bid_qtys":   [q for _, q in bids],
                    "ask_prices": [p for p, _ in asks],
                    "ask_qtys":   [q for _, q in asks],
                })

    await rest.close()

    # ── Report ────────────────────────────────────────────────────────────
    dur_s = minutes * 60.0
    diff_cols = ["timestamp", "U", "u", "pu", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys"]
    ckpt_cols = ["timestamp", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys"]
    diff_bytes = _nested_bytes(diff_rows, diff_cols)
    ckpt_bytes = _nested_bytes(ckpt_rows, ckpt_cols)
    scale = 86400.0 / dur_s

    def gb(b: float) -> float:
        return round(b * scale / 1024 / 1024 / 1024, 3)

    print("\n================ MEASUREMENT REPORT ================")
    print(f"duration_min={minutes}  applied_diffs={applied}  gaps/resyncs={gaps}")
    print(f"checkpoints={len(ckpt_rows)}  checkpoint_secs={checkpoint_secs}  cap={cap or 'uncapped'}")
    print("\n-- diff-message width (levels changed) --")
    print(f"  p50={_pct(diff_widths,0.50)} p95={_pct(diff_widths,0.95)} "
          f"p99={_pct(diff_widths,0.99)} max={max(diff_widths or [0])} "
          f"mean={round(statistics.fmean(diff_widths),1) if diff_widths else 0}")
    print("\n-- checkpoint book size (levels/snapshot, both sides) --")
    print(f"  p50={_pct(ckpt_levels,0.50)} p95={_pct(ckpt_levels,0.95)} "
          f"p99={_pct(ckpt_levels,0.99)} max={max(ckpt_levels or [0])}")
    print("\n-- storage extrapolation (snappy parquet, nested list-columns) --")
    print(f"  DIFF file:       {gb(diff_bytes)} GB/day")
    print(f"  CHECKPOINT file: {gb(ckpt_bytes)} GB/day")
    print(f"  COMBINED:        {gb(diff_bytes + ckpt_bytes)} GB/day")
    print("\nSet recorder config from these numbers:")
    print("  - retention_days   = disk_budget_GB / COMBINED_GB_per_day")
    print("  - checkpoint cadence: raise --checkpoint-secs to shrink CHECKPOINT file")
    print("  - level cap: set to checkpoint p99 (or the depth spoofing/layering need)")
    print("===================================================")


def main() -> None:
    ap = argparse.ArgumentParser(description="Measure raw L2 storage cost (design spike).")
    ap.add_argument("--minutes", type=float, default=30.0, help="capture duration")
    ap.add_argument("--checkpoint-secs", type=float, default=1.0, help="checkpoint cadence")
    ap.add_argument("--cap", type=int, default=0, help="levels/side cap for checkpoints (0=uncapped)")
    ap.add_argument("--out", type=str, default=os.path.join(tempfile.gettempdir(), "l2_spike"),
                    help="ephemeral output dir")
    args = ap.parse_args()
    asyncio.run(run(args.minutes, args.checkpoint_secs, args.cap, args.out))


if __name__ == "__main__":
    main()
