"""Research-only OI-conditioning extension for the frozen flow-combination screen."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, timedelta
import math
import os
from pathlib import Path
import tempfile
from typing import Any

import numpy as np
import pyarrow.parquet as pq
from pyarrow import types as arrow_types

from backend_nautilus.analysis.flow_combinations.engine import (
    ScreenConfig,
    _stats_for_positions,
)
from backend_nautilus.analysis.flow_combinations.klines import DAY_MS, MINUTE_MS
from backend_nautilus.analysis.flow_combinations.protocol import (
    MECHANISMS,
    PRESET,
    SIDES,
    WINDOWS,
    old_benchmark_met,
)


FIVE_MINUTES_MS = 5 * MINUTE_MS
SLOTS_PER_DAY = 1440 // 5
DEFAULT_PRIOR_PADDING_MINUTES = max(PRESET.decision_tfs) + 5
OI_STRATA = ("rising", "falling", "unchanged", "unknown")
_REQUIRED_COLUMNS = ("timestamp", "sum_open_interest")

OI_CSV_COLUMNS = (
    "mechanism",
    "decision_tf_minutes",
    "side",
    "horizon_minutes",
    "window",
    "stratum",
    "n_trades",
    "unique_event_days",
    "min_trades_required",
    "old_benchmark_required_active_days",
    "evidence_floor_met",
    "old_benchmark_met",
    "diagnostic_only",
    "mean_gross_bps",
    "mean_mfe_bps",
    "mean_mae_bps",
    "cost_bps",
    "mean_cost_diagnostic_net_bps",
    "ci_low_bps",
    "ci_high_bps",
    "uncertainty",
    "full_cohort_n",
    "full_cohort_unique_event_days",
    "full_cohort_mean_gross_bps",
    "stratum_minus_full_cohort_gross_bps",
    "cohort_unknown_n",
)


@dataclass(frozen=True)
class OiCoverage:
    window_from: str
    window_to: str
    loaded_from: str
    loaded_to: str
    prior_padding_days: int
    requested_days: int
    files_present: int
    files_missing: int
    requested_slots: int
    valid_slots: int
    invalid_slots: int
    missing_slots: int


@dataclass(frozen=True)
class OiGrid:
    window_from: str
    window_to: str
    start_ms: int
    values: np.ndarray
    coverage: OiCoverage

    def at(self, timestamp_ms: np.ndarray | list[int] | tuple[int, ...]) -> np.ndarray:
        """Return exact 5m-grid OI values; missing/invalid/non-grid slots are NaN."""
        ts = np.asarray(timestamp_ms, dtype=np.int64)
        out = np.full(ts.shape, np.nan, dtype=np.float64)
        delta = ts - self.start_ms
        in_grid = (
            (delta >= 0)
            & (delta < int(self.values.shape[0]) * FIVE_MINUTES_MS)
            & (delta % FIVE_MINUTES_MS == 0)
        )
        if bool(in_grid.any()):
            idx = (delta[in_grid] // FIVE_MINUTES_MS).astype(np.int64)
            out[in_grid] = self.values[idx]
        return out


@dataclass(frozen=True)
class OiRow:
    mechanism: str
    decision_tf_minutes: int
    side: str
    horizon_minutes: int
    window: str
    stratum: str
    n_trades: int
    unique_event_days: int
    min_trades_required: int
    old_benchmark_required_active_days: int
    evidence_floor_met: bool
    old_benchmark_met: bool
    diagnostic_only: bool
    mean_gross_bps: float | None
    mean_mfe_bps: float | None
    mean_mae_bps: float | None
    cost_bps: float
    mean_cost_diagnostic_net_bps: float | None
    ci_low_bps: float | None
    ci_high_bps: float | None
    uncertainty: str
    full_cohort_n: int
    full_cohort_unique_event_days: int
    full_cohort_mean_gross_bps: float | None
    stratum_minus_full_cohort_gross_bps: float | None
    cohort_unknown_n: int


@dataclass(frozen=True)
class OiConditioningResult:
    rows: tuple[OiRow, ...]
    coverage: tuple[OiCoverage, ...]
    preset: Any = PRESET


def _day_start_ms(day: str) -> int:
    return (date.fromisoformat(day) - date(1970, 1, 1)).days * DAY_MS


def _iter_dates(date_from: str, date_to: str) -> list[str]:
    start = date.fromisoformat(date_from)
    end = date.fromisoformat(date_to)
    if start > end:
        raise ValueError(f"date_from must be <= date_to: {date_from}..{date_to}")
    out: list[str] = []
    cur = start
    while cur <= end:
        out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _read_oi_day(path: Path, day: str) -> tuple[np.ndarray, np.ndarray, int]:
    """Strict raw Parquet reader for one UTC day; returns slots, valid OI, invalid count."""
    try:
        with pq.ParquetFile(path) as reader:
            schema = reader.schema_arrow
            names = set(schema.names)
            missing = [name for name in _REQUIRED_COLUMNS if name not in names]
            if missing:
                raise ValueError(
                    f"invalid OI parquet {path}: expected columns "
                    f"{', '.join(_REQUIRED_COLUMNS)} (missing {', '.join(missing)})"
                )
            if not arrow_types.is_integer(schema.field("timestamp").type):
                raise ValueError(
                    f"invalid OI parquet {path}: timestamp must be integer milliseconds"
                )
            oi_type = schema.field("sum_open_interest").type
            if not (
                arrow_types.is_integer(oi_type) or arrow_types.is_floating(oi_type)
            ):
                raise ValueError(
                    f"invalid OI parquet {path}: sum_open_interest must be numeric"
                )
            table = reader.read(columns=list(_REQUIRED_COLUMNS), use_threads=False)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"invalid OI parquet {path}: {exc}") from exc
    timestamp_col = table["timestamp"]
    if timestamp_col.null_count:
        raise ValueError(f"invalid OI parquet {path}: null timestamp")
    ts = np.asarray(timestamp_col.to_numpy(zero_copy_only=False), dtype=np.int64)
    oi = np.asarray(
        table["sum_open_interest"].to_numpy(zero_copy_only=False), dtype=np.float64
    )
    start = _day_start_ms(day)
    with np.errstate(over="ignore", invalid="ignore"):
        delta = ts - start
    in_day = (
        (delta >= 0)
        & (delta < DAY_MS)
        & (delta % FIVE_MINUTES_MS == 0)
    )
    if not bool(in_day.all()):
        raise ValueError(
            f"invalid OI parquet {path}: timestamp must be exact UTC 5m grid within {day}"
        )
    if int(np.unique(ts).shape[0]) != int(ts.shape[0]):
        raise ValueError(f"invalid OI parquet {path}: duplicate timestamp")
    slots = ((delta // FIVE_MINUTES_MS) % SLOTS_PER_DAY).astype(np.int64)
    valid = np.isfinite(oi) & (oi > 0)
    invalid_count = int((~valid).sum())
    return slots[valid], oi[valid], invalid_count


def load_oi_window(
    date_from: str,
    date_to: str,
    *,
    data_dir: str | Path,
    symbol: str = "btcusdt",
    prior_padding_minutes: int = DEFAULT_PRIOR_PADDING_MINUTES,
    safety_check: Any = lambda: None,
) -> OiGrid:
    """Load raw OI Parquet into exact 5m slots with enough prior boundary padding.

    Missing daily files/slots and nonpositive/nonfinite OI values stay NaN
    (unknown), never zero and never forward-filled. Malformed schema/timestamp
    files or duplicate timestamps fail closed.
    """
    if not math.isfinite(float(prior_padding_minutes)) or prior_padding_minutes < 0:
        raise ValueError("prior_padding_minutes must be finite and nonnegative")
    pad_days = (
        0
        if prior_padding_minutes == 0
        else int(math.ceil(float(prior_padding_minutes) / 1440.0))
    )
    loaded_from = (
        date.fromisoformat(date_from) - timedelta(days=pad_days)
    ).isoformat()
    days = _iter_dates(loaded_from, date_to)
    start_ms = _day_start_ms(loaded_from)
    requested_slots = len(days) * SLOTS_PER_DAY
    values = np.full(requested_slots, np.nan, dtype=np.float64)
    oi_root = Path(data_dir) / symbol.lower() / "oi_history"
    files_present = 0
    files_missing = 0
    valid_slots = 0
    invalid_slots = 0
    for day_index, day in enumerate(days):
        safety_check()
        path = oi_root / f"{day}.parquet"
        if not path.is_file():
            files_missing += 1
            continue
        files_present += 1
        slots, valid_values, invalid_count = _read_oi_day(path, day)
        valid_slots += int(valid_values.shape[0])
        invalid_slots += invalid_count
        if valid_values.shape[0]:
            values[day_index * SLOTS_PER_DAY + slots] = valid_values
    missing_slots = requested_slots - valid_slots - invalid_slots
    coverage = OiCoverage(
        window_from=date_from,
        window_to=date_to,
        loaded_from=loaded_from,
        loaded_to=date_to,
        prior_padding_days=pad_days,
        requested_days=len(days),
        files_present=files_present,
        files_missing=files_missing,
        requested_slots=requested_slots,
        valid_slots=valid_slots,
        invalid_slots=invalid_slots,
        missing_slots=missing_slots,
    )
    return OiGrid(
        window_from=date_from,
        window_to=date_to,
        start_ms=start_ms,
        values=values,
        coverage=coverage,
    )


def classify_oi_change(
    grid: OiGrid, target_ts: np.ndarray, tf_minutes: int
) -> np.ndarray:
    """Split events using OI(T-5m) - OI(T-5m-TF) at exact 5m endpoints."""
    target = np.asarray(target_ts, dtype=np.int64)
    n = int(target.shape[0])
    out = np.full(n, "unknown", dtype=object)
    if n == 0:
        return out
    end_ts = target - FIVE_MINUTES_MS
    start_ts = end_ts - int(tf_minutes) * MINUTE_MS
    end = grid.at(end_ts)
    start = grid.at(start_ts)
    valid = (
        np.isfinite(start)
        & (start > 0)
        & np.isfinite(end)
        & (end > 0)
    )
    out[valid & (end > start)] = "rising"
    out[valid & (end < start)] = "falling"
    out[valid & (end == start)] = "unchanged"
    return out


class OiConditioner:
    """Read-only cohort sink that splits admitted price+flow events by OI change."""

    def __init__(self, oi_by_window: dict[str, OiGrid]) -> None:
        self.oi_by_window = oi_by_window
        self.rows: list[OiRow] = []

    def __call__(self, event: dict[str, Any]) -> None:
        grid = self.oi_by_window[event["window"]]
        positions = event["positions"]
        target_ts = event["target_ts"]
        decision_ts = event["decision_ts"]
        gross_all = event["gross_all"]
        mfe_all = event["mfe_all"]
        mae_all = event["mae_all"]
        config: ScreenConfig = event["config"]
        flow_row = event["flow_row"]
        safety_check = event["safety_check"]
        event_target = (
            target_ts[positions]
            if positions.size
            else np.zeros(0, dtype=np.int64)
        )
        strata = classify_oi_change(grid, event_target, int(event["tf"]))
        full_n = int(flow_row.n_trades)
        full_days = int(flow_row.unique_event_days)
        full_mean = flow_row.mean_gross_bps
        unknown_n = int((strata == "unknown").sum())
        min_required = int(flow_row.min_trades_required)
        old_required = (
            PRESET.old_benchmark_design_active_days
            if event["window"] == "design"
            else PRESET.old_benchmark_holdout_active_days
        )
        for stratum in OI_STRATA:
            safety_check()
            subset = positions[strata == stratum] if positions.size else positions
            stats = _stats_for_positions(
                subset,
                gross_all=gross_all,
                mfe_all=mfe_all,
                mae_all=mae_all,
                decision_ts=decision_ts,
                target_ts=target_ts,
                window_from=event["window_from"],
                window_start=event["window_start"],
                config=config,
            )
            n = int(stats["n"])
            mean_gross = stats["mean_gross"]
            difference = (
                mean_gross - full_mean
                if mean_gross is not None and full_mean is not None
                else None
            )
            self.rows.append(
                OiRow(
                    mechanism=event["mechanism"],
                    decision_tf_minutes=int(event["tf"]),
                    side=event["side"],
                    horizon_minutes=int(event["horizon"]),
                    window=event["window"],
                    stratum=stratum,
                    n_trades=n,
                    unique_event_days=int(stats["unique_days"]),
                    min_trades_required=min_required,
                    old_benchmark_required_active_days=old_required,
                    evidence_floor_met=n >= min_required,
                    old_benchmark_met=old_benchmark_met(
                        event["window"], int(stats["unique_days"])
                    ),
                    diagnostic_only=True,
                    mean_gross_bps=mean_gross,
                    mean_mfe_bps=stats["mean_mfe"],
                    mean_mae_bps=stats["mean_mae"],
                    cost_bps=config.cost_bps,
                    mean_cost_diagnostic_net_bps=(
                        mean_gross - config.cost_bps
                        if mean_gross is not None
                        else None
                    ),
                    ci_low_bps=stats["ci_low"],
                    ci_high_bps=stats["ci_high"],
                    uncertainty=stats["uncertainty"],
                    full_cohort_n=full_n,
                    full_cohort_unique_event_days=full_days,
                    full_cohort_mean_gross_bps=full_mean,
                    stratum_minus_full_cohort_gross_bps=difference,
                    cohort_unknown_n=unknown_n,
                )
            )

    def result(self) -> OiConditioningResult:
        order_mech = {name: i for i, (name, _kind) in enumerate(MECHANISMS)}
        order_width = {name: i for i, name in enumerate(WINDOWS)}
        order_side = {name: i for i, name in enumerate(SIDES)}
        order_stratum = {name: i for i, name in enumerate(OI_STRATA)}
        rows = sorted(
            self.rows,
            key=lambda row: (
                order_mech[row.mechanism],
                row.decision_tf_minutes,
                order_side[row.side],
                row.horizon_minutes,
                order_width[row.window],
                order_stratum[row.stratum],
            ),
        )
        coverage = tuple(
            grid.coverage for grid in (self.oi_by_window["design"], self.oi_by_window["holdout"])
        )
        return OiConditioningResult(rows=tuple(rows), coverage=coverage)


def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        if value == 0.0:
            value = 0.0
        return f"{value:.10g}"
    return str(value)


def _write_csv(file, rows, safety_check=lambda: None) -> None:
    writer = csv.writer(file, lineterminator="\n")
    writer.writerow(OI_CSV_COLUMNS)
    for i, row in enumerate(rows):
        if i % 128 == 0:
            safety_check()
        writer.writerow([_fmt(getattr(row, column)) for column in OI_CSV_COLUMNS])


def render_oi_summary(result: OiConditioningResult, metadata: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Flow OI Conditioning Summary",
        "",
        "Research-only evidence, diagnostic only; not strategy approval, not a pass, "
        "and never feeds the Signal Engine or bots. Fresh Replay Nautilus is the only validation. "
        "Strata are observational partitions of the same admitted price+flow cohort; "
        "no statistical difference between strata is claimed.",
        "",
        f"- code_hash: {metadata.get('code_hash', '')}",
        f"- native_engine: {metadata.get('native_engine', '') or '(python/default)'}",
        f"- symbol: {metadata.get('symbol', '')}",
        f"- cache_dir: {metadata.get('cache_dir', '')}",
        f"- data_dir: {metadata.get('data_dir', '')}",
        f"- oi_history_dir: {metadata.get('data_dir', '')}/{str(metadata.get('symbol', '')).lower()}/oi_history",
        f"- extra_klines_dir: {metadata.get('extra_klines_dir', '') or '(none)'}",
        f"- design_window: {metadata.get('design_from')}..{metadata.get('design_to')}",
        f"- design_cache_coverage: {metadata.get('design_covered_count', 0)}/{metadata.get('design_total_count', 0)} days covered",
        f"- holdout_window: {metadata.get('holdout_from')}..{metadata.get('holdout_to')}",
        f"- holdout_cache_coverage: {metadata.get('holdout_covered_count', 0)}/{metadata.get('holdout_total_count', 0)} days covered",
        f"- preset_decision_tfs_minutes: {','.join(str(tf) for tf in PRESET.decision_tfs)}",
        f"- preset_horizons_minutes: {','.join(str(h) for h in PRESET.horizons_minutes)}",
        f"- cost_bps_diagnostic_only: {metadata.get('cost_bps', '')}",
        f"- evidence_min_trades_design: {PRESET.min_trades_design}",
        f"- evidence_min_trades_holdout: {PRESET.min_trades_holdout}",
        (
            "- old_benchmark: "
            f"{PRESET.old_benchmark_design_active_days} design active UTC days / "
            f"{PRESET.old_benchmark_holdout_active_days} holdout active UTC days "
            "(separate from current 60/30 trade floors; reported diagnostic only, never a pass)"
        ),
        f"- design_calendar_days: {metadata.get('design_calendar_days', '')}",
        f"- holdout_calendar_days: {metadata.get('holdout_calendar_days', '')}",
        (
            "- old_benchmark_calendar_attainable: "
            f"design={metadata.get('old_benchmark_calendar_attainable_design', '')} "
            f"holdout={metadata.get('old_benchmark_calendar_attainable_holdout', '')} "
            "(120 design / 90 holdout active UTC days require at least those calendar days)"
        ),
        (
            "- oi_measure: sum_open_interest(T-5m) - sum_open_interest(T-5m-TF) at exact "
            "UTC 5m endpoints from raw Parquet timestamp/sum_open_interest; sum_open_interest "
            "is BTC contracts/base asset amount, never USD notional sum_open_interest_value; "
            "strictly prior to target close, no forward fill, exact positive finite "
            "observations only; missing/nonpositive/nonfinite are unknown distinct, never zero; "
            "publication latency is assumed conservatively, not measured."
        ),
        (
            "- oi_prior_padding_minutes: "
            f"{DEFAULT_PRIOR_PADDING_MINUTES} (loaded prior UTC days if available; missing "
            "prior observations remain unknown)"
        ),
    ]
    for label, cov in zip(("design", "holdout"), result.coverage):
        lines.append(
            f"- oi_coverage_{label}: window={cov.window_from}..{cov.window_to} "
            f"loaded={cov.loaded_from}..{cov.loaded_to} "
            f"prior_padding_days={cov.prior_padding_days} "
            f"requested_days={cov.requested_days} "
            f"files_present={cov.files_present} files_missing={cov.files_missing} "
            f"requested_slots={cov.requested_slots} valid_slots={cov.valid_slots} "
            f"invalid_slots={cov.invalid_slots} missing_slots={cov.missing_slots}"
        )
    for stage in ("design", "holdout"):
        cov = metadata.get(f"kline_coverage_{stage}")
        if cov:
            lines.append(
                f"- klines_coverage_{stage}: requested_days={cov.get('requested_days')} "
                f"primary_files={cov.get('primary_files')} "
                f"days_with_any_data={cov.get('days_with_any_data')} "
                f"complete_days={cov.get('complete_days')} "
                f"valid_minutes={cov.get('valid_minutes')} "
                f"missing_minutes={cov.get('missing_minutes')} "
                f"extra_filled_minutes={cov.get('extra_filled_minutes')} "
                f"invalid_rows={cov.get('invalid_rows')} "
                f"duplicate_slots={cov.get('duplicate_slots')}"
            )
    lines.extend(
        [
            "",
            "## Strata partition and observational comparison",
            "",
            "Each row partitions the same admitted price+flow cohort without re-admission or "
            "shifting entry/outcomes. Stratum counts sum to the full matched price+flow cohort; "
            "unknown is reported separately. Differences vs the full cohort are observational "
            "mean differences only; no inferential claim between strata is made.",
            "",
            "| mechanism | tf | side | H | window | stratum | n | days | floor_met | old_benchmark_met | mean_gross_bps | cost_diag_net_bps | ci_low/ci_high | full_n | full_mean | diff_vs_full | cohort_unknown_n |",
            "|---|---:|---|---:|---|---|---:|---:|---|---|---:|---:|---|---:|---:|---:|---:|",
        ]
    )
    shown = [row for row in result.rows if row.n_trades > 0 or row.full_cohort_n > 0]
    if not shown:
        lines.append("| - | - | - | - | - | - | 0 | 0 | false | false | - | - | - | 0 | - | - | 0 |")
    for row in shown:
        lines.append(
            f"| {row.mechanism} | {row.decision_tf_minutes} | {row.side} | "
            f"{row.horizon_minutes} | {row.window} | {row.stratum} | "
            f"{row.n_trades} | {row.unique_event_days} | "
            f"{_fmt(row.evidence_floor_met)} | {_fmt(row.old_benchmark_met)} | "
            f"{_fmt(row.mean_gross_bps)} | {_fmt(row.mean_cost_diagnostic_net_bps)} | "
            f"{_fmt(row.ci_low_bps)}/{_fmt(row.ci_high_bps)} | "
            f"{row.full_cohort_n} | {_fmt(row.full_cohort_mean_gross_bps)} | "
            f"{_fmt(row.stratum_minus_full_cohort_gross_bps)} | {row.cohort_unknown_n} |"
        )
    lines.extend(
        [
            "",
            "## Scope and limits",
            "",
            "- Research-only observational OI conditioning inside the existing admitted "
            "price+flow cohort; no Cribado simulated PnL, no promotion, no paper/live action.",
            "- Raw external OI Parquet is read-only; no silent fallback to cache OI keys, "
            "no forward fill and no invalid-as-zero substitution.",
            "- Evidence floors 60 design / 30 holdout trades and separate old benchmark "
            "120 design / 90 holdout active UTC days are diagnostic only, never a pass.",
            "- Results are research evidence only; finalists still require a fresh Replay Nautilus.",
            "",
        ]
    )
    return "\n".join(lines)


def write_oi_outputs(
    result: OiConditioningResult,
    out_dir: str | Path,
    metadata: dict[str, Any],
    *,
    safety_check=lambda: None,
) -> tuple[Path, Path]:
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    csv_path, md_path = out_path / "rows.csv", out_path / "SUMMARY.md"
    temporary: list[Path] = []
    try:
        for target in (csv_path, md_path):
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=out_path,
                delete=False,
            ) as handle:
                temporary.append(Path(handle.name))
                safety_check()
                if target == csv_path:
                    _write_csv(handle, result.rows, safety_check)
                else:
                    handle.write(render_oi_summary(result, metadata))
            safety_check()
        os.replace(temporary[0], csv_path)
        os.replace(temporary[1], md_path)
    finally:
        for path in temporary:
            if path.exists():
                path.unlink()
    return csv_path, md_path
