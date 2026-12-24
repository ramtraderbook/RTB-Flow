"""Frozen v4avg schedule computation and manifest/hash IO (T1).

The formulas below reproduce scripts/research/btc_multi_signal/reference/v4avg.py
exactly; the reference files stay byte-identical and are not modified here.
"""
from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd


DEFAULT_START = "2024-01-01"
DEFAULT_END = "2026-12-15"
EXECUTION_DELAY_MINUTES = 5
MANIFEST_SCHEMA = "btc_multi_signal_schedule_manifest_v1"


class ScheduleIntegrityError(RuntimeError):
    """Raised when the schedule table or its manifest/input hashes do not match."""


@dataclass(frozen=True)
class ScheduleRow:
    decision_time_ms: int
    execution_time_ms: int
    target: float


def _naive_utc_index(index) -> pd.DatetimeIndex:
    idx = pd.DatetimeIndex(index)
    if idx.tz is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    return idx


def _ms_to_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _iso_to_ms(value: str) -> int:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    ms = dt.timestamp() * 1000.0
    rounded = int(round(ms))
    if abs(ms - rounded) > 1e-6:
        raise ValueError(f"timestamp is not millisecond aligned: {value!r}")
    return rounded


def _norm(series: pd.Series) -> pd.Series:
    return series / series.rolling(1440, min_periods=168).std()


def _rule_position(pc: np.ndarray, av: np.ndarray, entry: float, exit_: float) -> np.ndarray:
    q = np.zeros(len(pc))
    c = 0.0
    for i, u in enumerate(pc):
        if np.isfinite(u):
            a = min(1.0, 0.2 / av[i])
            if u >= entry and c <= 0:
                c = a
            elif u <= 1.0 - entry and c >= 0:
                c = -a
            elif (c > 0 and u < exit_) or (c < 0 and u > 1.0 - exit_):
                c = 0.0
        q[i] = c
    return q


def compute_frozen_schedule(
    pred: pd.DataFrame,
    hourly_pc: np.ndarray,
    *,
    start: str = DEFAULT_START,
    end: str = DEFAULT_END,
) -> list[ScheduleRow]:
    """Return only target-change rows for the frozen v4avg mean-of-12-rules path."""
    t = _naive_utc_index(pred.index)
    if t.has_duplicates:
        raise ValueError("pred index has duplicate timestamps")
    n = len(t)
    pc_series = np.asarray(hourly_pc, dtype=float)
    if len(pc_series) != n:
        raise ValueError(
            f"hourly_pc length {len(pc_series)} does not match prediction rows {n}"
        )

    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    if not bool((t >= end_ts).any()):
        raise ValueError(f"prediction index does not reach end {end}")

    i0 = int(np.argmax(t >= start_ts))
    i1 = int(np.argmax(t >= end_ts))
    idx = np.arange(i0, i1)
    idx = idx[np.asarray(t[idx].hour) % 4 == 0]

    q_frame = pred.copy()
    q_frame.index = t
    out: list[pd.Series] = []
    for h in (8, 24, 72):
        ridge_col = f"base_dom|{h}|ridge"
        if ridge_col not in q_frame.columns:
            raise ValueError(f"missing prediction column {ridge_col}")
        a = _norm(q_frame[ridge_col].astype(float))
        gbm_cols = [f"base_dom|{h}|gbm{s}" for s in range(5)]
        missing = [name for name in gbm_cols if name not in q_frame.columns]
        if missing:
            raise ValueError(f"missing prediction columns {missing}")
        b = _norm(q_frame[gbm_cols].astype(float).mean(axis=1))
        out.extend([a, b])
    signal = np.mean([s.to_numpy(dtype=float) for s in out], axis=0)

    k4 = np.arange(n)
    k4 = k4[np.asarray(t[k4].hour) % 4 == 0]
    v = signal[k4]
    pc = np.full(len(v), np.nan)
    for i in range(len(v)):
        w = v[max(0, i - 1080):i]
        w = w[np.isfinite(w)]
        if len(w) >= 180 and np.isfinite(v[i]):
            pc[i] = (w < v[i]).mean()
    pc_idx = pd.Series(pc, index=k4).reindex(idx).to_numpy()

    r1 = pd.Series(np.log(pc_series)).diff()
    av = (r1.rolling(720).std() * np.sqrt(8760.0)).to_numpy(dtype=float)[idx]
    path = np.mean(
        [
            _rule_position(pc_idx, av, entry, exit_)
            for entry in (0.8, 0.85, 0.9, 0.95)
            for exit_ in (0.4, 0.5, 0.6)
        ],
        axis=0,
    )

    rows: list[ScheduleRow] = []
    prev = 0.0
    delay_ms = EXECUTION_DELAY_MINUTES * 60 * 1000
    for i in range(len(idx)):
        target = float(path[i])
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


