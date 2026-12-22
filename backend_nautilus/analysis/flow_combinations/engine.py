"""Pure deterministic evaluation for the frozen flow-combination screen."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import numpy as np

from backend_nautilus.analysis.edge_scan.models import ColumnarBars
from backend_nautilus.analysis.edge_scan.stats import block_bootstrap_mean_ci
from backend_nautilus.analysis.flow_combinations.klines import (
    DAY_MS,
    FOUR_HOURS_MS,
    MINUTE_MS,
    MinuteGrid,
)
from backend_nautilus.analysis.flow_combinations.protocol import (
    LAYERS,
    MECHANISMS,
    PRESET,
    SIDES,
    WINDOWS,
    old_benchmark_met,
    required_keys,
    tf_token,
)


_EPOCH = date(1970, 1, 1)


class MissingRequiredKeysError(ValueError):
    """A frozen protocol key is absent, wrong-kind or empty in a window."""


@dataclass(frozen=True)
class ScreenConfig:
    design_from: str
    design_to: str
    holdout_from: str
    holdout_to: str
    symbol: str = "btcusdt"
    cost_bps: float = PRESET.default_cost_bps
    bootstrap_resamples: int = 1000
    seed: int = 12345


@dataclass(frozen=True)
class KeyCoverage:
    key: str
    design_present: int
    design_total: int
    holdout_present: int
    holdout_total: int


@dataclass(frozen=True)
class DecisionCoverage:
    decision_tf_minutes: int
    window: str
    expected_boundaries: int
    aligned_snapshots: int
    missing_snapshots: int
    complete_target_bars: int


@dataclass(frozen=True)
class RowResult:
    mechanism: str
    layer: str
    decision_tf_minutes: int
    side: str
    horizon_minutes: int
    window: str
    raw_events: int
    n_trades: int
    unique_event_days: int
    min_trades_required: int
    mean_gross_bps: float | None
    mean_mfe_bps: float | None
    mean_mae_bps: float | None
    cost_bps: float
    mean_cost_diagnostic_net_bps: float | None
    ci_low_bps: float | None
    ci_high_bps: float | None
    uncertainty: str
    decision_delay_mean_minutes: float | None
    decision_delay_max_minutes: float | None
    entry_delay_mean_minutes: float | None
    skipped_overlap: int
    skipped_split_straddle: int
    skipped_missing_entry: int
    skipped_missing_path: int
    evidence_floor_met: bool
    qualified: bool
    diagnostic_only: bool
    old_benchmark_met: bool
    old_benchmark_required_active_days: int
    prev_stage_n: int
    prev_stage_mean_gross_bps: float | None
    rejected_n: int
    rejected_mean_gross_bps: float | None
    missing_indicator_n: int
    missing_indicator_mean_gross_bps: float | None
    kept_minus_rejected_gross_bps: float | None


@dataclass(frozen=True)
class ScreenResult:
    rows: tuple[RowResult, ...]
    key_coverage: tuple[KeyCoverage, ...]
    decision_coverage: tuple[DecisionCoverage, ...]
    preset: Any = PRESET


def _day_start_ms(day: str) -> int:
    return (date.fromisoformat(day) - _EPOCH).days * DAY_MS


def _window_bounds(date_from: str, date_to: str) -> tuple[int, int]:
    return _day_start_ms(date_from), _day_start_ms(date_to) + DAY_MS


def _present_mask(columns: ColumnarBars, key: str) -> np.ndarray:
    kind = columns.key_kinds.get(key)
    if kind == "numeric":
        arr = columns.numeric.get(key)
        return np.isfinite(arr) if arr is not None else np.zeros(len(columns), dtype=bool)
    return np.zeros(len(columns), dtype=bool)


def validate_required_keys(
    columns: ColumnarBars,
    *,
    design_from: str,
    design_to: str,
    holdout_from: str,
    holdout_to: str,
) -> tuple[KeyCoverage, ...]:
    """Fail closed on absent/wrong-kind/empty numeric keys and report coverage."""
    required = required_keys()
    missing = [key for key in required if key not in columns.key_kinds]
    wrong_kind = [
        f"{key} (expected numeric, got {columns.key_kinds.get(key)})"
        for key in required
        if key in columns.key_kinds and columns.key_kinds[key] != "numeric"
    ]
    if missing:
        raise MissingRequiredKeysError(
            "missing required key(s) in cache snapshots: " + ", ".join(missing)
        )
    if wrong_kind:
        raise MissingRequiredKeysError(
            "missing required key kind(s) in cache snapshots: " + ", ".join(wrong_kind)
        )
    design_start, design_end = _window_bounds(design_from, design_to)
    holdout_start, holdout_end = _window_bounds(holdout_from, holdout_to)
    timestamps = columns.timestamps
    design_mask = (timestamps >= design_start) & (timestamps < design_end)
    holdout_mask = (timestamps >= holdout_start) & (timestamps < holdout_end)
    design_total = int(design_mask.sum())
    holdout_total = int(holdout_mask.sum())
    coverages: list[KeyCoverage] = []
    empty_design: list[str] = []
    empty_holdout: list[str] = []
    for key in required:
        present = _present_mask(columns, key)
        d_present = int((present & design_mask).sum())
        h_present = int((present & holdout_mask).sum())
        if d_present == 0:
            empty_design.append(key)
        if h_present == 0:
            empty_holdout.append(key)
        coverages.append(
            KeyCoverage(
                key=key,
                design_present=d_present,
                design_total=design_total,
                holdout_present=h_present,
                holdout_total=holdout_total,
            )
        )
    if empty_design or empty_holdout:
        parts = []
        if empty_design:
            parts.append("design=" + ",".join(empty_design))
        if empty_holdout:
            parts.append("holdout=" + ",".join(empty_holdout))
        raise MissingRequiredKeysError(
            "missing required key values in cache snapshots: " + " ".join(parts)
        )
    return tuple(coverages)


def _num_at(
    columns: ColumnarBars, key: str, idx: np.ndarray, valid: np.ndarray
) -> np.ndarray:
    out = np.full(idx.shape[0], np.nan, dtype=np.float64)
    if bool(valid.any()):
        out[valid] = columns.numeric[key][idx[valid]].astype(np.float64)
    return out


def _snapshot_lookup(
    columns: ColumnarBars, ts: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    n_cols = len(columns)
    n = int(ts.shape[0])
    if n_cols == 0 or n == 0:
        return np.zeros(n, dtype=np.int64), np.zeros(n, dtype=bool)
    search = np.searchsorted(columns.timestamps, ts)
    in_bounds = search < n_cols
    clipped = np.minimum(search, n_cols - 1)
    valid = in_bounds & (columns.timestamps[clipped] == ts)
    return clipped, valid


def _outcome_for(
    grid: MinuteGrid,
    entry_ts: np.ndarray,
    horizon_minutes: int,
    window_start: int,
    window_end: int,
) -> dict[str, np.ndarray]:
    n = int(entry_ts.shape[0])
    result = {
        "split_ok": np.zeros(n, dtype=bool),
        "entry_ok": np.zeros(n, dtype=bool),
        "path_ok": np.zeros(n, dtype=bool),
        "gross_long": np.full(n, np.nan, dtype=np.float64),
        "mfe_long": np.full(n, np.nan, dtype=np.float64),
        "mae_long": np.full(n, np.nan, dtype=np.float64),
        "short_mfe": np.full(n, np.nan, dtype=np.float64),
        "short_mae": np.full(n, np.nan, dtype=np.float64),
    }
    if n == 0:
        return result
    horizon_ms = horizon_minutes * MINUTE_MS
    split_ok = (
        (entry_ts >= window_start)
        & (entry_ts + horizon_ms <= window_end)
        & (entry_ts % MINUTE_MS == 0)
    )
    grid_end = grid.start_ms + grid.n_minutes * MINUTE_MS
    in_grid = (entry_ts >= grid.start_ms) & (entry_ts < grid_end)
    minute_idx = (entry_ts - grid.start_ms) // MINUTE_MS
    if grid.n_minutes > 0:
        idx_clip = np.clip(minute_idx, 0, grid.n_minutes - 1)
        entry_open = np.full(n, np.nan, dtype=np.float64)
        entry_open[in_grid] = grid.open[idx_clip[in_grid]]
    else:
        entry_open = np.full(n, np.nan, dtype=np.float64)
    entry_ok = split_ok & in_grid & np.isfinite(entry_open) & (entry_open > 0)
    path_ok = split_ok & in_grid
    max_high = np.full(n, -np.inf, dtype=np.float64)
    min_low = np.full(n, np.inf, dtype=np.float64)
    exit_close = np.full(n, np.nan, dtype=np.float64)
    for offset in range(horizon_minutes):
        j = minute_idx + offset
        in_bounds = path_ok & (j >= 0) & (j < grid.n_minutes)
        if grid.n_minutes > 0:
            jc = np.clip(j, 0, grid.n_minutes - 1)
            o = grid.open[jc]
            h = grid.high[jc]
            low_values = grid.low[jc]
            c = grid.close[jc]
        else:
            o = h = low_values = c = np.full(n, np.nan)
        ok = (
            in_bounds
            & np.isfinite(o)
            & np.isfinite(h)
            & np.isfinite(low_values)
            & np.isfinite(c)
            & (o > 0)
            & (h > 0)
            & (low_values > 0)
            & (c > 0)
        )
        path_ok = path_ok & ok
        max_high = np.where(ok, np.maximum(max_high, h), max_high)
        min_low = np.where(ok, np.minimum(min_low, low_values), min_low)
        if offset == horizon_minutes - 1:
            exit_close = np.where(ok, c, exit_close)
    with np.errstate(divide="ignore", invalid="ignore"):
        gross_long = (exit_close / entry_open - 1.0) * 10_000.0
        mfe_long = (max_high / entry_open - 1.0) * 10_000.0
        mae_long = (min_low / entry_open - 1.0) * 10_000.0
        short_mfe = (1.0 - min_low / entry_open) * 10_000.0
        short_mae = (1.0 - max_high / entry_open) * 10_000.0
    result.update(
        split_ok=split_ok,
        entry_ok=entry_ok,
        path_ok=path_ok,
        gross_long=gross_long,
        mfe_long=mfe_long,
        mae_long=mae_long,
        short_mfe=short_mfe,
        short_mae=short_mae,
    )
    return result


def _features_for_mechanism(
    columns: ColumnarBars,
    grid: MinuteGrid,
    *,
    mechanism_kind: str,
    tf: int,
    target_ts: np.ndarray,
    feature_snap_ts: np.ndarray,
    feature_idx: np.ndarray,
    feature_valid: np.ndarray,
    target_open: np.ndarray,
    target_close: np.ndarray,
    target_complete: np.ndarray,
) -> dict[str, Any]:
    token = tf_token(tf)
    boundary_4h = (target_ts // FOUR_HOURS_MS) * FOUR_HOURS_MS
    if mechanism_kind == "continuation":
        decision_ts = np.maximum(feature_snap_ts, boundary_4h + 5 * MINUTE_MS)
        decision_idx, decision_valid = _snapshot_lookup(columns, decision_ts)
    else:
        decision_ts = feature_snap_ts
        decision_idx, decision_valid = feature_idx, feature_valid
    atr = _num_at(columns, f"atr_{token}", feature_idx, feature_valid)
    buy = _num_at(columns, f"delta_buy_volume_{token}", feature_idx, feature_valid)
    sell = _num_at(columns, f"delta_sell_volume_{token}", feature_idx, feature_valid)
    with np.errstate(divide="ignore", invalid="ignore"):
        price_ok = (
            feature_valid
            & decision_valid
            & target_complete
            & np.isfinite(target_open)
            & np.isfinite(target_close)
            & (target_open > 0)
            & (target_close > 0)
            & np.isfinite(atr)
            & (atr > 0)
        )
        displacement = np.where(
            price_ok, (target_close - target_open) / atr, np.nan
        )
        flow_ok = (
            feature_valid
            & np.isfinite(buy)
            & np.isfinite(sell)
            & (buy >= 0)
            & (sell >= 0)
            & ((buy + sell) > 0)
        )
        flow = np.where(flow_ok, (buy - sell) / (buy + sell), np.nan)
    features: dict[str, Any] = {
        "target_ts": target_ts,
        "feature_snap_ts": feature_snap_ts,
        "decision_ts": decision_ts,
        "feature_snap_valid": feature_valid,
        "decision_snap_valid": decision_valid,
        "target_complete": target_complete,
        "target_open": target_open,
        "target_close": target_close,
        "displacement": displacement,
        "flow": flow,
        "flow_available": flow_ok,
        "price_ok": price_ok,
    }
    if mechanism_kind == "fade":
        vwap, vwap_complete = grid.completed_4h_vwap(target_ts)
        features["vwap_4h"] = vwap
        features["context_available"] = (
            target_complete
            & np.isfinite(target_close)
            & vwap_complete
            & np.isfinite(vwap)
        )
    else:
        zscore = _num_at(
            columns, PRESET.context_key_continuation, decision_idx, decision_valid
        )
        features["zscore_4h"] = zscore
        features["context_available"] = decision_valid & np.isfinite(zscore)
    return features


def _side_conditions(
    features: dict[str, Any], mechanism_kind: str, side: str
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    valid = (
        features["feature_snap_valid"]
        & features["decision_snap_valid"]
        & features["target_complete"]
    )
    disp = features["displacement"]
    if mechanism_kind == "fade":
        if side == "SHORT":
            base = valid & np.isfinite(disp) & (disp <= PRESET.fade_price_response_limit)
            flow_cond = np.nan_to_num(features["flow"], nan=-np.inf) >= PRESET.flow_threshold
        else:
            base = valid & np.isfinite(disp) & (disp >= -PRESET.fade_price_response_limit)
            flow_cond = np.nan_to_num(features["flow"], nan=np.inf) <= -PRESET.flow_threshold
    else:
        if side == "LONG":
            base = valid & np.isfinite(disp) & (disp >= PRESET.continuation_displacement_atr)
            flow_cond = np.nan_to_num(features["flow"], nan=-np.inf) >= PRESET.flow_threshold
        else:
            base = valid & np.isfinite(disp) & (disp <= -PRESET.continuation_displacement_atr)
            flow_cond = np.nan_to_num(features["flow"], nan=np.inf) <= -PRESET.flow_threshold
    if mechanism_kind == "fade":
        delta = features["target_close"] - features["vwap_4h"]
        if side == "SHORT":
            context_cond = np.nan_to_num(delta, nan=-np.inf) > 0.0
        else:
            context_cond = np.nan_to_num(delta, nan=np.inf) < 0.0
    else:
        zscore = features["zscore_4h"]
        if side == "LONG":
            context_cond = np.nan_to_num(zscore, nan=-np.inf) >= 0.0
        else:
            context_cond = np.nan_to_num(zscore, nan=np.inf) <= 0.0
    return base, flow_cond, context_cond, features["context_available"]


def _stats_for_positions(
    positions: np.ndarray,
    *,
    gross_all: np.ndarray,
    mfe_all: np.ndarray,
    mae_all: np.ndarray,
    decision_ts: np.ndarray,
    target_ts: np.ndarray,
    window_from: str,
    window_start: int,
    config: ScreenConfig,
) -> dict[str, Any]:
    n = int(positions.shape[0])
    if n == 0:
        return {
            "n": 0,
            "unique_days": 0,
            "mean_gross": None,
            "mean_mfe": None,
            "mean_mae": None,
            "ci_low": None,
            "ci_high": None,
            "uncertainty": "no_inference_no_events",
            "delay_mean": None,
            "delay_max": None,
        }
    gross = gross_all[positions]
    mean_gross = float(np.mean(gross))
    entry_ts_arr = decision_ts[positions]
    day_index = ((entry_ts_arr - window_start) // DAY_MS).astype(np.int64)
    unique_days = int(np.unique(day_index).shape[0])
    values_by_day: dict[str, list[float]] = {}
    base_date = date.fromisoformat(window_from)
    for day_i, value in zip(day_index.tolist(), gross.tolist()):
        day_string = (base_date + timedelta(days=day_i)).isoformat()
        values_by_day.setdefault(day_string, []).append(float(value))
    if len(values_by_day) >= 2:
        boot = block_bootstrap_mean_ci(
            values_by_day,
            resamples=config.bootstrap_resamples,
            seed=config.seed,
        )
        ci_low, ci_high = boot.low, boot.high
        uncertainty = "day_block_bootstrap_95"
    else:
        ci_low = ci_high = None
        uncertainty = "no_inference_single_active_day"
    delays = (entry_ts_arr - target_ts[positions]).astype(np.float64) / MINUTE_MS
    return {
        "n": n,
        "unique_days": unique_days,
        "mean_gross": mean_gross,
        "mean_mfe": float(np.mean(mfe_all[positions])),
        "mean_mae": float(np.mean(mae_all[positions])),
        "ci_low": ci_low,
        "ci_high": ci_high,
        "uncertainty": uncertainty,
        "delay_mean": float(np.mean(delays)),
        "delay_max": float(np.max(delays)),
    }


def _mean_for_positions(positions: np.ndarray, gross_all: np.ndarray) -> float | None:
    if positions.size == 0:
        return None
    return float(np.mean(gross_all[positions]))


def _make_row(
    *,
    mechanism: str,
    layer: str,
    tf: int,
    side: str,
    horizon: int,
    window: str,
    raw_events: int,
    stats: dict[str, Any],
    min_required: int,
    config: ScreenConfig,
    skipped_overlap: int,
    skipped_split: int,
    skipped_entry: int,
    skipped_path: int,
    prev_stage_n: int,
    prev_stage_mean_gross: float | None,
    rejected_n: int,
    rejected_mean_gross: float | None,
    missing_indicator_n: int,
    missing_indicator_mean_gross: float | None,
    kept_minus_rejected: float | None,
) -> RowResult:
    n = int(stats["n"])
    mean_gross = stats["mean_gross"]
    required_days = (
        PRESET.old_benchmark_design_active_days
        if window == "design"
        else PRESET.old_benchmark_holdout_active_days
    )
    evidence = n >= min_required
    return RowResult(
        mechanism=mechanism,
        layer=layer,
        decision_tf_minutes=tf,
        side=side,
        horizon_minutes=horizon,
        window=window,
        raw_events=raw_events,
        n_trades=n,
        unique_event_days=int(stats["unique_days"]),
        min_trades_required=min_required,
        mean_gross_bps=mean_gross,
        mean_mfe_bps=stats["mean_mfe"],
        mean_mae_bps=stats["mean_mae"],
        cost_bps=config.cost_bps,
        mean_cost_diagnostic_net_bps=(
            mean_gross - config.cost_bps if mean_gross is not None else None
        ),
        ci_low_bps=stats["ci_low"],
        ci_high_bps=stats["ci_high"],
        uncertainty=stats["uncertainty"],
        decision_delay_mean_minutes=stats["delay_mean"],
        decision_delay_max_minutes=stats["delay_max"],
        entry_delay_mean_minutes=stats["delay_mean"],
        skipped_overlap=skipped_overlap,
        skipped_split_straddle=skipped_split,
        skipped_missing_entry=skipped_entry,
        skipped_missing_path=skipped_path,
        evidence_floor_met=evidence,
        qualified=evidence,
        diagnostic_only=True,
        old_benchmark_met=old_benchmark_met(window, int(stats["unique_days"])),
        old_benchmark_required_active_days=required_days,
        prev_stage_n=prev_stage_n,
        prev_stage_mean_gross_bps=prev_stage_mean_gross,
        rejected_n=rejected_n,
        rejected_mean_gross_bps=rejected_mean_gross,
        missing_indicator_n=missing_indicator_n,
        missing_indicator_mean_gross_bps=missing_indicator_mean_gross,
        kept_minus_rejected_gross_bps=kept_minus_rejected,
    )


def _evaluate_cohort(
    *,
    mechanism: str,
    kind: str,
    tf: int,
    side: str,
    horizon: int,
    window: str,
    window_from: str,
    window_start: int,
    features: dict[str, Any],
    outcomes: dict[str, np.ndarray],
    config: ScreenConfig,
    safety_check: Any,
    cohort_sink: Any = None,
) -> tuple[RowResult, RowResult, RowResult]:
    target_ts = features["target_ts"]
    decision_ts = features["decision_ts"]
    base_mask, flow_cond, context_cond, context_available = _side_conditions(
        features, kind, side
    )
    flow_available = features["flow_available"]
    raw_base = int(base_mask.sum())
    raw_flow = int((base_mask & flow_available & flow_cond).sum())
    raw_context = int(
        (base_mask & flow_available & flow_cond & context_available & context_cond).sum()
    )
    if side == "LONG":
        gross_all = outcomes["gross_long"]
        mfe_all = outcomes["mfe_long"]
        mae_all = outcomes["mae_long"]
    else:
        gross_all = -outcomes["gross_long"]
        mfe_all = outcomes["short_mfe"]
        mae_all = outcomes["short_mae"]
    split_ok = outcomes["split_ok"]
    entry_ok = outcomes["entry_ok"]
    path_ok = outcomes["path_ok"]
    candidates = np.flatnonzero(base_mask)
    admitted: list[int] = []
    next_allowed = -1
    skipped_overlap = 0
    skipped_split = 0
    skipped_entry = 0
    skipped_path = 0
    horizon_ms = horizon * MINUTE_MS
    for count, pos in enumerate(candidates.tolist()):
        if count and count % 2048 == 0:
            safety_check()
        if not bool(split_ok[pos]):
            skipped_split += 1
            continue
        if not bool(entry_ok[pos]):
            skipped_entry += 1
            continue
        if not bool(path_ok[pos]):
            skipped_path += 1
            continue
        entry_ts_val = int(decision_ts[pos])
        if entry_ts_val < next_allowed:
            skipped_overlap += 1
            continue
        admitted.append(pos)
        next_allowed = entry_ts_val + horizon_ms
    admitted_arr = np.array(admitted, dtype=np.int64)
    min_required = (
        PRESET.min_trades_design if window == "design" else PRESET.min_trades_holdout
    )
    base_stats = _stats_for_positions(
        admitted_arr,
        gross_all=gross_all,
        mfe_all=mfe_all,
        mae_all=mae_all,
        decision_ts=decision_ts,
        target_ts=target_ts,
        window_from=window_from,
        window_start=window_start,
        config=config,
    )
    base_row = _make_row(
        mechanism=mechanism,
        layer="base_price",
        tf=tf,
        side=side,
        horizon=horizon,
        window=window,
        raw_events=raw_base,
        stats=base_stats,
        min_required=min_required,
        config=config,
        skipped_overlap=skipped_overlap,
        skipped_split=skipped_split,
        skipped_entry=skipped_entry,
        skipped_path=skipped_path,
        prev_stage_n=base_stats["n"],
        prev_stage_mean_gross=base_stats["mean_gross"],
        rejected_n=0,
        rejected_mean_gross=None,
        missing_indicator_n=0,
        missing_indicator_mean_gross=None,
        kept_minus_rejected=None,
    )
    # Flow filter evaluated only on the same admitted base cohort.
    prev = admitted_arr
    flow_avail_prev = flow_available[prev] if prev.size else np.zeros(0, dtype=bool)
    flow_cond_prev = flow_cond[prev] if prev.size else np.zeros(0, dtype=bool)
    kept_flow = prev[flow_avail_prev & flow_cond_prev]
    rejected_flow = prev[flow_avail_prev & ~flow_cond_prev]
    missing_flow = prev[~flow_avail_prev]
    flow_stats = _stats_for_positions(
        kept_flow,
        gross_all=gross_all,
        mfe_all=mfe_all,
        mae_all=mae_all,
        decision_ts=decision_ts,
        target_ts=target_ts,
        window_from=window_from,
        window_start=window_start,
        config=config,
    )
    rejected_flow_mean = _mean_for_positions(rejected_flow, gross_all)
    missing_flow_mean = _mean_for_positions(missing_flow, gross_all)
    kept_flow_minus_rejected = (
        flow_stats["mean_gross"] - rejected_flow_mean
        if flow_stats["n"] > 0 and rejected_flow_mean is not None
        else None
    )
    flow_row = _make_row(
        mechanism=mechanism,
        layer="plus_flow",
        tf=tf,
        side=side,
        horizon=horizon,
        window=window,
        raw_events=raw_flow,
        stats=flow_stats,
        min_required=min_required,
        config=config,
        skipped_overlap=skipped_overlap,
        skipped_split=skipped_split,
        skipped_entry=skipped_entry,
        skipped_path=skipped_path,
        prev_stage_n=int(prev.size),
        prev_stage_mean_gross=base_stats["mean_gross"],
        rejected_n=int(rejected_flow.size),
        rejected_mean_gross=rejected_flow_mean,
        missing_indicator_n=int(missing_flow.size),
        missing_indicator_mean_gross=missing_flow_mean,
        kept_minus_rejected=kept_flow_minus_rejected,
    )
    if cohort_sink is not None:
        cohort_sink(
            {
                "mechanism": mechanism,
                "kind": kind,
                "tf": tf,
                "side": side,
                "horizon": horizon,
                "window": window,
                "window_from": window_from,
                "window_start": window_start,
                "positions": kept_flow.copy(),
                "target_ts": target_ts,
                "decision_ts": decision_ts,
                "gross_all": gross_all,
                "mfe_all": mfe_all,
                "mae_all": mae_all,
                "config": config,
                "flow_row": flow_row,
                "safety_check": safety_check,
            }
        )
    # Context filter evaluated on the same admitted flow-kept cohort.
    prev = kept_flow
    ctx_avail_prev = context_available[prev] if prev.size else np.zeros(0, dtype=bool)
    ctx_cond_prev = context_cond[prev] if prev.size else np.zeros(0, dtype=bool)
    kept_ctx = prev[ctx_avail_prev & ctx_cond_prev]
    rejected_ctx = prev[ctx_avail_prev & ~ctx_cond_prev]
    missing_ctx = prev[~ctx_avail_prev]
    ctx_stats = _stats_for_positions(
        kept_ctx,
        gross_all=gross_all,
        mfe_all=mfe_all,
        mae_all=mae_all,
        decision_ts=decision_ts,
        target_ts=target_ts,
        window_from=window_from,
        window_start=window_start,
        config=config,
    )
    rejected_ctx_mean = _mean_for_positions(rejected_ctx, gross_all)
    missing_ctx_mean = _mean_for_positions(missing_ctx, gross_all)
    kept_ctx_minus_rejected = (
        ctx_stats["mean_gross"] - rejected_ctx_mean
        if ctx_stats["n"] > 0 and rejected_ctx_mean is not None
        else None
    )
    ctx_row = _make_row(
        mechanism=mechanism,
        layer="plus_context",
        tf=tf,
        side=side,
        horizon=horizon,
        window=window,
        raw_events=raw_context,
        stats=ctx_stats,
        min_required=min_required,
        config=config,
        skipped_overlap=skipped_overlap,
        skipped_split=skipped_split,
        skipped_entry=skipped_entry,
        skipped_path=skipped_path,
        prev_stage_n=int(prev.size),
        prev_stage_mean_gross=flow_stats["mean_gross"],
        rejected_n=int(rejected_ctx.size),
        rejected_mean_gross=rejected_ctx_mean,
        missing_indicator_n=int(missing_ctx.size),
        missing_indicator_mean_gross=missing_ctx_mean,
        kept_minus_rejected=kept_ctx_minus_rejected,
    )
    return base_row, flow_row, ctx_row


def run_screen(
    columns: ColumnarBars,
    *,
    design_grid: MinuteGrid,
    holdout_grid: MinuteGrid,
    config: ScreenConfig,
    safety_check: Any = lambda: None,
    cohort_sink: Any = None,
) -> ScreenResult:
    """Evaluate the frozen protocol over compact cache columns plus 1m grids."""
    key_coverage = validate_required_keys(
        columns,
        design_from=config.design_from,
        design_to=config.design_to,
        holdout_from=config.holdout_from,
        holdout_to=config.holdout_to,
    )
    window_info = {
        "design": (
            config.design_from,
            config.design_to,
            design_grid,
            *_window_bounds(config.design_from, config.design_to),
        ),
        "holdout": (
            config.holdout_from,
            config.holdout_to,
            holdout_grid,
            *_window_bounds(config.holdout_from, config.holdout_to),
        ),
    }
    rows: list[RowResult] = []
    decision_coverage: list[DecisionCoverage] = []
    for window in WINDOWS:
        window_from, _window_to, grid, window_start, window_end = window_info[window]
        for tf in PRESET.decision_tfs:
            safety_check()
            tf_ms = tf * MINUTE_MS
            target_ts = np.arange(window_start, window_end, tf_ms, dtype=np.int64)
            feature_snap_ts = (
                target_ts if tf == 5 else target_ts + 5 * MINUTE_MS
            )
            feature_idx, feature_valid = _snapshot_lookup(columns, feature_snap_ts)
            target_open, target_close, target_complete = grid.target_bar_prices(
                target_ts, tf
            )
            decision_coverage.append(
                DecisionCoverage(
                    decision_tf_minutes=tf,
                    window=window,
                    expected_boundaries=int(target_ts.shape[0]),
                    aligned_snapshots=int(feature_valid.sum()),
                    missing_snapshots=int(target_ts.shape[0] - feature_valid.sum()),
                    complete_target_bars=int(target_complete.sum()),
                )
            )
            for mechanism, kind in MECHANISMS:
                safety_check()
                features = _features_for_mechanism(
                    columns,
                    grid,
                    mechanism_kind=kind,
                    tf=tf,
                    target_ts=target_ts,
                    feature_snap_ts=feature_snap_ts,
                    feature_idx=feature_idx,
                    feature_valid=feature_valid,
                    target_open=target_open,
                    target_close=target_close,
                    target_complete=target_complete,
                )
                for horizon in PRESET.horizons_minutes:
                    safety_check()
                    outcomes = _outcome_for(
                        grid,
                        features["decision_ts"],
                        horizon,
                        window_start,
                        window_end,
                    )
                    for side in SIDES:
                        safety_check()
                        base_row, flow_row, context_row = _evaluate_cohort(
                            mechanism=mechanism,
                            kind=kind,
                            tf=tf,
                            side=side,
                            horizon=horizon,
                            window=window,
                            window_from=window_from,
                            window_start=window_start,
                            features=features,
                            outcomes=outcomes,
                            config=config,
                            safety_check=safety_check,
                            cohort_sink=cohort_sink,
                        )
                        rows.extend((base_row, flow_row, context_row))
    order_mech = {name: i for i, (name, _kind) in enumerate(MECHANISMS)}
    order_layer = {name: i for i, name in enumerate(LAYERS)}
    order_width = {name: i for i, name in enumerate(WINDOWS)}
    order_side = {name: i for i, name in enumerate(SIDES)}
    rows.sort(
        key=lambda row: (
            order_mech[row.mechanism],
            row.decision_tf_minutes,
            order_side[row.side],
            order_layer[row.layer],
            row.horizon_minutes,
            order_width[row.window],
        )
    )
    return ScreenResult(
        rows=tuple(rows),
        key_coverage=key_coverage,
        decision_coverage=tuple(decision_coverage),
    )
