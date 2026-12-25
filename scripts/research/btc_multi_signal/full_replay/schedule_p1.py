"""P1 (no-DOM, pred_real.parquet all_* columns) frozen schedule exporter.

Reproduces scripts/research/btc_multi_signal/stress/pipeline.py ``signal_real``
plus the frozen 12-rule average, with the same decision grid, causal percentile,
30-day volatility sizing and 5-minute execution delay as the P2 exporter.
"""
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
    EXECUTION_DELAY_MINUTES,
    MANIFEST_SCHEMA,
    ScheduleRow,
    _iso_to_ms,
    _ms_to_iso,
    _naive_utc_index,
    build_manifest,
    load_verified_schedule,
    sha256_file,
    write_manifest,
    write_schedule_csv,
)

P1_START = "2021-01-01"
P1_END = "2024-01-01"
P1_INPUT_LABEL = "pred_real.parquet"


def _norm(series: pd.Series) -> pd.Series:
    return series / series.rolling(1440, min_periods=168).std()


def signal_real_frame(pred: pd.DataFrame) -> np.ndarray:
    """Frozen research ``pipeline.signal_real`` (all_* columns, 6 terms)."""
    out: list[np.ndarray] = []
    for h in (8, 24, 72):
        for suffix in ("ridge", "gbm"):
            col = f"all_{h}_{suffix}"
            if col not in pred.columns:
                raise ValueError(f"missing prediction column {col}")
            out.append(_norm(pred[col].astype(float)).to_numpy(dtype=float))
    return np.mean(out, axis=0)


def volatility_scale(hourly_pc: np.ndarray) -> np.ndarray:
    """Frozen 30-day annualized volatility av used for min(1, 0.2/av) sizing."""
    r1 = pd.Series(np.log(np.asarray(hourly_pc, dtype=float))).diff()
    return (r1.rolling(720).std() * np.sqrt(8760.0)).to_numpy(dtype=float)


def decision_indices(
    t: pd.DatetimeIndex, start: str = P1_START, end: str = P1_END
) -> np.ndarray:
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    if not bool((t >= end_ts).any()):
        raise ValueError(f"prediction index does not reach end {end}")
    i0 = int(np.argmax(t >= start_ts))
    i1 = int(np.argmax(t >= end_ts))
    idx = np.arange(i0, i1)
    return idx[np.asarray(t[idx].hour) % 4 == 0]


def causal_percentile_at_decisions(
    signal_full: np.ndarray,
    t: pd.DatetimeIndex,
    idx: np.ndarray,
    *,
    window: int = 1080,
    min_obs: int = 180,
) -> np.ndarray:
    """Frozen percentile: previous ``window`` 4h decisions, strict <, reindexed on idx."""
    n = len(t)
    k4 = np.arange(n)[np.asarray(t.hour) % 4 == 0]
    v = np.asarray(signal_full, dtype=float)[k4]
    pc_full = np.full(len(v), np.nan)
    for i in range(len(v)):
        w = v[max(0, i - window):i]
        w = w[np.isfinite(w)]
        if len(w) >= min_obs and np.isfinite(v[i]):
            pc_full[i] = (w < v[i]).mean()
    return pd.Series(pc_full, index=k4).reindex(idx).to_numpy(dtype=float)


def twelve_rule_position(
    pc: np.ndarray,
    av: np.ndarray,
    *,
    entries: tuple[float, ...] = (0.8, 0.85, 0.9, 0.95),
    exits: tuple[float, ...] = (0.4, 0.5, 0.6),
) -> np.ndarray:
    """Frozen mean of the 12 fixed threshold rules (same loop as stress/evaluate)."""
    rules: list[np.ndarray] = []
    for entry in entries:
        for exit_ in exits:
            q = np.zeros(len(pc))
            c = 0.0
            for i, u in enumerate(np.asarray(pc, dtype=float)):
                if np.isfinite(u):
                    a = min(1.0, 0.2 / av[i])
                    if u >= entry and c <= 0:
                        c = a
                    elif u <= 1.0 - entry and c >= 0:
                        c = -a
                    elif (c > 0 and u < exit_) or (c < 0 and u > 1.0 - exit_):
                        c = 0.0
                q[i] = c
            rules.append(q)
    return np.mean(rules, axis=0)


def compute_real_position(
    pred: pd.DataFrame,
    hourly_pc: np.ndarray,
    *,
    start: str = P1_START,
    end: str = P1_END,
) -> tuple[np.ndarray, pd.DatetimeIndex, np.ndarray]:
    """Return (position, timestamps, decision_indices) for P1 research path."""
    t = _naive_utc_index(pred.index)
    if t.has_duplicates:
        raise ValueError("pred index has duplicate timestamps")
    n = len(t)
    if len(hourly_pc) != n:
        raise ValueError(
            f"hourly_pc length {len(hourly_pc)} does not match prediction rows {n}"
        )
    signal = signal_real_frame(pred)
    idx = decision_indices(t, start, end)
    pc = causal_percentile_at_decisions(signal, t, idx)
    av = volatility_scale(hourly_pc)[idx]
    position = twelve_rule_position(pc, av)
    return position, t, idx


