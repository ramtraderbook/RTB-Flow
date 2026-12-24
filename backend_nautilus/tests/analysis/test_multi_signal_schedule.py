"""Tests for the frozen btc_multi_signal schedule export (T1)."""
from __future__ import annotations

import contextlib
import io
import json
import runpy
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend_nautilus.analysis.multi_signal.schedule import (
    ScheduleIntegrityError,
    ScheduleRow,
    build_manifest,
    compute_frozen_schedule,
    load_schedule_csv,
    load_verified_schedule,
    verify_schedule_manifest,
    write_schedule_csv,
)

REPO = Path(__file__).resolve().parents[3]
REF_DIR = REPO / "scripts" / "research" / "btc_multi_signal" / "reference"
REAL_DIR = Path("D:/RTB-Flow/results/multi_signal")


def _synthetic_inputs(n_hours: int = 35500):
    rng = np.random.default_rng(12345)
    t = pd.date_range("2023-01-01 01:00", periods=n_hours, freq="h")
    cols: dict[str, np.ndarray] = {}
    for kind in ("base", "base_dom"):
        for h in (8, 24, 72):
            common = rng.normal(0.0, 1.0, size=n_hours)
            cols[f"{kind}|{h}|ridge"] = common + rng.normal(0.0, 0.2, size=n_hours)
            for seed in range(5):
                cols[f"{kind}|{h}|gbm{seed}"] = (
                    common * 0.8 + rng.normal(0.0, 0.25, size=n_hours)
                )
    pred = pd.DataFrame(cols, index=t)
    pc = 20000.0 * np.exp(np.cumsum(rng.normal(0.0, 0.002, size=n_hours)))
    return pred, pc


def _reference_v4avg_in_dir(workdir: Path, pred: pd.DataFrame, pc: np.ndarray):
    """Run the audited reference v4avg.py in workdir and return (q, idx, t)."""
    n = len(pred)
    o5 = np.linspace(100.0, 150.0, n + 5)
    F = np.zeros(n + 5)
    np.savez(workdir / "hourly.npz", pc=pc, o5=o5, F=F)
    pred.to_parquet(workdir / "pred_v3.parquet")
    for name in ("evalu.py", "v3eval.py", "v4avg.py"):
        shutil.copyfile(REF_DIR / name, workdir / name)
    old = Path.cwd()
    try:
        import os

        os.chdir(workdir)
        with contextlib.redirect_stdout(io.StringIO()):
            ns = runpy.run_path(str(workdir / "v4avg.py"), run_name="__main__")
    finally:
        os.chdir(old)
    return ns["q"], ns["idx"], ns["t"]


def _path_from_rows(rows: list[ScheduleRow], decision_ms: list[int]) -> np.ndarray:
    by_time = {r.decision_time_ms: r.target for r in rows}
    current = 0.0
    out = []
    for ts in decision_ms:
        current = by_time.get(ts, current)
        out.append(current)
    return np.asarray(out, dtype=float)


