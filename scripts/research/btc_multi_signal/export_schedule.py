#!/usr/bin/env python
"""Export the frozen btc_multi_signal v4avg target schedule (T1).

Runs in the research venv (or any env with numpy/pandas/pyarrow). Produces
schedule.csv and schedule_manifest.json deterministically from pred_v3.parquet
and hourly.npz. The production venv does not need sklearn/lightgbm.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd

from backend_nautilus.analysis.multi_signal.schedule import (
    DEFAULT_END,
    DEFAULT_START,
    build_manifest,
    compute_frozen_schedule,
    write_manifest,
    write_schedule_csv,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export frozen btc_multi_signal schedule")
    data_dir = Path("D:/RTB-Flow/results/multi_signal")
    parser.add_argument("--data-dir", type=Path, default=data_dir)
    parser.add_argument("--pred", type=Path, default=None)
    parser.add_argument("--hourly", type=Path, default=None)
    parser.add_argument(
        "--spec",
        type=Path,
        default=PROJECT_ROOT / "scripts/research/btc_multi_signal/reference/FROZEN_SPEC.md",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=data_dir / "nautilus_replay_v1",
    )
    args = parser.parse_args(argv)

    pred_path = args.pred or (args.data_dir / "pred_v3.parquet")
    hourly_path = args.hourly or (args.data_dir / "hourly.npz")
    for path in (pred_path, hourly_path, args.spec):
        if not path.exists():
            print(f"Error: missing input {path}", file=sys.stderr)
            return 2

    pred = pd.read_parquet(pred_path)
    hourly = np.load(hourly_path)
    rows = compute_frozen_schedule(
        pred, hourly["pc"], start=DEFAULT_START, end=DEFAULT_END
    )

    args.out.mkdir(parents=True, exist_ok=True)
    table_path = args.out / "schedule.csv"
    manifest_path = args.out / "schedule_manifest.json"
    write_schedule_csv(rows, table_path)
    manifest = build_manifest(
        pred_path=pred_path,
        hourly_path=hourly_path,
        spec_path=args.spec,
        table_path=table_path,
        rows=rows,
    )
    write_manifest(manifest, manifest_path)
    print(
        json.dumps(
            {
                "rows": len(rows),
                "table": str(table_path),
                "manifest": str(manifest_path),
                "table_sha256": manifest["table"]["sha256"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
