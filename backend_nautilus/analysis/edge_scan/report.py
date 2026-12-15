"""Deterministic CSV and Markdown output writers for edge scan."""
from __future__ import annotations

import csv
import io
import math
from pathlib import Path
from typing import Any

from backend_nautilus.analysis.edge_scan.conditions import format_scalar
from backend_nautilus.analysis.edge_scan.models import ScanResult, ScanRow

CSV_COLUMNS = (
    "key",
    "kind",
    "op",
    "threshold",
    "side",
    "horizon_bars",
    "horizon_minutes",
    "design_n",
    "design_mean_gross_bps",
    "design_mean_net_bps",
    "design_mfe_bps",
    "design_mae_bps",
    "design_hit_rate",
    "design_hit_ci_low",
    "design_hit_ci_high",
    "design_ci_mean_low",
    "design_ci_mean_high",
    "design_baseline_mean_net_bps",
    "design_lift_bps",
    "design_p_value",
    "design_q_value",
    "design_bh_significant",
    "holdout_n",
    "holdout_mean_gross_bps",
    "holdout_mean_net_bps",
    "holdout_mfe_bps",
    "holdout_mae_bps",
    "holdout_hit_rate",
    "holdout_hit_ci_low",
    "holdout_hit_ci_high",
    "holdout_ci_mean_low",
    "holdout_ci_mean_high",
    "holdout_baseline_mean_net_bps",
    "holdout_lift_bps",
    "survivor",
    "holdout_rank",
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
    if isinstance(value, int):
        return str(value)
    return str(value)


def _row_values(row: ScanRow) -> list[str]:
    mapping = {
        "key": row.key,
        "kind": row.kind,
        "op": row.op,
        "threshold": format_scalar(row.threshold),
        "side": row.side,
        "horizon_bars": row.horizon,
        "horizon_minutes": row.horizon_minutes,
        "design_n": row.design_n,
        "design_mean_gross_bps": row.design_mean_gross_bps,
        "design_mean_net_bps": row.design_mean_net_bps,
        "design_mfe_bps": row.design_mfe_bps,
        "design_mae_bps": row.design_mae_bps,
        "design_hit_rate": row.design_hit_rate,
        "design_hit_ci_low": row.design_hit_ci_low,
        "design_hit_ci_high": row.design_hit_ci_high,
        "design_ci_mean_low": row.design_ci_mean_low,
        "design_ci_mean_high": row.design_ci_mean_high,
        "design_baseline_mean_net_bps": row.design_baseline_mean_net_bps,
        "design_lift_bps": row.design_lift_bps,
        "design_p_value": row.design_p_value,
        "design_q_value": row.design_q_value,
        "design_bh_significant": row.design_bh_significant,
        "holdout_n": row.holdout_n,
        "holdout_mean_gross_bps": row.holdout_mean_gross_bps,
        "holdout_mean_net_bps": row.holdout_mean_net_bps,
        "holdout_mfe_bps": row.holdout_mfe_bps,
        "holdout_mae_bps": row.holdout_mae_bps,
        "holdout_hit_rate": row.holdout_hit_rate,
        "holdout_hit_ci_low": row.holdout_hit_ci_low,
        "holdout_hit_ci_high": row.holdout_hit_ci_high,
        "holdout_ci_mean_low": row.holdout_ci_mean_low,
        "holdout_ci_mean_high": row.holdout_ci_mean_high,
        "holdout_baseline_mean_net_bps": row.holdout_baseline_mean_net_bps,
        "holdout_lift_bps": row.holdout_lift_bps,
        "survivor": row.survivor,
        "holdout_rank": row.holdout_rank,
    }
    return [_fmt(mapping[col]) for col in CSV_COLUMNS]


def render_csv(rows: Any) -> str:
    """Render all scan rows to deterministic CSV text (LF line endings)."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow(_row_values(row))
    return buf.getvalue()


def render_summary(result: ScanResult, metadata: dict[str, Any]) -> str:
    """Short Markdown summary with windows, code_hash, coverage and survivors."""
    lines: list[str] = [
        "# Edge Scan Summary",
        "",
        "Research-only evidence, not strategy approval. Never feeds the Signal Engine or bots.",
        "",
        f"- code_hash: {metadata.get('code_hash', '')}",
        f"- native_engine: {metadata.get('native_engine', '') or '(python/default)'}",
        f"- design_window: {metadata.get('design_from')}..{metadata.get('design_to')}",
        (
            f"- design_coverage: {metadata.get('design_covered_count', 0)}/"
            f"{metadata.get('design_total_count', 0)} days covered"
        ),
        f"- holdout_window: {metadata.get('holdout_from')}..{metadata.get('holdout_to')}",
        (
            f"- holdout_coverage: {metadata.get('holdout_covered_count', 0)}/"
            f"{metadata.get('holdout_total_count', 0)} days covered"
        ),
        f"- horizons_bars: {metadata.get('horizons', '')}",
        f"- cost_bps: {metadata.get('cost_bps', '')}",
        f"- min_n: {metadata.get('min_n', '')}",
        f"- family_size: {result.family_size}",
        f"- bh_q: {result.bh_q}",
        (
            f"- bh_p_threshold: {_fmt(result.bh_p_threshold)}"
            if result.bh_p_threshold is not None
            else "- bh_p_threshold: none"
        ),
        f"- SURVIVOR count: {len(result.survivors)}",
        "",
        "## Top survivors",
        "",
    ]
    survivors = list(result.survivors)[:25]
    if not survivors:
        lines.append("No survivors.")
    else:
        lines.append(
            "| rank | key | op | threshold | side | H | design_n | design_net_bps | holdout_n | holdout_net_bps | holdout_lift_bps |"
        )
        lines.append("|---:|---|---|---:|---|---:|---:|---:|---:|---:|---:|")
        for row in survivors:
            lines.append(
                "| {rank} | {key} | {op} | {thr} | {side} | {h} | {dn} | {dnet} | {hn} | {hnet} | {hlift} |".format(
                    rank=row.holdout_rank,
                    key=row.key,
                    op=row.op,
                    thr=format_scalar(row.threshold),
                    side=row.side,
                    h=row.horizon,
                    dn=row.design_n,
                    dnet=_fmt(row.design_mean_net_bps),
                    hn=row.holdout_n,
                    hnet=_fmt(row.holdout_mean_net_bps),
                    hlift=_fmt(row.holdout_lift_bps),
                )
            )
    lines.extend(
        [
            "",
            "## Scope and limits",
            "",
            "- 5m bar close-to-close outcomes only; no intrabar fills, no execution simulation, no fees/slippage beyond --cost-bps.",
            "- Registry values come from Cribado cache snapshots (approximate/screening context), not a fresh Replay Nautilus.",
            "- OI/liquidation/net-position families are excluded (OI history is not available before 2026-11-15).",
            "- Thresholds are frozen on the design window; holdout evaluates the same conditions.",
            "- Results are research evidence to choose candidate conditions, never strategy approval or promotion evidence.",
            "",
        ]
    )
    return "\n".join(lines)


def write_outputs(
    result: ScanResult, out_dir: str | Path, metadata: dict[str, Any]
) -> tuple[Path, Path]:
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    csv_path = out_path / "conditions.csv"
    md_path = out_path / "SUMMARY.md"
    with open(csv_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render_csv(result.rows))
    with open(md_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render_summary(result, metadata))
    return csv_path, md_path