def write_schedule_csv(rows: Iterable[ScheduleRow], path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["decision_time_utc", "execution_time_utc", "target_exposure"])
        for row in rows:
            writer.writerow(
                [
                    _ms_to_iso(int(row.decision_time_ms)),
                    _ms_to_iso(int(row.execution_time_ms)),
                    repr(float(row.target)),
                ]
            )


def load_schedule_csv(path: str | Path) -> list[ScheduleRow]:
    path = Path(path)
    rows: list[ScheduleRow] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        expected = ["decision_time_utc", "execution_time_utc", "target_exposure"]
        if reader.fieldnames != expected:
            raise ScheduleIntegrityError(
                f"schedule header mismatch: {reader.fieldnames!r} != {expected!r}"
            )
        for line_no, raw in enumerate(reader, start=2):
            try:
                decision_ms = _iso_to_ms(raw["decision_time_utc"])
                execution_ms = _iso_to_ms(raw["execution_time_utc"])
                target = float(raw["target_exposure"])
            except Exception as exc:
                raise ScheduleIntegrityError(f"invalid schedule row {line_no}: {exc}") from exc
            if not np.isfinite(target) or not (-1.0 <= target <= 1.0):
                raise ScheduleIntegrityError(
                    f"invalid target at row {line_no}: {raw['target_exposure']!r}"
                )
            if execution_ms != decision_ms + EXECUTION_DELAY_MINUTES * 60 * 1000:
                raise ScheduleIntegrityError(
                    f"execution time is not decision + 5 min at row {line_no}"
                )
            rows.append(ScheduleRow(decision_ms, execution_ms, target))
    for i in range(1, len(rows)):
        if rows[i].decision_time_ms <= rows[i - 1].decision_time_ms:
            raise ScheduleIntegrityError("schedule is not strictly sorted by decision time")
        if rows[i].target == rows[i - 1].target:
            raise ScheduleIntegrityError("schedule contains a non-change row")
    return rows


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(
    *,
    pred_path: str | Path,
    hourly_path: str | Path,
    spec_path: str | Path,
    table_path: str | Path,
    rows: Iterable[ScheduleRow] | None = None,
) -> dict:
    table_path = Path(table_path)
    table_rows = list(rows) if rows is not None else load_schedule_csv(table_path)
    inputs = {}
    for label, path in (
        ("pred_v3.parquet", pred_path),
        ("hourly.npz", hourly_path),
        ("FROZEN_SPEC.md", spec_path),
    ):
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(str(p))
        inputs[label] = {"path": str(p.resolve()), "sha256": sha256_file(p)}
    return {
        "schema": MANIFEST_SCHEMA,
        "inputs": inputs,
        "table": {
            "path": str(table_path.resolve()),
            "sha256": sha256_file(table_path),
            "rows": len(table_rows),
            "first_decision_utc": _ms_to_iso(table_rows[0].decision_time_ms) if table_rows else None,
            "last_execution_utc": _ms_to_iso(table_rows[-1].execution_time_ms) if table_rows else None,
        },
        "constants": {
            "start": DEFAULT_START,
            "end": DEFAULT_END,
            "execution_delay_minutes": EXECUTION_DELAY_MINUTES,
            "target_bounds": [-1.0, 1.0],
            "only_target_changes": True,
        },
    }


def write_manifest(manifest: dict, path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    path.write_text(payload, encoding="utf-8")


def verify_schedule_manifest(manifest_path: str | Path) -> dict:
    manifest_path = Path(manifest_path)
    if not manifest_path.exists():
        raise ScheduleIntegrityError(f"schedule manifest not found: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ScheduleIntegrityError(f"invalid schedule manifest: {exc}") from exc
    if manifest.get("schema") != MANIFEST_SCHEMA:
        raise ScheduleIntegrityError(f"unsupported manifest schema: {manifest.get('schema')!r}")
    for label, entry in (manifest.get("inputs") or {}).items():
        path = Path(entry.get("path", ""))
        if not path.is_file():
            raise ScheduleIntegrityError(f"manifest input missing: {label} ({path})")
        if sha256_file(path) != entry.get("sha256"):
            raise ScheduleIntegrityError(f"manifest input hash mismatch: {label}")
    table_entry = manifest.get("table") or {}
    table_path = Path(table_entry.get("path", ""))
    if not table_path.is_file():
        raise ScheduleIntegrityError(f"schedule table missing: {table_path}")
    if sha256_file(table_path) != table_entry.get("sha256"):
        raise ScheduleIntegrityError("schedule table hash mismatch")
    rows = load_schedule_csv(table_path)
    if len(rows) != table_entry.get("rows"):
        raise ScheduleIntegrityError("schedule table row count does not match manifest")
    return manifest


def load_verified_schedule(manifest_path: str | Path) -> list[ScheduleRow]:
    manifest = verify_schedule_manifest(manifest_path)
    return load_schedule_csv(manifest["table"]["path"])
