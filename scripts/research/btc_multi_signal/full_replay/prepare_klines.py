"""Build tiny per-day 1m-open lookup parquet files for each replay window.

The existing replay compares fills against the 1m open at decision + 5 minutes.
Only those rows are kept under full_replay/<version>/klines so the read-only
source kline directories are never modified.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd
import pyarrow.parquet as pq

from backend_nautilus.analysis.multi_signal.replay import (
    EXECUTION_DELAY_MS,
    PERIOD_MS,
    ms_date,
    utc_ms,
)

DATA_DIR = Path("D:/RTB-Flow/results/multi_signal")
OUT_ROOT = DATA_DIR / "full_replay"
RESEARCH_KLINE_DIR = Path("D:/RTB-Flow/results/research_data/btcusdt/klines_1m")
LOCAL_KLINE_DIR = Path("D:/RTB-Flow/data/btcusdt/klines_1m")


def _source_for_date(day: str) -> Path:
    # Local klines start 2025-11-01; earlier dates live in research_data (read-only).
    if day >= "2025-11-01":
        p = LOCAL_KLINE_DIR / f"{day}.parquet"
        if p.exists():
            return p
    p = RESEARCH_KLINE_DIR / f"{day}.parquet"
    if not p.exists():
        raise FileNotFoundError(f"no kline source for {day}")
    return p


def prepare(version: str, start: str, end: str) -> dict:
    decisions_ms = list(range(utc_ms(start), utc_ms(end), PERIOD_MS))
    ex = [d + EXECUTION_DELAY_MS for d in decisions_ms]
    ex.append(utc_ms(end) + EXECUTION_DELAY_MS)
    needed: dict[str, set[int]] = {}
    for ts in ex:
        needed.setdefault(ms_date(ts), set()).add(int(ts))
    out_dir = OUT_ROOT / version / "klines"
    out_dir.mkdir(parents=True, exist_ok=True)
    rows_written = 0
    for day, wanted in sorted(needed.items()):
        source = _source_for_date(day)
        table = pq.read_table(source, columns=["open_time", "open"])
        df = table.to_pandas()
        sub = df[df["open_time"].astype("int64").isin(wanted)].copy()
        found = set(int(x) for x in sub["open_time"].tolist())
        missing = sorted(wanted - found)
        if missing:
            raise ValueError(f"{version} missing 1m opens on {day}: {missing[:3]}")
        sub = sub.sort_values("open_time").reset_index(drop=True)
        sub["open_time"] = sub["open_time"].astype("int64")
        sub["open"] = sub["open"].astype("float64")
        target = out_dir / f"{day}.parquet"
        tmp = target.with_name(target.name + ".tmp")
        sub.to_parquet(tmp, index=False)
        tmp.replace(target)
        rows_written += len(sub)
    info = {
        "version": version,
        "start": start,
        "end": end,
        "days": len(needed),
        "execution_times": len(ex),
        "rows_written": rows_written,
        "klines_dir": str(out_dir.resolve()),
    }
    (OUT_ROOT / version / "klines_manifest.json").write_text(
        json.dumps(info, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return info


def main() -> int:
    out = {
        "P1": prepare("P1", "2021-01-01", "2024-01-01"),
        "P2": prepare("P2", "2024-01-01", "2026-12-15"),
    }
    print(json.dumps(out, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
