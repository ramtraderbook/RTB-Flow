"""Deterministic CSV/Markdown outputs for the flow-combination screen."""
from __future__ import annotations

import csv
import math
import os
from pathlib import Path
import tempfile
from typing import Any

from backend_nautilus.analysis.flow_combinations.engine import ScreenResult
from backend_nautilus.analysis.flow_combinations.protocol import (
    LAYERS,
    MECHANISMS,
    PRESET,
    SOURCES,
    key_map_by_role,
)


CSV_COLUMNS = (
    "mechanism",
    "layer",
    "decision_tf_minutes",
    "side",
    "horizon_minutes",
    "window",
    "raw_events",
    "n_trades",
    "unique_event_days",
    "min_trades_required",
    "prev_stage_n",
    "prev_stage_mean_gross_bps",
    "rejected_n",
    "rejected_mean_gross_bps",
    "missing_indicator_n",
    "missing_indicator_mean_gross_bps",
    "kept_minus_rejected_gross_bps",
    "mean_gross_bps",
    "mean_mfe_bps",
    "mean_mae_bps",
    "cost_bps",
    "mean_cost_diagnostic_net_bps",
    "ci_low_bps",
    "ci_high_bps",
    "uncertainty",
    "decision_delay_mean_minutes",
    "decision_delay_max_minutes",
    "entry_delay_mean_minutes",
    "skipped_overlap",
    "skipped_split_straddle",
    "skipped_missing_entry",
    "skipped_missing_path",
    "evidence_floor_met",
    "qualified",
    "diagnostic_only",
    "old_benchmark_met",
    "old_benchmark_required_active_days",
)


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


def _row_values(row: Any) -> list[str]:
    return [_fmt(getattr(row, column)) for column in CSV_COLUMNS]


