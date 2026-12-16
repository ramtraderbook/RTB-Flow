"""Deterministic CSV and Markdown output writers for edge scan."""
from __future__ import annotations

import csv
import io
import math
import os
import tempfile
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

REGIME_CSV_COLUMNS = (
    CSV_COLUMNS[:4] + ("regime",) + CSV_COLUMNS[4:]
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


def _row_values(row: ScanRow, *, include_regime: bool = False, include_combinations: bool = False) -> list[str]:
    mapping = {
        "key": row.key,
        "kind": row.kind,
        "op": row.op,
        "threshold": format_scalar(row.threshold),
        "regime": row.regime,
        "arity": row.arity,
        "key2": row.key2, "op2": row.op2, "threshold2": format_scalar(row.threshold2) if row.key2 else None,
        "key3": row.key3, "op3": row.op3, "threshold3": format_scalar(row.threshold3) if row.key3 else None,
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
    columns = REGIME_CSV_COLUMNS if include_regime else CSV_COLUMNS
    if include_combinations:
        columns = columns[:4] + ("arity", "key2", "op2", "threshold2", "key3", "op3", "threshold3") + columns[4:]
    return [_fmt(mapping[col]) for col in columns]


def render_csv(rows: Any, *, include_regime: bool | None = None, include_combinations: bool | None = None) -> str:
    """Render all scan rows to deterministic CSV text (LF line endings)."""
    row_list = list(rows)
    if include_regime is None:
        include_regime = any(getattr(row, "regime", None) is not None for row in row_list)
    if include_combinations is None:
        include_combinations = any(row.arity > 1 for row in row_list)
    buf = io.StringIO(newline="")
    _write_csv(buf, row_list, include_regime, include_combinations)
    return buf.getvalue()


def _write_csv(file, rows, include_regime, include_combinations, safety_check=lambda: None):
    columns = REGIME_CSV_COLUMNS if include_regime else CSV_COLUMNS
    if include_combinations:
        columns = columns[:4] + ("arity", "key2", "op2", "threshold2", "key3", "op3", "threshold3") + columns[4:]
    writer = csv.writer(file, lineterminator="\n")
    writer.writerow(columns)
    for i, row in enumerate(rows):
        if i % 256 == 0:
            safety_check()
        writer.writerow(_row_values(row, include_regime=include_regime, include_combinations=include_combinations))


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
    ]
    if result.regime_mode is not None:
        lines.append(f"- regime_mode: {result.regime_mode}")
        if result.regime_mode == "key":
            lines.append(f"- regime_key: {result.regime_key}")
        elif result.regime_mode == "trend":
            lines.append(f"- regime_lookback_days: {_fmt(result.regime_lookback_days)}")
            if result.regime_thresholds is not None:
                lines.append(
                    f"- regime_thresholds_bps: low={_fmt(result.regime_thresholds[0])} "
                    f"high={_fmt(result.regime_thresholds[1])}"
                )
        lines.append(
            f"- regime_none_bars: design={result.none_design_bars} "
            f"holdout={result.none_holdout_bars}"
        )
    lines.extend([
        f"- family_size: {result.family_size}",
        f"- bh_q: {result.bh_q}",
        (
            f"- bh_p_threshold: {_fmt(result.bh_p_threshold)}"
            if result.bh_p_threshold is not None
            else "- bh_p_threshold: none"
        ),
        f"- SURVIVOR count: {len(result.survivors)}",
        "",
    ])
    if result.regime_mode is not None:
        from collections import Counter

        survivor_counts = Counter(row.regime for row in result.survivors)
        lines.extend(
            [
                "## Regime summary",
                "",
                "| regime | design_bars | holdout_bars | survivors |",
                "|---|---:|---:|---:|",
            ]
        )
        for item in result.regime_bar_counts:
            lines.append(
                f"| {item.regime} | {item.design_bars} | {item.holdout_bars} | "
                f"{survivor_counts.get(item.regime, 0)} |"
            )
        lines.extend(
            [
                "",
                "## Regime baselines",
                "",
                "| regime | window | horizon | side | valid_bars | baseline_mean_net_bps |",
                "|---|---|---:|---|---:|---:|",
            ]
        )
        for b in result.regime_baselines:
            lines.append(
                f"| {b.regime} | {b.window} | {b.horizon} | {b.side} | "
                f"{b.valid_bars} | {_fmt(b.baseline_mean_net_bps)} |"
            )
        lines.extend(["", "## Top survivors", ""])
    else:
        lines.extend(["## Top survivors", ""])
    survivors = list(result.survivors)[:25]
    if not survivors:
        lines.append("No survivors.")
    elif result.regime_mode is not None:
        lines.append(
            "| rank | regime | key | op | threshold | side | H | design_n | design_net_bps | holdout_n | holdout_net_bps | holdout_lift_bps |"
        )
        lines.append("|---:|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|")
        for row in survivors:
            lines.append(
                "| {rank} | {regime} | {key} | {op} | {thr} | {side} | {h} | {dn} | {dnet} | {hn} | {hnet} | {hlift} |".format(
                    rank=row.holdout_rank,
                    regime=row.regime,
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
    scope_lines = [
        "",
        "## Scope and limits",
        "",
        "- 5m bar close-to-close outcomes only; no intrabar fills, no execution simulation, no fees/slippage beyond --cost-bps.",
        "- Registry values come from Cribado cache snapshots (approximate/screening context), not a fresh Replay Nautilus.",
        "- OI/liquidation/net-position families are excluded (OI history is not available before 2026-11-15).",
        "- Thresholds are frozen on the design window; holdout evaluates the same conditions.",
    ]
    if result.regime_mode is not None:
        scope_lines.append(
            "- Regime split: UTC session, causal trailing-return terciles (frozen from design), or a categorical registry key; "
            "NONE bars are excluded from regime rows and baselines are computed within the same regime/window."
        )
    scope_lines.extend(
        [
            "- Results are research evidence to choose candidate conditions, never strategy approval or promotion evidence.",
            "",
        ]
    )
    lines.extend(scope_lines)
    return "\n".join(lines)


def write_outputs(
    result: ScanResult, out_dir: str | Path, metadata: dict[str, Any], *, safety_check=lambda: None
) -> tuple[Path, Path]:
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    csv_path, md_path = out_path / "conditions.csv", out_path / "SUMMARY.md"
    temporary = []
    try:
        for target in (csv_path, md_path):
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                             dir=out_path, delete=False) as fh:
                temporary.append(Path(fh.name))
                safety_check()
                if target == csv_path:
                    _write_csv(fh, result.rows, result.regime_mode is not None,
                               result.combinations_requested, safety_check)
                else:
                    fh.write(render_summary(result, metadata))
            safety_check()
        # The RAM-abort boundary is before publishing either complete file.
        os.replace(temporary[0], csv_path)
        os.replace(temporary[1], md_path)
    finally:
        for path in temporary:
            if path.exists():
                path.unlink()
    return csv_path, md_path