def compute_real_schedule(
    pred: pd.DataFrame,
    hourly_pc: np.ndarray,
    *,
    start: str = P1_START,
    end: str = P1_END,
) -> list[ScheduleRow]:
    """Return only target-change rows for the P1 all_* research position."""
    position, t, idx = compute_real_position(pred, hourly_pc, start=start, end=end)
    rows: list[ScheduleRow] = []
    prev = 0.0
    delay_ms = EXECUTION_DELAY_MINUTES * 60 * 1000
    for i, target in enumerate(position):
        target = float(target)
        if target != prev:
            decision_ms = int(pd.Timestamp(t[idx[i]]).value // 1_000_000)
            rows.append(
                ScheduleRow(
                    decision_time_ms=decision_ms,
                    execution_time_ms=decision_ms + delay_ms,
                    target=target,
                )
            )
            prev = target
    return rows


def schedule_equality_report(
    rows: list[ScheduleRow],
    decision_times_ms: list[int],
    research_position: np.ndarray,
) -> dict:
    """Compare the target path reconstructed from schedule rows to research q."""
    q_ref = np.asarray(research_position, dtype=float)
    by_time = {int(r.decision_time_ms): float(r.target) for r in rows}
    current = 0.0
    ours = np.empty(len(decision_times_ms), dtype=float)
    for i, ts in enumerate(decision_times_ms):
        current = by_time.get(int(ts), current)
        ours[i] = current
    if len(ours) != len(q_ref):
        raise ValueError(
            f"schedule decisions {len(ours)} != research decisions {len(q_ref)}"
        )
    diff = np.abs(ours - q_ref)
    differences = int(np.count_nonzero(diff > 0.0))
    max_diff = float(diff.max()) if len(diff) else 0.0
    return {
        "decisions": int(len(q_ref)),
        "differences": differences,
        "max_abs_difference": max_diff,
        "equal": bool(differences == 0 and max_diff == 0.0),
    }


def build_p1_manifest(
    *,
    pred_path: str | Path,
    hourly_path: str | Path,
    spec_path: str | Path,
    table_path: str | Path,
    rows: list[ScheduleRow],
    start: str = P1_START,
    end: str = P1_END,
) -> dict:
    """Same schema/hash protection as the P2 manifest, labelled for pred_real/all_*."""
    table_path = Path(table_path)
    inputs = {}
    for label, path in (
        (P1_INPUT_LABEL, pred_path),
        ("hourly.npz", hourly_path),
        ("FROZEN_SPEC.md", spec_path),
    ):
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(str(p))
        inputs[label] = {"path": str(p.resolve()), "sha256": sha256_file(p)}
    return {
        "schema": MANIFEST_SCHEMA,
        "model": "P1_no_DOM_pred_real_all",
        "inputs": inputs,
        "table": {
            "path": str(table_path.resolve()),
            "sha256": sha256_file(table_path),
            "rows": len(rows),
            "first_decision_utc": _ms_to_iso(rows[0].decision_time_ms) if rows else None,
            "last_execution_utc": _ms_to_iso(rows[-1].execution_time_ms) if rows else None,
        },
        "constants": {
            "start": start,
            "end": end,
            "execution_delay_minutes": EXECUTION_DELAY_MINUTES,
            "target_bounds": [-1.0, 1.0],
            "only_target_changes": True,
        },
    }


def export_p1_schedule(
    *,
    pred_path: Path,
    hourly_path: Path,
    spec_path: Path,
    out_dir: Path,
    start: str = P1_START,
    end: str = P1_END,
) -> dict:
    pred = pd.read_parquet(pred_path)
    hourly = np.load(hourly_path)
    rows = compute_real_schedule(pred, hourly["pc"], start=start, end=end)
    out_dir.mkdir(parents=True, exist_ok=True)
    table_path = out_dir / "schedule.csv"
    manifest_path = out_dir / "schedule_manifest.json"
    write_schedule_csv(rows, table_path)
    manifest = build_p1_manifest(
        pred_path=pred_path,
        hourly_path=hourly_path,
        spec_path=spec_path,
        table_path=table_path,
        rows=rows,
        start=start,
        end=end,
    )
    write_manifest(manifest, manifest_path)
    return {
        "rows": len(rows),
        "table": str(table_path),
        "manifest": str(manifest_path),
        "table_sha256": manifest["table"]["sha256"],
    }


def _main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Export P1 no-DOM frozen schedule")
    data_dir = Path("D:/RTB-Flow/results/multi_signal")
    parser.add_argument("--pred", type=Path, default=data_dir / "pred_real.parquet")
    parser.add_argument("--hourly", type=Path, default=data_dir / "hourly.npz")
    parser.add_argument(
        "--spec",
        type=Path,
        default=PROJECT_ROOT / "scripts/research/btc_multi_signal/reference/FROZEN_SPEC.md",
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--start", default=P1_START)
    parser.add_argument("--end", default=P1_END)
    args = parser.parse_args(argv)
    for p in (args.pred, args.hourly, args.spec):
        if not p.exists():
            print(f"Error: missing input {p}", file=sys.stderr)
            return 2
    result = export_p1_schedule(
        pred_path=args.pred,
        hourly_path=args.hourly,
        spec_path=args.spec,
        out_dir=args.out,
        start=args.start,
        end=args.end,
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
