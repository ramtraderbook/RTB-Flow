"""Verify P1/P2 manifests and prove each schedule path equals the research position."""
from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd

from backend_nautilus.analysis.multi_signal.schedule import (
    load_verified_schedule,
    verify_schedule_manifest,
)
from scripts.research.btc_multi_signal.full_replay import schedule_p1 as sp1

STRESS_DIR = PROJECT_ROOT / "scripts" / "research" / "btc_multi_signal" / "stress"
if str(STRESS_DIR) not in sys.path:
    sys.path.insert(0, str(STRESS_DIR))
import pipeline as pl  # noqa: E402
import evaluate as ev  # noqa: E402

DATA_DIR = Path("D:/RTB-Flow/results/multi_signal")
OUT_ROOT = DATA_DIR / "full_replay"


def _decision_ms(t: pd.DatetimeIndex, idx: np.ndarray) -> list[int]:
    return [int(pd.Timestamp(t[i]).value // 1_000_000) for i in idx]


def verify_version(version: str) -> dict:
    out = OUT_ROOT / version
    manifest_path = out / "schedule_manifest.json"
    manifest = verify_schedule_manifest(manifest_path)
    rows = load_verified_schedule(manifest_path)
    hourly = np.load(DATA_DIR / "hourly.npz")
    z = {k: hourly[k] for k in hourly.files}
    if version == "P1":
        pred = pd.read_parquet(DATA_DIR / "pred_real.parquet")
        start, end = "2021-01-01", "2024-01-01"
        signal = pl.signal_real(pred)
        model = "P1_no_DOM_pred_real_all"
    elif version == "P2":
        pred = pd.read_parquet(DATA_DIR / "pred_v3.parquet")
        start, end = "2024-01-01", "2026-12-15"
        signal = pl.signal_v3(pred, "base_dom")
        model = "P2_v1_DOM_base_dom"
    else:
        raise ValueError(version)
    t = pred.index
    idx, i1 = pl.decision_indices(t, start, end)
    pc = pl.percentile_at_decisions(signal, t, idx)
    av = pl.vol_scale(z)[idx]
    q_ref = ev.twelve_rule_position(pc, av)
    report = sp1.schedule_equality_report(rows, _decision_ms(t, idx), q_ref)
    payload = {
        "version": version,
        "model": model,
        "window": {"start": start, "end_exclusive": end},
        "manifest_verified": True,
        "manifest_schema": manifest.get("schema"),
        "manifest_table_sha256": manifest["table"]["sha256"],
        "schedule_rows": len(rows),
        "research_decision_rows": int(len(q_ref)),
        "research_nonzero_decisions": int(np.count_nonzero(q_ref)),
        **report,
    }
    (out / "schedule_equality.json").write_text(
        json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return payload


def main() -> int:
    results = {v: verify_version(v) for v in ("P1", "P2")}
    print(json.dumps(results, sort_keys=True, indent=2))
    return 0 if all(r["equal"] for r in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