def _write_csv(file, rows, safety_check=lambda: None) -> None:
    writer = csv.writer(file, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for i, row in enumerate(rows):
        if i % 128 == 0:
            safety_check()
        writer.writerow(_row_values(row))


def render_summary(result: ScreenResult, metadata: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Flow Combinations Summary",
        "",
        "Research-only evidence, diagnostic only; not strategy approval, not a pass, "
        "and never feeds the Signal Engine or bots. Fresh Replay Nautilus is the only validation.",
        "",
        f"- code_hash: {metadata.get('code_hash', '')}",
        f"- native_engine: {metadata.get('native_engine', '') or '(python/default)'}",
        f"- symbol: {metadata.get('symbol', '')}",
        f"- cache_dir: {metadata.get('cache_dir', '')}",
        f"- data_dir: {metadata.get('data_dir', '')}",
        f"- extra_klines_dir: {metadata.get('extra_klines_dir', '') or '(none)'}",
        f"- design_window: {metadata.get('design_from')}..{metadata.get('design_to')}",
        f"- design_cache_coverage: {metadata.get('design_covered_count', 0)}/{metadata.get('design_total_count', 0)} days covered",
        f"- holdout_window: {metadata.get('holdout_from')}..{metadata.get('holdout_to')}",
        f"- holdout_cache_coverage: {metadata.get('holdout_covered_count', 0)}/{metadata.get('holdout_total_count', 0)} days covered",
        f"- preset_decision_tfs_minutes: {','.join(str(tf) for tf in PRESET.decision_tfs)}",
        f"- preset_horizons_minutes: {','.join(str(h) for h in PRESET.horizons_minutes)}",
        f"- preset_flow_threshold: {PRESET.flow_threshold}",
        f"- preset_continuation_displacement_atr: {PRESET.continuation_displacement_atr}",
        f"- preset_fade_price_response_limit: {PRESET.fade_price_response_limit}",
        f"- preset_fade_context_method: {PRESET.fade_context_method}",
        f"- preset_continuation_context: {PRESET.context_key_continuation} "
        "(closed 4h above/at vs below trailing flow baseline, not net flow)",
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
    ]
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
            "## Mechanism sources (mechanism priors only, not profitability evidence)",
            "",
            *[f"- {source}" for source in SOURCES],
            "",
            "## Frozen key map",
            "",
            "| role | exact keys / computation |",
            "|---|---|",
            *[f"| {role} | {keys} |" for role, keys in key_map_by_role()],
            "",
            "Target-bar open/close come from exact UTC 1m OHLC aggregation over "
            "[T - TF, T) with no missing minutes; registry OHLC keys are not used for "
            "signal direction. Closed delta/ATR keys are read at snapshot T for 5m and "
            "at the first later 5m snapshot T+5 for 15m/60m. Fade context compares target "
            "close with the last completed UTC 4h VWAP from exact 1m bars; continuation "
            "context is delta_accum_zscore_4h interpreted only as above/at (`>= 0`) or "
            "below (`<= 0`) the trailing flow baseline, never as net accumulated flow.",
            "",
            "## Alignment, entry, cohort and split rules",
            "",
            "- Target label boundary T closes [T-TF, T). For 5m, decision uses snapshot T. "
            "For 15m/60m, decision uses snapshot T+5m for closed delta/ATR. For "
            "continuation at a 4h boundary B, decision waits until snapshot B+5m where "
            "the closed 4h z-score is available; entry delay is recorded per row.",
            "- Entry is the exact 1m open at the decision snapshot timestamp (never the "
            "signal close); exact UTC minute grid required, missing minute/lookup/path "
            "fails closed with no forward fill.",
            "- One chronological de-overlapped base cohort per mechanism/TF/side/horizon/"
            "window is selected; flow and context filters are evaluated on the same "
            "admitted opportunities so counts nest. Unknown/missing filter indicators "
            "are counted separately, never as rejections; kept-minus-rejected means are "
            "observational differences without paired inferential intervals.",
            "- Design and holdout are strictly chronological and non-overlapping; forward "
            "returns straddling the split are inadmissible.",
            "- Thresholds, horizons, key map and splits are predeclared/frozen; no tuning. "
            "No matched baseline is claimed; base_price is a labelled observational "
            "price-only comparator and layers are nested.",
            "",
            "## Key and snapshot coverage",
            "",
            "| key | design_present/design_total | holdout_present/holdout_total |",
            "|---|---:|---:|",
        ]
    )
    for item in result.key_coverage:
        lines.append(
            f"| {item.key} | {item.design_present}/{item.design_total} | "
            f"{item.holdout_present}/{item.holdout_total} |"
        )
    lines.extend(
        [
            "",
            "| decision_tf | window | expected_boundaries | aligned_snapshots | missing_snapshots | complete_target_bars |",
            "|---|---|---:|---:|---:|---:|",
        ]
    )
    for item in result.decision_coverage:
        lines.append(
            f"| {item.decision_tf_minutes} | {item.window} | {item.expected_boundaries} | "
            f"{item.aligned_snapshots} | {item.missing_snapshots} | {item.complete_target_bars} |"
        )
    qualified_rows = [row for row in result.rows if row.qualified]
    lines.extend(
        [
            "",
            "## Nested counts (design)",
            "",
            "| mechanism | tf | side | H | base kept/prev | flow kept/prev/rej/miss | context kept/prev/rej/miss |",
            "|---|---:|---|---:|---:|---:|---:|",
        ]
    )
    lookup = {
        (row.mechanism, row.decision_tf_minutes, row.side, row.horizon_minutes, row.layer, row.window): row
        for row in result.rows
    }
    for mechanism, _kind in MECHANISMS:
        for tf in PRESET.decision_tfs:
            for side in ("LONG", "SHORT"):
                for horizon in PRESET.horizons_minutes:
                    base = lookup[(mechanism, tf, side, horizon, "base_price", "design")]
                    flow = lookup[(mechanism, tf, side, horizon, "plus_flow", "design")]
                    ctx = lookup[(mechanism, tf, side, horizon, "plus_context", "design")]
                    lines.append(
                        f"| {mechanism} | {tf} | {side} | {horizon} | "
                        f"{base.n_trades}/{base.prev_stage_n} | "
                        f"{flow.n_trades}/{flow.prev_stage_n}/{flow.rejected_n}/{flow.missing_indicator_n} | "
                        f"{ctx.n_trades}/{ctx.prev_stage_n}/{ctx.rejected_n}/{ctx.missing_indicator_n} |"
                    )
    lines.extend(
        [
            "",
            f"## Admitted diagnostic rows (qualified {len(qualified_rows)} of {len(result.rows)})",
            "",
            "Qualified only means the trade-count evidence floor was met; it is never a "
            "pass, approval or promotion, and underpowered rows are never upgraded.",
            "",
            "| mechanism | layer | tf | side | H | window | raw | n | days | prev_n | kept_mean | rejected_n | rejected_mean | missing_n | diff | gross_bps | qualified | diagnostic_only |",
            "|---|---|---:|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
        ]
    )
    shown = [row for row in result.rows if row.n_trades > 0 or row.prev_stage_n > 0]
    if not shown:
        lines.append("| - | - | - | - | - | - | 0 | 0 | 0 | 0 | - | 0 | - | 0 | - | - | false | true |")
    for row in shown:
        lines.append(
            f"| {row.mechanism} | {row.layer} | {row.decision_tf_minutes} | {row.side} | "
            f"{row.horizon_minutes} | {row.window} | {row.raw_events} | {row.n_trades} | "
            f"{row.unique_event_days} | {row.prev_stage_n} | {_fmt(row.mean_gross_bps)} | "
            f"{row.rejected_n} | {_fmt(row.rejected_mean_gross_bps)} | "
            f"{row.missing_indicator_n} | {_fmt(row.kept_minus_rejected_gross_bps)} | "
            f"{_fmt(row.mean_mfe_bps)}/{_fmt(row.mean_mae_bps)} | "
            f"{_fmt(row.qualified)} | {_fmt(row.diagnostic_only)} |"
        )
    lines.extend(
        [
            "",
            "## Scope and limits",
            "",
            "- Cribado cache observations only; no Cribado simulated PnL is read or used as evidence.",
            "- Gross forward return and excursion are measured from exact 1m open/high/low/close; "
            "cost is a fixed diagnostic reference only, never simulated PnL or qualification evidence.",
            "- Registry values are Cribado screening approximations; missing key/data/timeframe "
            "coverage is reported and missing data fails closed.",
            "- Results are research evidence only, never strategy approval or promotion evidence; "
            "finalists require a fresh Replay Nautilus.",
            "",
        ]
    )
    return "\n".join(lines)


def write_outputs(
    result: ScreenResult,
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
                    handle.write(render_summary(result, metadata))
            safety_check()
        os.replace(temporary[0], csv_path)
        os.replace(temporary[1], md_path)
    finally:
        for path in temporary:
            if path.exists():
                path.unlink()
    return csv_path, md_path