def _ms(ts: pd.Timestamp) -> int:
    return int(pd.Timestamp(ts).value // 1_000_000)


def test_synthetic_schedule_matches_reference_v4avg(tmp_path):
    pred, pc = _synthetic_inputs()
    rows = compute_frozen_schedule(pred, pc)

    q_ref, idx_ref, t_ref = _reference_v4avg_in_dir(tmp_path, pred, pc)
    assert np.any(np.asarray(q_ref) != 0.0)
    decision_ms = [_ms(t_ref[i]) for i in idx_ref]
    ours = _path_from_rows(rows, decision_ms)
    assert len(ours) == len(q_ref)
    assert np.array_equal(ours, np.asarray(q_ref, dtype=float))


def test_real_schedule_matches_reference_v4avg():
    pred_path = REAL_DIR / "pred_v3.parquet"
    hourly_path = REAL_DIR / "hourly.npz"
    if not pred_path.exists() or not hourly_path.exists():
        pytest.skip("real research inputs not present")
    pred = pd.read_parquet(pred_path)
    pc = np.load(hourly_path)["pc"]
    rows = compute_frozen_schedule(pred, pc)

    old = Path.cwd()
    try:
        import os

        os.chdir(REAL_DIR)
        with contextlib.redirect_stdout(io.StringIO()):
            ns = runpy.run_path(str(REAL_DIR / "v4avg.py"), run_name="__main__")
    finally:
        os.chdir(old)
    q_ref, idx_ref, t_ref = ns["q"], ns["idx"], ns["t"]
    decision_ms = [_ms(t_ref[i]) for i in idx_ref]
    ours = _path_from_rows(rows, decision_ms)
    assert np.array_equal(ours, np.asarray(q_ref, dtype=float))


def test_schedule_rows_only_changes_and_bounds():
    pred, pc = _synthetic_inputs(35500)
    rows = compute_frozen_schedule(pred, pc)
    assert rows
    prev = 0.0
    for row in rows:
        assert row.execution_time_ms == row.decision_time_ms + 5 * 60 * 1000
        assert -1.0 <= row.target <= 1.0
        assert row.target != prev
        prev = row.target
    assert all(rows[i].decision_time_ms < rows[i + 1].decision_time_ms for i in range(len(rows) - 1))


def test_schedule_is_causal_under_future_mutation():
    pred, pc = _synthetic_inputs(35500)
    rows = compute_frozen_schedule(pred, pc)
    cutoff = pd.Timestamp("2025-06-01 00:00")
    cutoff_ms = _ms(cutoff)

    pred2 = pred.copy()
    future = pred2.index > cutoff
    pred2.loc[future] = pred2.loc[future] * -3.0 + 7.0
    pc2 = pc.copy()
    hour_positions = np.flatnonzero(pred.index > cutoff)
    pc2[hour_positions] = pc2[hour_positions] * 1.5 + 100.0
    rows2 = compute_frozen_schedule(pred2, pc2)

    before1 = [(r.decision_time_ms, r.target) for r in rows if r.decision_time_ms <= cutoff_ms]
    before2 = [(r.decision_time_ms, r.target) for r in rows2 if r.decision_time_ms <= cutoff_ms]
    assert before1 == before2


def test_schedule_csv_manifest_deterministic_and_tamper_refused(tmp_path):
    pred, pc = _synthetic_inputs(35500)
    rows = compute_frozen_schedule(pred, pc)
    assert rows

    pred_path = tmp_path / "pred_v3.parquet"
    hourly_path = tmp_path / "hourly.npz"
    spec_path = tmp_path / "FROZEN_SPEC.md"
    table_path = tmp_path / "schedule.csv"
    manifest_path = tmp_path / "schedule_manifest.json"
    pred_path.write_bytes(b"pred-bytes")
    hourly_path.write_bytes(b"hourly-bytes")
    spec_path.write_bytes((REF_DIR / "FROZEN_SPEC.md").read_bytes())

    write_schedule_csv(rows, table_path)
    first = table_path.read_bytes()
    write_schedule_csv(rows, table_path)
    assert table_path.read_bytes() == first
    assert load_schedule_csv(table_path) == rows

    manifest = build_manifest(
        pred_path=pred_path,
        hourly_path=hourly_path,
        spec_path=spec_path,
        table_path=table_path,
        rows=rows,
    )
    m1 = json.dumps(manifest, sort_keys=True, indent=2)
    manifest2 = build_manifest(
        pred_path=pred_path,
        hourly_path=hourly_path,
        spec_path=spec_path,
        table_path=table_path,
        rows=rows,
    )
    assert json.dumps(manifest2, sort_keys=True, indent=2) == m1
    manifest_path.write_text(m1, encoding="utf-8")

    verify_schedule_manifest(manifest_path)
    assert load_verified_schedule(manifest_path) == rows

    # Tampered schedule table must be refused.
    table_path.write_text(table_path.read_text(encoding="utf-8") + "2026-01-01T00:00:00Z,2026-01-01T00:05:00Z,0.5\n", encoding="utf-8")
    with pytest.raises(ScheduleIntegrityError):
        load_verified_schedule(manifest_path)
    with pytest.raises(ScheduleIntegrityError):
        verify_schedule_manifest(manifest_path)

    # Restore table, then tamper an input file: also refused.
    write_schedule_csv(rows, table_path)
    pred_path.write_bytes(b"tampered")
    with pytest.raises(ScheduleIntegrityError):
        verify_schedule_manifest(manifest_path)
